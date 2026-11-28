"""轮转运行日志与 JSONL 审计双通道。

成员 E 维护。约定：

* ``app.log``  给人看：时间、级别、模块:行号、消息，单文件 5 MB 轮转。
* ``app.jsonl``给程序查：一行一条 JSON，带 contextvars 中的 request_id / session_id / stage，
  以及问答字段（首字延迟、总耗时、命中块、引用数、状态）。
* ``audit.jsonl`` 只记“谁在什么时候对什么做了什么”，字段固定、按天轮转、正文脱敏，
  密码/令牌/手机号/邮箱一律不落盘；管理端可按时间导出。

运行日志用 ``dictConfig`` 一次配完，避免 ``basicConfig`` 与手动 ``addHandler`` 重复写两遍。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import logging
from logging.config import dictConfig
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path
import re
import socket
import sys
from threading import Lock
from typing import Callable, Mapping

from . import resource
from .telemetry import context_fields

APP_VERSION = resource.APP_VERSION
HOSTNAME = socket.gethostname()
AUDIT_LOGGER = "zhiyuan.audit"

SENSITIVE_KEY = re.compile(
    r"pass(word|wd)?|pwd|token|secret|api[_-]?key|apikey|authorization|cookie|credential|private[_-]?key",
    re.I,
)
PATTERNS = (
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)\b\s*[=:]\s*\S+"), r"\1=***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    (re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)"), r"\1****\2"),
    (re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"), r"\1***\2"),
    (re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)"), r"\1********\2"),
)
TRUNCATE = 500

_configured = False
_paths: "LogPaths | None" = None
_lock = Lock()
_audit_sinks: list[Callable[[str, str, str], None]] = []


def sanitize_text(text: str, *, limit: int | None = TRUNCATE) -> str:
    """按正则脱敏常见敏感串；``limit`` 为 None 时不截断（运行日志）。"""
    cleaned = text
    for pattern, replacement in PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if limit is not None and len(cleaned) > limit:
        cleaned = cleaned[:limit] + "…"
    return cleaned


def sanitize(value):
    """递归脱敏；敏感键整值替换为 ``***``。"""
    if isinstance(value, Mapping):
        return {
            key: ("***" if SENSITIVE_KEY.search(str(key)) else sanitize(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    if isinstance(value, str):
        return sanitize_text(value)
    return value


class ContextFilter(logging.Filter):
    """把 contextvars 字段填进日志记录，缺失时用 ``-`` 占位。"""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in context_fields().items():
            if not getattr(record, key, ""):
                setattr(record, key, value)
        for key in ("request_id", "session_id", "stage"):
            if not getattr(record, key, ""):
                setattr(record, key, "-")
        return True


class RedactionFilter(logging.Filter):
    """在格式化前把消息与业务字段里的敏感串替换掉，文本与 JSON 通道同时生效。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = sanitize_text(message, limit=None)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        if hasattr(record, "fields"):
            record.fields = sanitize(record.fields)
        return True


STANDARD_ATTRS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module",
    "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs",
    "relativeCreated", "thread", "threadName", "processName", "process", "taskName",
    "request_id", "session_id", "stage", "attempt", "message", "asctime",
}


class JsonFormatter(logging.Formatter):
    """一行一条 JSON；``fields`` 为业务附加字段，``flatten`` 用于审计日志。"""

    def __init__(self, *, flatten: bool = False):
        super().__init__()
        self.flatten = flatten

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "line": record.lineno,
        }
        for key in ("request_id", "session_id", "stage", "attempt"):
            value = getattr(record, key, None)
            if value not in (None, "", "-"):
                payload[key] = value
        fields = getattr(record, "fields", None)
        if fields:
            cleaned = sanitize(fields)
            if self.flatten:
                payload.update(cleaned)
            else:
                payload["fields"] = cleaned
        extras = {
            key: value for key, value in record.__dict__.items()
            if key not in STANDARD_ATTRS and not key.startswith("_") and key != "fields"
        }
        if extras:
            cleaned = sanitize(extras)
            if self.flatten:
                payload.update(cleaned)
            else:
                payload["extra"] = cleaned
        if record.exc_info:
            payload["exception"] = sanitize_text(self.formatException(record.exc_info), limit=None)
        try:
            return json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return json.dumps({"ts": payload["ts"], "level": payload["level"],
                               "logger": payload["logger"], "message": str(payload["message"])},
                              ensure_ascii=False)

    def formatException(self, exc_info) -> str:  # noqa: N802 - logging API
        return super().formatException(exc_info)


