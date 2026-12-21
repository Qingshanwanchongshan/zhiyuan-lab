"""知源启动装配：路径解析、配置、日志、组件初始化与全局异常兜底。

用法（从包含 ``zhiyuan_rag`` 包的父目录执行）::

    python -m zhiyuan_rag.main                 # 正常启动
    python -m zhiyuan_rag.main --check         # 只做环境自检，不开窗口
    python -m zhiyuan_rag.main --portable      # 便携模式，数据写到程序同级 data/
    python -m zhiyuan_rag.main --reset-config  # 丢弃用户配置，恢复内置默认
"""

from __future__ import annotations

from argparse import ArgumentParser
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys

APP_TITLE = "知源 · 本地知识库问答"


def _parser() -> ArgumentParser:
    parser = ArgumentParser(description="知源本地知识库问答")
    parser.add_argument("--model", help="本地 GGUF 文件（覆盖配置 model.path）")
    parser.add_argument("--backend", choices=["llama_cpp", "vision_server"], help="本地推理后端")
    parser.add_argument("--embedding-model", help="本地 BGE ONNX 文件（覆盖配置 embedding.model）")
    parser.add_argument("--vocab", help="与 BGE ONNX 匹配的 vocab.txt")
    parser.add_argument("--reranker", help="本地 BGE 精排模型目录")
    parser.add_argument("--keyword", choices=["bm25", "fts5"], help="关键词索引实现")
    parser.add_argument("--confidence", type=float, help="同配置评测得到的 RRF P10 阈值")
    parser.add_argument("--workspace", type=Path, help="本地知识库和会话数据库")
    parser.add_argument("--config", type=Path, help="用户配置文件路径")
    parser.add_argument("--data-dir", type=Path, help="数据目录（等价于设置 ZHIYUAN_DATA_DIR）")
    parser.add_argument("--portable", action="store_true", help="便携模式：数据写在程序同级 data/")
    parser.add_argument("--reset-config", action="store_true", help="删除用户配置并恢复默认")
    parser.add_argument("--check", action="store_true", help="打印环境自检结果后退出，不启动窗口")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="覆盖日志级别")
    parser.add_argument("--console", action="store_true", help="强制把 WARNING 以上日志输出到控制台")
    parser.add_argument("--version", action="store_true", help="打印版本后退出")
    return parser


def _apply_environment(args) -> None:
    """在导入 Qt 之前设置高 DPI 与数据目录。"""
    if args.data_dir:
        os.environ["ZHIYUAN_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    if args.portable:
        os.environ["ZHIYUAN_PORTABLE"] = "1"
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    os.environ.setdefault("QT_SCALE_FACTOR_ROUNDING_POLICY", "PassThrough")
    os.environ.setdefault("QT_AUTO_SCREEN_SCALE_FACTOR", "1")


def _apply_high_dpi():
    """Qt6 默认已开启高 DPI，这里只补齐舍入策略，必须在 QApplication 前调用。"""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
    except ImportError:
        return
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough,
        )
    except (AttributeError, RuntimeError):
        pass


def _overrides(args) -> dict:
    patch: dict = {}
    if args.model:
        patch["model.path"] = args.model
    if args.backend:
        patch["model.backend"] = args.backend
    if args.embedding_model:
        patch["embedding.mode"] = "onnx"
        patch["embedding.model"] = args.embedding_model
    if args.vocab:
        patch["embedding.vocab"] = args.vocab
    if args.reranker:
        patch["reranker.path"] = args.reranker
    if args.keyword:
        patch["retrieval.keyword"] = args.keyword
    if args.confidence is not None:
        patch["retrieval.confidence"] = args.confidence
    if args.workspace:
        patch["app.workspace"] = str(Path(args.workspace).expanduser().resolve())
    return patch


def _bootstrap_config(args):
    from .infra.config import ConfigError, ConfigManager

    manager = ConfigManager(user_path=args.config, overrides=_overrides(args))
    if args.reset_config:
        manager.reset()
    return manager


