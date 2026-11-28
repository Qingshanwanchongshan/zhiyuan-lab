"""运行时路径解析、便携模式判定与本地资源探测。

成员 E 维护。所有路径在这里集中计算，业务代码不再手写 ``Path(__file__)``：

* :func:`bundle_dir`     只读资源根目录（打包后是 ``sys._MEIPASS``）。
* :func:`executable_dir` 可执行文件所在目录（打包后是 exe 同级）。
* :func:`app_data_dir`   可写数据根目录（``%LOCALAPPDATA%\\Zhiyuan`` 或便携目录）。
* :func:`resolve_model`  在候选目录里找模型，避免把绝对路径写死。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os
import sys
import tempfile

APP_NAME = "Zhiyuan"
APP_VERSION = "1.0.0"
PORTABLE_FLAG = "portable.flag"
MODEL_NAME = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
MODEL_MIN_BYTES = 100 * 1024 * 1024

_TRUE = {"1", "true", "yes", "on", "y"}


def _truthy(value) -> bool:
    return str(value).strip().lower() in _TRUE


def is_frozen() -> bool:
    """当前是否运行在 PyInstaller 产物中。"""
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """只读资源根目录：打包后为 ``sys._MEIPASS``，源码运行时为包目录。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def executable_dir() -> Path:
    """可执行文件目录；源码运行时与 :func:`bundle_dir` 相同。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return bundle_dir()


def resource_path(*parts: str) -> Path:
    """读取只读资源（config、qss、图标）。

    打包后资源在 ``_MEIPASS``；允许把 ``config/`` 等目录放到 exe 同级做外置覆盖。
    """
    relative = Path(*parts)
    candidates = [bundle_dir() / relative, executable_dir() / relative]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".write-", delete=True):
            return True
    except (OSError, PermissionError):
        return False


def portable_requested(config_value=None) -> bool:
    """便携模式：环境变量 > 标记文件 > 配置文件。"""
    env = os.environ.get("ZHIYUAN_PORTABLE")
    if env is not None:
        return _truthy(env)
    for directory in (executable_dir(), bundle_dir()):
        if (directory / PORTABLE_FLAG).exists():
            return True
    return bool(config_value)


def app_data_dir(config_portable=None) -> Path:
    """可写数据目录。

    优先级：``ZHIYUAN_DATA_DIR`` > 便携模式（exe 同级 ``data/``，需可写）>
    ``%LOCALAPPDATA%\\Zhiyuan``。不写 exe 目录，避免安装到 Program Files 后无权写入。
    """
    override = os.environ.get("ZHIYUAN_DATA_DIR")
    if override:
        directory = Path(override).expanduser().resolve()
    elif portable_requested(config_portable) and _writable(executable_dir() / "data"):
        directory = executable_dir() / "data"
    else:
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")
        directory = Path(base) / APP_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def user_config_path() -> Path:
    """用户配置文件；``ZHIYUAN_CONFIG`` 可指向其它位置（测试/多套配置）。"""
    override = os.environ.get("ZHIYUAN_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    return app_data_dir() / "config.json"


def logs_dir(config_dir=None) -> Path:
    if config_dir:
        directory = Path(config_dir).expanduser()
    else:
        directory = app_data_dir() / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def default_workspace_path(config_portable=None) -> Path:
    """知识库数据库默认位置。"""
    return app_data_dir(config_portable) / "workspace.sqlite3"


def model_search_dirs(workspace_dir: Path | None = None) -> list[Path]:
    """模型候选目录，按优先级从高到低。"""
    directories = [
        executable_dir() / "models",
        bundle_dir() / "models",
        app_data_dir() / "models",
    ]
    if workspace_dir is not None:
        directories.insert(0, Path(workspace_dir) / "models")
    if os.name == "nt":
        for drive in ("D:/models", "E:/models"):
            directories.append(Path(drive))
    return [directory for index, directory in enumerate(directories)
            if directory not in directories[:index]]


@dataclass(frozen=True)
class ModelResolution:
    """模型探测结果。``found`` 为 False 时用 ``candidates`` 引导用户。"""

    found: bool
    path: Path | None
    requested: str
    candidates: tuple[Path, ...] = ()
    reason: str = ""
    size_bytes: int = 0

    @property
    def message(self) -> str:
        if self.found:
            return f"已加载模型：{self.path}"
        return self.reason or "未找到本地模型，当前以原文摘录模式运行。"


def _valid_model(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def resolve_model(value: str | None, *, search_dirs=None, min_bytes: int = 0) -> ModelResolution:
    """按“显式路径 → 候选目录同名文件 → 目录内第一个 gguf”解析模型。

    只看文件是否存在与大小，不做全盘 glob，避免卡顿和权限异常。
    """
    if not value:
        return ModelResolution(False, None, "", (), "未配置本地模型")
    requested = str(value)
    expanded = Path(requested).expanduser()
    if expanded.is_file():
        size = expanded.stat().st_size
        if size <= 0 or size < min_bytes:
            return ModelResolution(
                False, None, requested, (), f"模型文件不完整（{expanded.name} 仅 {size} 字节），请重新下载。",
            )
        return ModelResolution(True, expanded.resolve(), requested, (expanded.resolve(),), "", size)
    if expanded.is_absolute():
        candidates = []
        reason = f"配置的模型不存在：{expanded}"
    else:
        directories = list(search_dirs or model_search_dirs())
        matches = [directory / expanded.name for directory in directories]
        matches = [path.resolve() for path in matches if _valid_model(path)]
        candidates = matches
        reason = f"在配置路径与 {len(directories)} 个候选目录中都没有找到 {expanded.name}"
        if matches:
            chosen = matches[0]
            return ModelResolution(True, chosen, requested, tuple(matches), "", chosen.stat().st_size)
        # 目录里或许有别的 gguf：列出来让用户选，不擅自替换。
        discovered = []
        for directory in directories:
            if directory.is_dir():
                discovered.extend(sorted(directory.glob("*.gguf")))
        candidates = discovered
        if discovered:
            reason = f"没有找到 {expanded.name}，但发现 {len(discovered)} 个其它 GGUF，请在设置中选择。"
    return ModelResolution(False, None, requested, tuple(candidates), reason)


@dataclass(frozen=True)
class ResourceReport:
    """启动自检：目录可用性 + 组件状态。"""

    python: str
    frozen: bool
    portable: bool
    bundle_dir: str
    data_dir: str
    config_path: str
    log_dir: str
    workspace_path: str
    writable: bool
    model: ModelResolution
    missing_packages: tuple[str, ...] = ()
    optional_missing: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self):
        return {
            "python": self.python,
            "frozen": self.frozen,
            "portable": self.portable,
            "bundle_dir": self.bundle_dir,
            "data_dir": self.data_dir,
            "config_path": self.config_path,
            "log_dir": self.log_dir,
            "workspace_path": self.workspace_path,
            "writable": self.writable,
            "model": {
                "found": self.model.found,
                "path": str(self.model.path) if self.model.path else None,
                "message": self.model.message,
                "candidates": [str(path) for path in self.model.candidates],
            },
            "missing_packages": list(self.missing_packages),
            "optional_missing": list(self.optional_missing),
            "notes": list(self.notes),
        }


def missing_packages(packages=("PySide6", "numpy", "pypdf")) -> tuple[str, ...]:
    """按导入名检查关键依赖，供启动自检与部署文档使用。"""
    import importlib.util

    missing = []
    for name in packages:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(name)
    return tuple(missing)


def describe_environment(model_path: str | None = None, *, config_path=None, log_dir=None,
                         workspace_path=None, portable=None) -> ResourceReport:
    """汇总环境信息；``--check`` 与诊断页共用。"""
    data_dir = app_data_dir(portable)
    config_file = Path(config_path) if config_path else user_config_path()
    log_directory = Path(log_dir) if log_dir else data_dir / "logs"
    workspace = Path(workspace_path) if workspace_path else default_workspace_path(portable)
    notes = []
    if is_frozen():
        notes.append("运行于 PyInstaller 打包产物")
    if portable_requested(portable):
        notes.append("便携模式已开启")
    return ResourceReport(
        python=sys.version.split()[0],
        frozen=is_frozen(),
        portable=portable_requested(portable),
        bundle_dir=str(bundle_dir()),
        data_dir=str(data_dir),
        config_path=str(config_file),
        log_dir=str(log_directory),
        workspace_path=str(workspace),
        writable=_writable(data_dir),
        model=resolve_model(model_path),
        missing_packages=missing_packages(),
        optional_missing=missing_packages(("pdfplumber", "jieba", "onnxruntime")),
        notes=tuple(notes),
    )