class TextFormatter(logging.Formatter):
    default_time_format = "%Y-%m-%d %H:%M:%S"

    def __init__(self):
        super().__init__(
            "%(asctime)s %(levelname)-7s [%(request_id)s] %(name)s:%(lineno)d | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )


@dataclass(frozen=True)
class LogPaths:
    directory: str
    text: str
    json: str
    audit: str

    def as_dict(self):
        return {"directory": self.directory, "text": self.text, "json": self.json, "audit": self.audit}


def _value(settings, dotted: str, default):
    if settings is None:
        return default
    getter = getattr(settings, "get", None)
    if getter is None:
        return default
    try:
        value = getter(dotted, default)
    except TypeError:
        return default
    return default if value is None else value


def build_dict_config(paths: LogPaths, level: int, *, console: bool,
                      max_bytes: int, keep_files: int, audit_days: int) -> dict:
    """构造 ``dictConfig``；两条通道共用 ContextFilter，各自格式化。"""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "context": {"()": ContextFilter},
            "redact": {"()": RedactionFilter},
        },
        "formatters": {
            "text": {"()": TextFormatter},
            "json": {"()": JsonFormatter},
            "audit": {"()": JsonFormatter, "flatten": True},
        },
        "handlers": {
            "app_text": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": paths.text, "maxBytes": max_bytes, "backupCount": keep_files,
                "encoding": "utf-8", "formatter": "text", "filters": ["context", "redact"],
            },
            "app_json": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": paths.json, "maxBytes": max_bytes * 2, "backupCount": keep_files,
                "encoding": "utf-8", "formatter": "json", "filters": ["context", "redact"],
            },
            "console": {
                "class": "logging.StreamHandler", "stream": "ext://sys.stderr",
                "formatter": "text", "filters": ["context", "redact"], "level": "WARNING",
            },
            "audit": {
                "class": "logging.handlers.TimedRotatingFileHandler",
                "filename": paths.audit, "when": "midnight", "interval": 1,
                "backupCount": audit_days, "encoding": "utf-8", "formatter": "audit",
                "filters": ["context", "redact"], "delay": True,
            },
        },
        "loggers": {
            "zhiyuan.audit": {
                "level": "INFO", "handlers": ["audit"], "propagate": False,
            },
        },
        "root": {
            "level": level,
            "handlers": ["app_text", "app_json"] + (["console"] if console else []),
        },
    }