def _build_components(snapshot):
    """按配置初始化解析/检索/生成组件；缺组件时降级并返回原因。"""
    from .core.embedder import create_embedder
    from .core.fts_index import FTS5Index
    from .core.local_backend import LlamaCppBackend
    from .core.reranker import CrossEncoderScores
    from .infra import resource

    log = logging.getLogger("zhiyuan.boot")
    notes = []

    embedder = None
    mode = snapshot.get("embedding.mode", "hash")
    embedding_model = snapshot.get("embedding.model")
    vocab = snapshot.get("embedding.vocab")
    if mode == "onnx" and embedding_model and vocab:
        try:
            embedder = create_embedder("onnx", model_path=embedding_model, vocab_path=vocab)
            notes.append("向量模型：ONNX")
        except (FileNotFoundError, ImportError, RuntimeError, ValueError) as exc:
            notes.append(f"ONNX 向量模型加载失败，改用哈希向量：{exc}")
            log.warning(notes[-1])
    else:
        notes.append("向量模型：哈希向量（未配置 embedding.model/vocab）")

    backend = None
    model_resolution = resource.resolve_model(snapshot.get("model.path"))
    if model_resolution.found and snapshot.get("model.auto_load", True):
        threads = int(snapshot.get("model.threads", 0)) or None
        try:
            if snapshot.get("model.backend") == "vision_server":
                from .core.vision_backend import VisionBackend

                backend = VisionBackend(
                    model_resolution.path, snapshot.get("model.projector"), snapshot.get("model.server"),
                    context=int(snapshot.get("model.context", 8192)), threads=threads,
                    lora_path=snapshot.get("model.vision_lora"), device=snapshot.get("model.vision_device"),
                    gpu_layers=snapshot.get("model.vision_gpu_layers"),
                    cache_ram_mib=snapshot.get("model.vision_cache_ram_mib"),
                    image_min_tokens=snapshot.get("model.vision_image_min_tokens", 1024),
                )
            else:
                backend = LlamaCppBackend(
                    model_resolution.path, context=int(snapshot.get("model.context", 4096)),
                    threads=threads,
                )
            notes.append(f"生成模型：{model_resolution.path.name}")
        except ImportError:
            notes.append("未安装 llama-cpp-python，使用原文摘录模式")
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            notes.append(f"模型加载失败，使用原文摘录模式：{exc}")
            log.warning(notes[-1])
    elif not model_resolution.found:
        notes.append(model_resolution.message)
        log.warning("模型不可用：%s", model_resolution.message)

    reranker = None
    reranker_path = snapshot.get("reranker.path")
    if reranker_path:
        try:
            reranker = CrossEncoderScores(reranker_path)
            notes.append("精排模型：已加载")
        except (FileNotFoundError, ImportError, RuntimeError, ValueError) as exc:
            notes.append(f"精排模型不可用，深度模式退回向量相似度：{exc}")
            log.warning(notes[-1])

    keyword = None
    if snapshot.get("retrieval.keyword") == "fts5":
        keyword = FTS5Index()
        notes.append("关键词索引：SQLite FTS5")
    else:
        notes.append("关键词索引：BM25")
    return backend, embedder, reranker, keyword, model_resolution, notes


def _workspace_path(snapshot, args) -> Path:
    from .infra import resource

    configured = snapshot.get("app.workspace")
    if configured:
        return Path(str(configured)).expanduser()
    if args.workspace:
        return Path(args.workspace).expanduser()
    return resource.default_workspace_path(snapshot.get("app.portable", False))


def _enable_monitor(snapshot):
    from .infra.telemetry import RSSMonitor

    if not snapshot.get("monitor.enabled", True):
        return None
    monitor = RSSMonitor(
        interval=float(snapshot.get("monitor.interval_seconds", 30)),
        threshold_mb_per_min=float(snapshot.get("monitor.leak_slope_mb_per_min", 0.5)),
        min_span_seconds=60.0,
    )
    return monitor.start()


