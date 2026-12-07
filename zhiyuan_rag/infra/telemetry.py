"""全链路追踪、耗时埋点与内存泄漏判据。

成员 E 维护。三个部件：

* **contextvars 上下文**：``request_id`` / ``session_id`` / ``stage`` 随线程与协程传播，
  日志与埋点不需要层层传参。
* **``trace`` 装饰器与 ``span``**：记录同步函数、生成器与代码块的耗时，异常照常抛出。
* **``RSSMonitor``**：定时采样进程 RSS，用最小二乘拟合斜率（MB/min）判断是否存在
  持续增长；样本不足或拟合度太低时给 ``leak=None``（结论未知），不硬下结论。
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import contextvars
import functools
import inspect
import logging
import math
from threading import Event, Lock, Thread
import time

LOGGER = logging.getLogger(__name__)

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("zhiyuan_request_id", default="")
session_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("zhiyuan_session_id", default="")
stage_var: contextvars.ContextVar[str] = contextvars.ContextVar("zhiyuan_stage", default="")
attempt_var: contextvars.ContextVar[int] = contextvars.ContextVar("zhiyuan_attempt", default=0)


def context_fields() -> dict:
    """当前上下文字段；日志与压测报告共用。"""
    fields = {}
    if request_id_var.get():
        fields["request_id"] = request_id_var.get()
    if session_id_var.get():
        fields["session_id"] = session_id_var.get()
    if stage_var.get():
        fields["stage"] = stage_var.get()
    if attempt_var.get():
        fields["attempt"] = attempt_var.get()
    return fields


@contextmanager
def bind(request_id: str | None = None, session_id: str | None = None,
         stage: str | None = None, attempt: int | None = None):
    """在 ``with`` 块内绑定追踪字段，退出时恢复原值。"""
    tokens = []
    pairs = (
        (request_id_var, request_id), (session_id_var, session_id),
        (stage_var, stage), (attempt_var, attempt),
    )
    for variable, value in pairs:
        if value is not None:
            tokens.append((variable, variable.set(value)))
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass
class Span:
    """``span`` 上下文里可写的计时对象。"""

    name: str
    started: float = field(default_factory=time.perf_counter)
    fields: dict = field(default_factory=dict)
    marks: dict = field(default_factory=dict)
    logger: logging.Logger = LOGGER

    def mark(self, name: str):
        """记录相对起点的毫秒数。"""
        self.marks[name] = round((time.perf_counter() - self.started) * 1000, 3)
        return self.marks[name]

    def set(self, **fields):
        self.fields.update(fields)

    @property
    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 3)


@contextmanager
def span(name: str, *, logger: logging.Logger | None = None, level: int = logging.DEBUG, **fields):
    """代码块级计时；异常时记录 error 并原样抛出。"""
    log = logger or LOGGER
    timer = Span(name, fields=dict(fields), logger=log)
    try:
        yield timer
    except BaseException:
        log.error("%s 失败，耗时 %.1f ms", name, timer.elapsed_ms,
                  extra={"fields": {**timer.fields, **timer.marks, "elapsed_ms": timer.elapsed_ms}})
        raise
    else:
        log.log(level, "%s 完成，耗时 %.1f ms", name, timer.elapsed_ms,
                extra={"fields": {**timer.fields, **timer.marks, "elapsed_ms": timer.elapsed_ms}})


def trace(name: str | None = None, *, logger: logging.Logger | None = None,
          level: int = logging.DEBUG):
    """装饰器：同步函数与生成器都记录耗时；生成器按“消费完毕”计。"""

    def decorate(function):
        label = name or getattr(function, "__qualname__", function.__name__)
        log = logger or logging.getLogger(function.__module__)

        if inspect.isgeneratorfunction(function):
            @functools.wraps(function)
            def generator_wrapper(*args, **kwargs):
                started = time.perf_counter()
                try:
                    yield from function(*args, **kwargs)
                except BaseException:
                    log.error("%s 异常结束，耗时 %.1f ms", label,
                              (time.perf_counter() - started) * 1000, exc_info=True)
                    raise
                else:
                    log.log(level, "%s 完成，耗时 %.1f ms", label,
                            (time.perf_counter() - started) * 1000)

            return generator_wrapper

        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            try:
                result = function(*args, **kwargs)
            except BaseException:
                log.error("%s 异常结束，耗时 %.1f ms", label,
                          (time.perf_counter() - started) * 1000, exc_info=True)
                raise
            else:
                log.log(level, "%s 完成，耗时 %.1f ms", label,
                        (time.perf_counter() - started) * 1000)
                return result

        return wrapper

    return decorate


@dataclass
class MonitorReport:
    """一次 RSS 观测的结论。"""

    samples: int
    span_seconds: float
    first_mb: float
    last_mb: float
    peak_mb: float
    slope_mb_per_min: float
    r2: float
    threshold_mb_per_min: float
    leak: bool | None
    reason: str
    series: list = field(default_factory=list)

    def as_dict(self):
        return {
            "samples": self.samples,
            "span_seconds": round(self.span_seconds, 2),
            "first_mb": round(self.first_mb, 2),
            "last_mb": round(self.last_mb, 2),
            "peak_mb": round(self.peak_mb, 2),
            "slope_mb_per_min": round(self.slope_mb_per_min, 4),
            "r2": round(self.r2, 4),
            "threshold_mb_per_min": self.threshold_mb_per_min,
            "leak": self.leak,
            "reason": self.reason,
            "series": self.series,
        }


def fit_slope(points):
    """对 ``[(秒, 字节)]`` 做最小二乘，返回 ``(斜率 字节/秒, 截距, R²)``。"""
    data = [(float(x), float(y)) for x, y in points]
    if len(data) < 2:
        return 0.0, 0.0, 0.0
    mean_x = sum(x for x, _ in data) / len(data)
    mean_y = sum(y for _, y in data) / len(data)
    variance = sum((x - mean_x) ** 2 for x, _ in data)
    if variance == 0:
        return 0.0, mean_y, 0.0
    slope = sum((x - mean_x) * (y - mean_y) for x, y in data) / variance
    intercept = mean_y - slope * mean_x
    total = sum((y - mean_y) ** 2 for _, y in data)
    residual = sum((y - (slope * x + intercept)) ** 2 for x, y in data)
    r2 = 0.0 if total == 0 else max(0.0, 1 - residual / total)
    return slope, intercept, r2


def _default_sampler() -> int | None:
    """当前进程 RSS（字节）；没有 psutil 时返回 None。"""
    try:
        import psutil
    except ImportError:
        return None
    try:
        return int(psutil.Process().memory_info().rss)
    except Exception:
        return None


class RSSMonitor:
    """后台采样 RSS 并给出泄漏判据。

    判定条件：样本数 ≥ ``min_samples``、跨度 ≥ ``min_span_seconds``、拟合 R² ≥ 0.5
    且斜率超过阈值才判 ``leak=True``；明显下降或平缓判 ``False``；样本不足判 ``None``。
    """

    def __init__(self, *, interval: float = 30.0, threshold_mb_per_min: float = 0.5,
                 sampler=None, min_samples: int = 5, min_span_seconds: float = 60.0,
                 max_points: int = 2000, clock=None):
        self.interval = max(0.05, float(interval))
        self.threshold_mb_per_min = float(threshold_mb_per_min)
        self.sampler = sampler or _default_sampler
        self.clock = clock or time.monotonic
        self.min_samples = min_samples
        self.min_span_seconds = min_span_seconds
        self._points: deque = deque(maxlen=max_points)
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._started_at: float | None = None
        self.unavailable_reason = ""

    # ------------------------------------------------------------ 生命周期
    def start(self) -> "RSSMonitor":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._started_at = self.clock()
        if self.sampler() is None:
            self.unavailable_reason = "psutil 不可用，未采集 RSS"
            LOGGER.warning(self.unavailable_reason)
            return self
        self.sample()
        self._thread = Thread(target=self._loop, name="zhiyuan-rss", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 2.0) -> MonitorReport:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        return self.report()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self):
        while not self._stop.wait(self.interval):
            self.sample()

    # ------------------------------------------------------------ 采样
    def sample(self, rss: int | None = None, *, at: float | None = None):
        value = self.sampler() if rss is None else rss
        if value is None:
            return None
        timestamp = self.clock() if at is None else at
        with self._lock:
            self._points.append((timestamp, int(value)))
        return value

    record = sample

    @property
    def points(self):
        with self._lock:
            return list(self._points)

    # ------------------------------------------------------------ 结论
    def report(self) -> MonitorReport:
        points = self.points
        if not points:
            return MonitorReport(
                0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, self.threshold_mb_per_min, None,
                self.unavailable_reason or "没有采样点",
            )
        first_t = points[0][0]
        series = [(round(t - first_t, 3), round(rss / 1024 / 1024, 2)) for t, rss in points]
        span = points[-1][0] - first_t
        slope_bytes, _, r2 = fit_slope([(t - first_t, rss) for t, rss in points])
        slope_mb = slope_bytes / 1024 / 1024 * 60
        peak_mb = max(rss for _, rss in points) / 1024 / 1024
        first_mb = points[0][1] / 1024 / 1024
        last_mb = points[-1][1] / 1024 / 1024
        if len(points) < self.min_samples or span < self.min_span_seconds:
            leak, reason = None, (
                f"样本不足（{len(points)} 点 / {span:.0f} s），需要 ≥ {self.min_samples} 点 "
                f"且跨度 ≥ {self.min_span_seconds:.0f} s"
            )
        elif slope_mb <= self.threshold_mb_per_min:
            leak, reason = False, (
                f"RSS 斜率 {slope_mb:.2f} MB/min 低于阈值 {self.threshold_mb_per_min}，未见持续增长"
            )
        elif r2 < 0.5:
            leak, reason = None, f"R²={r2:.2f} 过低，RSS 波动不呈线性趋势，暂不判定"
        else:
            leak, reason = True, (
                f"RSS 以 {slope_mb:.2f} MB/min 持续增长（阈值 {self.threshold_mb_per_min}），"
                f"峰值 {peak_mb:.1f} MB"
            )
        return MonitorReport(
            len(points), span, first_mb, last_mb, peak_mb, slope_mb, r2,
            self.threshold_mb_per_min, leak, reason, series,
        )


class Metrics:
    """线程安全的计数/耗时聚合，给诊断页与压测报告用。"""

    def __init__(self, max_samples: int = 2000):
        self._lock = Lock()
        self._values: dict[str, deque] = {}
        self._counters: dict[str, float] = {}
        self._max_samples = max_samples

    def observe(self, name: str, value: float):
        with self._lock:
            bucket = self._values.setdefault(name, deque(maxlen=self._max_samples))
            bucket.append(float(value))

    def increment(self, name: str, amount: float = 1.0):
        with self._lock:
            self._counters[name] = self._counters.get(name, 0.0) + amount

    def values(self, name: str):
        with self._lock:
            return list(self._values.get(name, ()))

    def summary(self) -> dict:
        with self._lock:
            snapshot = {name: list(values) for name, values in self._values.items()}
            counters = dict(self._counters)
        return {name: _describe(values) for name, values in snapshot.items()} | {
            f"count.{name}": value for name, value in counters.items()
        }


def _describe(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
        return round(ordered[index], 3)

    return {
        "count": len(ordered),
        "mean": round(sum(ordered) / len(ordered), 3),
        "min": round(ordered[0], 3),
        "max": round(ordered[-1], 3),
        "p50": percentile(0.5),
        "p95": percentile(0.95),
    }


def estimate_text_tokens(text: str) -> int:
    """没有后端分词器时的保守估算。"""
    from ..core.splitter import estimate_tokens

    return estimate_tokens(text)


class ObservedService:
    """给 ``QuestionService`` 套一层观测：写问答日志、记指标、绑定 request_id。

    只代理 ``events`` / ``session_events``，其余属性原样透传，UI 不需要改动。
    """

    def __init__(self, service, *, logger: logging.Logger | None = None, metrics: Metrics | None = None):
        self._service = service
        self.logger = logger or logging.getLogger("zhiyuan.qa")
        self.metrics = metrics or Metrics()

    def __getattr__(self, name):
        return getattr(self._service, name)

    def __setattr__(self, name, value):
        if name in {"_service", "logger", "metrics"}:
            object.__setattr__(self, name, value)
        else:
            setattr(self._service, name, value)

    # ------------------------------------------------------------ 事件包装
    def events(self, request_id, query, cancelled=None, **options):
        return self._observe(
            self._service.events(request_id, query, cancelled, **options),
            request_id, query, options,
        )

    def session_events(self, session_id, request_id, query, cancelled, **options):
        return self._observe(
            self._service.session_events(session_id, request_id, query, cancelled, **options),
            request_id, query, {"session_id": session_id, **options},
        )

    def _observe(self, stream, request_id, query, options):
        started = time.perf_counter()
        first_token_ms = None
        hit_ids: list = []
        text_parts: list[str] = []
        fields_extra: dict = {}
        with bind(request_id=str(request_id), session_id=options.get("session_id") or None):
            try:
                for event in stream:
                    kind = event.get("type")
                    if kind == "delta":
                        if first_token_ms is None:
                            first_token_ms = (time.perf_counter() - started) * 1000
                        text_parts.append(event.get("text") or "")
                    elif kind == "stage" and event.get("stage") in {"rrf", "vector"}:
                        if event.get("stage") == "rrf" and event.get("status") == "complete":
                            hit_ids = [item.get("chunk_id") for item in event.get("items") or []][:10]
                        fields_extra.setdefault("stage_status", {})[event.get("stage")] = event.get("status")
                    elif kind == "budget":
                        fields_extra["tokens_in"] = event.get("tokens")
                        fields_extra["budget"] = event.get("limit")
                    elif kind == "done":
                        fields_extra["status"] = event.get("status", "ok")
                        fields_extra["citations"] = len(event.get("citations") or {})
                    elif kind == "error":
                        fields_extra["status"] = "error"
                        fields_extra["error_code"] = event.get("code")
                    yield event
            except BaseException:
                fields_extra["status"] = "error"
                fields_extra.setdefault("error_code", "EXCEPTION")
                raise
            finally:
                total_ms = (time.perf_counter() - started) * 1000
                answer = "".join(text_parts)
                status = fields_extra.get("status", "cancelled")
                tokens_out = estimate_text_tokens(answer) if answer else 0
                if "tokens_in" not in fields_extra:
                    tokens_in = 0
                    for message in options.get("history") or []:
                        if isinstance(message, dict):
                            tokens_in += estimate_text_tokens(str(message.get("content", "")))
                        elif isinstance(message, (tuple, list)):
                            tokens_in += sum(estimate_text_tokens(str(part)) for part in message)
                        else:
                            tokens_in += estimate_text_tokens(str(message))
                    fields_extra["tokens_in"] = tokens_in
                fields = {
                    "request_id": str(request_id),
                    "session_id": options.get("session_id") or "-",
                    "query_len": len(query or ""),
                    "query_hash": _short_hash(query or ""),
                    "top_k": _option(self._service, "runtime_config", "retrieval.top_k", 8),
                    "hit_ids": hit_ids,
                    "first_token_ms": round(first_token_ms, 1) if first_token_ms is not None else None,
                    "total_ms": round(total_ms, 1),
                    "tokens_in": fields_extra.get("tokens_in"),
                    "tokens_out": tokens_out,
                    "citations": fields_extra.get("citations", 0),
                    "status": status,
                    **({"error_code": fields_extra["error_code"]} if fields_extra.get("error_code") else {}),
                }
                self.metrics.observe("qa.total_ms", total_ms)
                if first_token_ms is not None:
                    self.metrics.observe("qa.first_token_ms", first_token_ms)
                self.metrics.observe("qa.tokens_out", tokens_out)
                self.metrics.increment(f"qa.status.{status}")
                level = logging.INFO if status in {"ok", "excerpt", "no_evidence", "unverified"} else logging.WARNING
                self.logger.log(level, "问答结束 request=%s status=%s 用时 %.0f ms",
                                str(request_id)[:12], status, total_ms, extra={"fields": fields})


def _short_hash(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _option(service, attribute: str, dotted: str, default):
    config = getattr(service, attribute, None)
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if getter is None:
        return default
    try:
        return getter(dotted, default)
    except TypeError:
        return default


def instrument(service, *, logger: logging.Logger | None = None, metrics: Metrics | None = None):
    """幂等包装：已经是 :class:`ObservedService` 时原样返回。"""
    if isinstance(service, ObservedService):
        return service
    return ObservedService(service, logger=logger, metrics=metrics)