def setup_logging(settings=None, *, log_dir=None, level=None, console=None,
                  force: bool = False, capture_warnings: bool = True) -> LogPaths:
    """初始化日志；重复调用只调整级别，不叠加 handler。"""
    global _configured, _paths
    with _lock:
        level_name = (level or _value(settings, "log.level", "INFO")).upper()
        resolved_level = getattr(logging, level_name, None)
        if not isinstance(resolved_level, int):
            resolved_level = logging.INFO
        directory = Path(log_dir) if log_dir else (
            Path(str(_value(settings, "log.dir", ""))) if _value(settings, "log.dir", None)
            else resource.logs_dir()
        )
        directory.mkdir(parents=True, exist_ok=True)
        paths = LogPaths(
            str(directory),
            str(directory / "app.log"),
            str(directory / "app.jsonl"),
            str(directory / "audit.jsonl"),
        )
        console_visible = (not resource.is_frozen()) if console is None else bool(console)
        if _configured and not force and _paths == paths:
            logging.getLogger().setLevel(resolved_level)
            return paths
        if force or _configured:
            for handler in list(logging.getLogger().handlers):
                logging.getLogger().removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
            audit_logger = logging.getLogger(AUDIT_LOGGER)
            for handler in list(audit_logger.handlers):
                audit_logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        dictConfig(build_dict_config(
            paths, resolved_level, console=console_visible,
            max_bytes=int(_value(settings, "log.max_bytes", 5 * 1024 * 1024)),
            keep_files=int(_value(settings, "log.keep_files", 3)),
            audit_days=int(_value(settings, "log.audit_days", 30)),
        ))
        for noisy in ("matplotlib", "PIL", "urllib3", "asyncio", "httpx"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
        if capture_warnings:
            logging.captureWarnings(True)
        _configured = True
        _paths = paths
        logging.getLogger("zhiyuan").info(
            "日志初始化完成 level=%s dir=%s", level_name, directory,
            extra={"fields": {"app_version": APP_VERSION, "frozen": resource.is_frozen()}},
        )
        audit("启动", target=APP_VERSION, result="ok",
              detail=f"python={sys.version.split()[0]} frozen={resource.is_frozen()} portable={resource.portable_requested()}")
        return paths


def configured() -> bool:
    return _configured


def current_paths() -> LogPaths | None:
    return _paths


def get_logger(name: str = "zhiyuan") -> logging.Logger:
    return logging.getLogger(name)


def register_audit_sink(sink: Callable[[str, str, str], None]) -> None:
    """让审计同时写入工作区 ``audit`` 表（管理端可查）。"""
    if sink not in _audit_sinks:
        _audit_sinks.append(sink)


def audit(action: str, *, actor: str = "local", target: str = "", result: str = "ok",
          detail: str = "", extra: Mapping | None = None) -> dict:
    """写一条审计记录，返回实际落盘字段（便于测试断言）。"""
    payload = {
        "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "actor": actor,
        "action": action,
        "target": target,
        "result": result,
        "machine": HOSTNAME,
        "app_version": APP_VERSION,
        "detail": sanitize_text(str(detail)),
    }
    if extra:
        payload.update(sanitize({str(key): value for key, value in extra.items()}))
    logging.getLogger(AUDIT_LOGGER).info("audit", extra={"fields": payload})
    for sink in list(_audit_sinks):
        try:
            sink(action, result, payload["detail"])
        except Exception:
            logging.getLogger(__name__).exception("审计落库失败")
    return payload


def query_audit(path=None, *, limit: int = 200) -> list[dict]:
    """读取 JSONL 审计文件（诊断页/测试用），按时间倒序。"""
    if path is not None:
        target = Path(path)
    elif _paths is not None:
        target = Path(_paths.audit)
    else:
        return []
    if not target.is_file():
        return []
    rows = []
    with target.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows[-limit:][::-1]


def install_exception_hooks(on_error: Callable[[BaseException], None] | None = None):
    """捕获主线程与子线程未处理异常：写日志后交给 UI 提示，不让窗口静默退出。"""
    logger = logging.getLogger("zhiyuan.crash")

    def handle(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        audit("异常", target=exc_type.__name__, result="error", detail=str(exc_value))
        if on_error is not None:
            try:
                on_error(exc_value)
            except Exception:
                logger.exception("异常回调失败")

    def handle_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return
        logger.critical("后台线程未捕获异常 thread=%s", getattr(args.thread, "name", "?"),
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        audit("异常", target=args.exc_type.__name__, result="error",
              detail=f"thread={getattr(args.thread, 'name', '?')} {args.exc_value}")

    sys.excepthook = handle
    try:
        import threading

        threading.excepthook = handle_thread
    except AttributeError:
        pass


def install_qt_message_handler():
    """把 Qt 自身告警接进日志，避免只在控制台里一闪而过。"""
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except ImportError:
        return False
    logger = logging.getLogger("zhiyuan.qt")
    mapping = {
        getattr(QtMsgType, "QtDebugMsg", None): logging.DEBUG,
        getattr(QtMsgType, "QtInfoMsg", None): logging.INFO,
        getattr(QtMsgType, "QtWarningMsg", None): logging.WARNING,
        getattr(QtMsgType, "QtCriticalMsg", None): logging.ERROR,
        getattr(QtMsgType, "QtFatalMsg", None): logging.CRITICAL,
    }

    def handler(mode, context, message):
        logger.log(mapping.get(mode, logging.INFO), "%s", message)

    qInstallMessageHandler(handler)
    return True


def describe() -> dict:
    """日志文件路径与大小，供诊断页展示。"""
    result = {"paths": _paths.as_dict() if _paths else {}, "files": []}
    if _paths:
        for name in ("text", "json", "audit"):
            path = Path(getattr(_paths, name))
            result["files"].append({
                "name": path.name,
                "path": str(path),
                "exists": path.exists(),
                "size": path.stat().st_size if path.exists() else 0,
            })
    return result