def _report_check(args) -> int:
    """``--check``：不导入 Qt，输出机器可读的自检结果。"""
    from .infra import logger as logmod
    from .infra import resource

    try:
        manager = _bootstrap_config(args)
    except Exception as exc:  # 配置坏了也要给出可诊断输出
        print(f"配置初始化失败：{exc}", file=sys.stderr)
        return 2
    paths = logmod.setup_logging(
        manager.snapshot, level=args.log_level, console=args.console, force=True,
    )
    report = resource.describe_environment(
        manager.get("model.path"), config_path=manager.user_path,
        log_dir=paths.directory, workspace_path=_workspace_path(manager.snapshot, args),
        portable=manager.get("app.portable", False),
    ).as_dict()
    report["config"] = manager.describe()
    report["log"] = logmod.describe()
    report["ok"] = not report["missing_packages"] and report["writable"]
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    # 打包成 --windowed 后没有控制台，把结果同时落到数据目录，便于部署验收。
    try:
        target = Path(report["data_dir"]) / "check-report.json"
        target.write_text(text + "\n", encoding="utf-8")
        print(f"自检报告已写入：{target}", file=sys.stderr)
    except OSError as exc:
        print(f"自检报告写入失败：{exc}", file=sys.stderr)
    return 0 if report["ok"] else 1


def _install_error_dialog(app=None):
    """未捕获异常时弹窗（只弹一次，避免连环崩溃刷屏）。"""
    from PySide6.QtWidgets import QMessageBox

    state = {"shown": False}

    def show(exc: BaseException):
        if state["shown"] or app is None:
            return
        state["shown"] = True
        box = QMessageBox(QMessageBox.Icon.Critical, "知源遇到未处理的错误",
                          f"{type(exc).__name__}: {exc}", QMessageBox.StandardButton.Ok)
        box.setInformativeText("详细信息已写入日志，可在“工具 → 打开日志目录”查看。")
        box.exec()

    return show


def _warn_missing_model(window, model_resolution, config_path: Path):
    """模型缺失时给一次性向导：列出候选、打开配置目录、继续用原文摘录模式。"""
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication, QMessageBox

    if model_resolution.found:
        return
    if not model_resolution.requested:
        return
    if os.environ.get("ZHIYUAN_NO_DIALOGS") or QApplication.platformName() == "offscreen":
        return
    box = QMessageBox(window)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("未找到本地模型")
    box.setText(model_resolution.message)
    details = [f"配置路径：{model_resolution.requested}"]
    if model_resolution.candidates:
        details.append("发现的候选：\n" + "\n".join(str(path) for path in model_resolution.candidates[:5]))
    details.append(f"配置文件：{config_path}")
    details.append("可以继续使用原文摘录模式；放入模型后重启即可切换为生成回答。")
    box.setDetailedText("\n".join(details))
    open_button = box.addButton("打开配置目录", QMessageBox.ButtonRole.ActionRole)
    box.addButton("继续", QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    if box.clickedButton() is open_button:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(config_path.parent)))


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.version:
        from .infra import resource

        print(f"知源 {resource.APP_VERSION}")
        return 0
    if args.embedding_model and not args.vocab:
        parser.error("--embedding-model 和 --vocab 必须一起提供")
    if args.vocab and not args.embedding_model:
        parser.error("--embedding-model 和 --vocab 必须一起提供")

    _apply_environment(args)

    from .infra import logger as logmod
    from .infra import resource
    from .infra.config import ConfigError

    if args.check:
        return _report_check(args)

    try:
        manager = _bootstrap_config(args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    log_paths = logmod.setup_logging(
        manager.snapshot, level=args.log_level, console=args.console, force=True,
    )
    log = logging.getLogger("zhiyuan.boot")
    log.info("启动 %s，python=%s，frozen=%s", resource.APP_VERSION,
             sys.version.split()[0], resource.is_frozen())
    log.info("配置文件：%s", manager.user_path)
    extra = [str(issue) for issue in manager.snapshot.issues]
    if extra:
        log.warning("配置修正：%s", "；".join(extra))

    try:
        from PySide6.QtWidgets import QApplication  # noqa: F401 - 提前确认 GUI 依赖
    except ImportError:
        print("启动窗口需要 PySide6。请先安装 requirements.txt 中的依赖，"
              "或使用 --check 查看缺失项。", file=sys.stderr)
        return 1

    _apply_high_dpi()
    from PySide6.QtWidgets import QApplication

    from .core.embedder import create_embedder  # noqa: F401 - 保持导入失败信息清晰
    from .infra.telemetry import Metrics, instrument
    from .services.qa_service import QuestionService
    from .ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setApplicationName("知源")
    app.setApplicationVersion(resource.APP_VERSION)
    reporter = _install_error_dialog(app)
    logmod.install_exception_hooks(reporter)
    logmod.install_qt_message_handler()

    from .ui.main_window import configure_workstation_font
    configure_workstation_font()
    from .services.local_accounts import LocalAccounts
    from .ui.account_dialog import AccountDialog
    from PySide6.QtWidgets import QDialog
    account_path = _workspace_path(manager.snapshot, args).parent / "local-accounts.sqlite3"
    accounts = LocalAccounts(account_path)
    if AccountDialog(accounts, login=True).exec() != QDialog.DialogCode.Accepted:
        return 0
    app.local_accounts = accounts

    from .core.pretrain_backend import build_pretrain_backend

    backend, embedder, reranker, keyword, model_resolution, notes = _build_components(manager.snapshot)
    try:
        pretrain_backend, pretrain_label = build_pretrain_backend(manager.snapshot)
    except Exception as exc:
        pretrain_backend, pretrain_label = None, "训练前基座模型"
        log.warning("训练前模型接口初始化跳过：%s", exc)
    log.info("组件状态：%s", "；".join(notes))

    workspace = _workspace_path(manager.snapshot, args)
    if accounts.actor().user_id != 1:
        workspace = workspace.parent / "users" / str(accounts.actor().user_id) / "workspace.sqlite3"
    workspace.parent.mkdir(parents=True, exist_ok=True)
    try:
        service = QuestionService(
            embedder=embedder, backend=backend, keyword_index=keyword,
            pair_scores=reranker, workspace_path=workspace, runtime_config=manager.snapshot,
            pretrain_backend=pretrain_backend, pretrain_label=pretrain_label,
        )
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        log.exception("工作区打开失败")
        print(f"无法打开工作区：{exc}", file=sys.stderr)
        return 1

    service.local_accounts = accounts
    metrics = Metrics()
    observed = instrument(service, metrics=metrics)
    if service.workspace is not None:
        logmod.register_audit_sink(service.workspace.record_action)
    monitor = _enable_monitor(manager.snapshot)

    def on_config_change(change):
        service.runtime_config = change.snapshot  # 检索/生成参数立即生效
        service.confidence = change.snapshot.get("retrieval.confidence")
        service.budget = int(change.snapshot.get("context.budget", service.budget))
        service.verifier.overlap = float(change.snapshot.get("verification.overlap", 0.30))
        service.verifier.similarity = float(change.snapshot.get("verification.similarity", 0.45))
        if any(key.startswith("model.pretrain_") for key in change.changed):
            try:
                pt_backend, pt_label = build_pretrain_backend(change.snapshot)
                service.set_pretrain_backend(pt_backend, label=pt_label)
            except Exception as exc:
                log.warning("训练前模型热更新失败：%s", exc)
        log.info("配置已更新 revision=%s 变更=%s", change.snapshot.revision, ", ".join(change.changed))
        logmod.audit("修改配置", target="config.json", result="ok",
                     detail=", ".join(change.changed) or "无字段变化")

    manager.subscribe(on_config_change)

    window = MainWindow(observed, config=manager, metrics=metrics, monitor=monitor)
    window.resize(
        int(manager.get("app.window_width", 1200)),
        int(manager.get("app.window_height", 760)),
    )
    window.show()
    if model_resolution.requested and not model_resolution.found:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(400, lambda: _warn_missing_model(window, model_resolution, manager.user_path))

    exit_code = app.exec()
    if monitor is not None:
        report = monitor.stop()
        log.info("RSS 观测：%s", report.reason)
        if report.leak:
            log.warning("疑似内存泄漏：%s", report.reason)
    logmod.audit("退出", result="ok", detail=f"exit={exit_code}")
    logging.shutdown()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
