"""三层配置：内置默认 → 用户 JSON → 环境变量/命令行覆盖。

成员 E 维护。特点：

* **校验与回退**：按 :mod:`config/config_schema.json` 逐字段校验；类型不对回退默认值，
  数值越界按边界收敛，未知字段丢弃，所有修正都写进 ``ConfigSnapshot.issues`` 并在日志中留痕。
* **坏文件不崩**：用户 JSON 解析失败时改名为 ``config.json.bad-<时间>`` 后按默认值启动。
* **原子热重载**：``update_config`` 先构造并校验一份新配置，落盘成功后才整体替换引用；
  读取方拿到的始终是完整的不可变快照，不会读到半更新的字典。
* **可判定重启**：schema 中 ``x-reload: false`` 的字段改动后由 :meth:`ConfigChange.needs_restart`
  标记，界面据此提示“已保存”或“重启后生效”。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any, Callable, Mapping

from . import resource

LOGGER = logging.getLogger(__name__)
_MISSING = object()
_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


class ConfigError(Exception):
    """配置文件无法作为默认值使用，或写入失败。"""


@dataclass(frozen=True)
class ConfigIssue:
    """一条校验/回退记录。``severity`` 为 ``warning`` 或 ``error``。"""

    path: str
    message: str
    severity: str = "warning"

    def __str__(self):
        return f"{self.path}: {self.message}"


@dataclass(frozen=True)
class ConfigChange:
    """一次配置更新/重载的结果。"""

    snapshot: "ConfigSnapshot"
    changed: tuple[str, ...] = ()
    reload_required: tuple[str, ...] = ()
    persisted: bool = False
    path: str = ""

    def needs_restart(self) -> bool:
        return bool(self.reload_required)


@dataclass(frozen=True)
class ConfigSnapshot:
    """不可变配置快照。读取方只依赖本对象，不直接持有内部字典。"""

    data: Mapping[str, Any]
    path: str
    issues: tuple[ConfigIssue, ...] = ()
    origins: Mapping[str, str] = field(default_factory=dict)
    revision: int = 0
    loaded_at: str = ""

    def get(self, dotted: str, default=None):
        """按 ``a.b.c`` 取值；键不存在时返回 ``default``。"""
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return default
            node = node[part]
        return node

    def section(self, name: str) -> Mapping[str, Any]:
        value = self.data.get(name)
        return value if isinstance(value, Mapping) else MappingProxyType({})

    def as_dict(self) -> dict:
        """返回可修改的深拷贝，供导出或测试使用。"""
        return _thaw(self.data)

    def origin(self, dotted: str) -> str:
        return self.origins.get(dotted, "default")

    @property
    def has_errors(self) -> bool:
        return any(issue.severity == "error" for issue in self.issues)

    def summary(self) -> str:
        if not self.issues:
            return "配置校验通过"
        errors = sum(1 for issue in self.issues if issue.severity == "error")
        return f"配置有 {len(self.issues)} 处修正（{errors} 处回退默认值）"


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _flatten(data: Mapping, prefix: str = "") -> dict[str, Any]:
    """把嵌套配置拍平成 ``a.b``，用于比较变更与记录来源。"""
    flat: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


def _merge(base: dict, patch: Mapping) -> dict:
    """递归合并；``patch`` 中的 ``None`` 表示显式清空。"""
    result = deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = _thaw(value)
    return result


def _expand_dotted(patch: Mapping) -> dict:
    """接受 ``{"retrieval.top_k": 6}`` 与嵌套字典两种写法。"""
    if not any("." in str(key) for key in patch):
        return _thaw(patch)
    nested: dict[str, Any] = {}
    for key, value in patch.items():
        if "." not in str(key):
            nested[key] = _thaw(value)
            continue
        cursor = nested
        parts = str(key).split(".")
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = _thaw(value)
    return nested


def _type_ok(value, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, (list, tuple))
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _coerce(value, types: tuple[str, ...]):
    """宽松转换：只做明确无歧义的转换，例如 ``"3"`` → ``3``。"""
    if isinstance(value, str):
        text = value.strip()
        if "integer" in types:
            try:
                return int(text)
            except ValueError:
                pass
        if "number" in types:
            try:
                return float(text)
            except ValueError:
                pass
        if "boolean" in types:
            lowered = text.lower()
            if lowered in _TRUE:
                return True
            if lowered in _FALSE:
                return False
    if isinstance(value, float) and "integer" in types and value.is_integer():
        return int(value)
    return _MISSING


def _schema_default(node: Mapping):
    if "default" in node:
        return deepcopy(node["default"])
    types = node.get("type")
    if types == "null" or (isinstance(types, list) and "null" in types):
        return None
    return _MISSING


def _validate(node: Mapping, value, path: str, issues: list[ConfigIssue]):
    """按 schema 校验并返回修正后的值；无法修正时返回 ``_MISSING``。"""
    types = node.get("type")
    if types is None:
        return value
    allowed = tuple(types) if isinstance(types, list) else (types,)
    if not any(_type_ok(value, name) for name in allowed):
        coerced = _coerce(value, allowed)
        if coerced is not _MISSING:
            issues.append(ConfigIssue(path, f"已自动转换 {value!r} → {coerced!r}", "warning"))
            value = coerced
        else:
            fallback = _schema_default(node)
            if fallback is _MISSING:
                issues.append(ConfigIssue(path, f"类型应为 {'/'.join(allowed)}，收到 {value!r}", "error"))
                return _MISSING
            issues.append(ConfigIssue(
                path, f"类型应为 {'/'.join(allowed)}，收到 {value!r}，已回退默认值 {fallback!r}", "error",
            ))
            return fallback

    if "enum" in node and value not in node["enum"]:
        fallback = _schema_default(node)
        issues.append(ConfigIssue(
            path, f"取值 {value!r} 不在 {node['enum']} 中，已回退 {fallback!r}", "error",
        ))
        return fallback

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum, maximum = node.get("minimum"), node.get("maximum")
        if minimum is not None and value < minimum:
            issues.append(ConfigIssue(path, f"{value!r} 小于下限，已收敛为 {minimum!r}", "warning"))
            value = minimum
        if maximum is not None and value > maximum:
            issues.append(ConfigIssue(path, f"{value!r} 超过上限，已收敛为 {maximum!r}", "warning"))
            value = maximum

    if isinstance(value, Mapping):
        properties = node.get("properties", {})
        required = set(node.get("required", ()))
        result: dict[str, Any] = {}
        for name, child in properties.items():
            child_path = f"{path}.{name}" if path else name
            if name in value:
                checked = _validate(child, value[name], child_path, issues)
                if checked is not _MISSING:
                    result[name] = checked
            else:
                fallback = _schema_default(child)
                if fallback is not _MISSING:
                    result[name] = fallback
                elif name in required:
                    issues.append(ConfigIssue(child_path, "缺少必填项且无默认值", "error"))
        for name, item in value.items():
            if name in properties:
                continue
            if node.get("additionalProperties") is False:
                issues.append(ConfigIssue(
                    f"{path}.{name}" if path else name, "未知配置项，已忽略", "warning",
                ))
            else:
                result[name] = item
        return result
    return value


def _restart_keys(schema: Mapping, prefix: str = "") -> dict[str, bool]:
    """收集每个叶子字段是否需要重启（``x-reload``）。"""
    keys: dict[str, bool] = {}
    for name, child in schema.get("properties", {}).items():
        path = f"{prefix}.{name}" if prefix else name
        if child.get("type") == "object" and "properties" in child:
            keys.update(_restart_keys(child, path))
        else:
            keys[path] = bool(child.get("x-reload", True))
    return keys


def _env_overrides(schema: Mapping, environ: Mapping[str, str] | None = None) -> dict:
    """``ZHIYUAN_RETRIEVAL_TOP_K=6`` → ``retrieval.top_k``。"""
    environ = os.environ if environ is None else environ
    leaves = _restart_keys(schema)
    nested: dict[str, Any] = {}
    for dotted in leaves:
        name = "ZHIYUAN_" + dotted.replace(".", "_").upper()
        if name not in environ:
            continue
        raw = environ[name]
        node = _find_node(schema, dotted.split("."))
        value: Any = raw
        allowed = tuple(node.get("type")) if isinstance(node.get("type"), list) else (node.get("type"),)
        if "integer" in allowed:
            try:
                value = int(raw)
            except ValueError:
                LOGGER.warning("环境变量 %s=%r 不是整数，已忽略", name, raw)
                continue
        elif "number" in allowed:
            try:
                value = float(raw)
            except ValueError:
                LOGGER.warning("环境变量 %s=%r 不是数字，已忽略", name, raw)
                continue
        elif "boolean" in allowed:
            lowered = raw.strip().lower()
            if lowered not in _TRUE | _FALSE:
                LOGGER.warning("环境变量 %s=%r 不是布尔值，已忽略", name, raw)
                continue
            value = lowered in _TRUE
        cursor = nested
        parts = dotted.split(".")
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = value
    return nested


def _find_node(schema: Mapping, parts) -> Mapping:
    node = schema
    for part in parts:
        node = node.get("properties", {}).get(part, {})
    return node


def _reduced(effective: Mapping, defaults: Mapping) -> dict:
    """只保留与默认值不同的部分，作为用户配置层落盘。"""
    result: dict[str, Any] = {}
    for key, value in effective.items():
        default = defaults.get(key, _MISSING)
        if isinstance(value, Mapping) and isinstance(default, Mapping):
            sub = _reduced(value, default)
            if sub:
                result[key] = sub
        elif default is _MISSING or value != default:
            result[key] = _thaw(value)
    return result


class ConfigManager:
    """配置的唯一入口：读取快照、更新、重置、热重载与订阅。"""

    def __init__(self, *, default_path=None, schema_path=None, user_path=None,
                 overrides: Mapping | None = None, env: Mapping[str, str] | None = None,
                 load: bool = True):
        self.default_path = Path(default_path) if default_path else resource.resource_path("config", "default_config.json")
        self.schema_path = Path(schema_path) if schema_path else resource.resource_path("config", "config_schema.json")
        self.user_path = Path(user_path) if user_path else resource.user_config_path()
        self._overrides = _expand_dotted(overrides or {})
        self._env = dict(os.environ if env is None else env)
        self._lock = RLock()
        self._subscribers: list[Callable[[ConfigChange], None]] = []
        self._snapshot: ConfigSnapshot | None = None
        self._defaults: dict = {}
        self._schema: dict = {}
        self._restart: dict[str, bool] = {}
        self._revision = 0
        self._load_schema()
        if load:
            self.reload(force=True)

    # ---------------------------------------------------------------- 读取
    def _load_schema(self):
        try:
            self._schema = json.loads(self.schema_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"配置 schema 读取失败：{self.schema_path}：{exc}") from exc
        self._restart = _restart_keys(self._schema)
        try:
            raw_defaults = json.loads(self.default_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"默认配置读取失败：{self.default_path}：{exc}") from exc
        issues: list[ConfigIssue] = []
        checked = _validate(self._schema, raw_defaults, "", issues)
        errors = [issue for issue in issues if issue.severity == "error"]
        if errors:
            raise ConfigError("默认配置未通过校验：" + "；".join(str(issue) for issue in errors))
        self._defaults = checked

    @property
    def defaults(self) -> dict:
        return deepcopy(self._defaults)

    @property
    def schema(self) -> dict:
        return deepcopy(self._schema)

    @property
    def restart_keys(self) -> dict[str, bool]:
        return dict(self._restart)

    @property
    def snapshot(self) -> ConfigSnapshot:
        if self._snapshot is None:
            self.reload(force=True)
        return self._snapshot

    def get(self, dotted: str, default=None):
        return self.snapshot.get(dotted, default)

    def section(self, name: str):
        return self.snapshot.section(name)

    # ---------------------------------------------------------------- 组装
    def _user_layer(self) -> tuple[dict, list[ConfigIssue]]:
        """读取用户 JSON；坏文件改名后继续，返回空层。"""
        issues: list[ConfigIssue] = []
        if not self.user_path.exists():
            return {}, issues
        try:
            raw = json.loads(self.user_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            backup = self._quarantine()
            issues.append(ConfigIssue(
                "config.json", f"解析失败（{exc}），已备份到 {backup.name} 并回退默认配置", "error",
            ))
            LOGGER.error("用户配置损坏，已隔离为 %s：%s", backup, exc)
            return {}, issues
        if not isinstance(raw, dict):
            backup = self._quarantine()
            issues.append(ConfigIssue(
                "config.json", f"顶层必须是对象，已备份到 {backup.name} 并回退默认配置", "error",
            ))
            return {}, issues
        return raw, issues

    def _quarantine(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = self.user_path.with_name(f"{self.user_path.name}.bad-{stamp}")
        try:
            self.user_path.replace(backup)
        except OSError as exc:
            LOGGER.error("配置备份失败：%s", exc)
        return backup

    def _assemble(self) -> ConfigSnapshot:
        issues: list[ConfigIssue] = []
        user, user_issues = self._user_layer()
        issues.extend(user_issues)
        env_layer = _env_overrides(self._schema, self._env)
        merged = _merge(self._defaults, user)
        merged = _merge(merged, env_layer)
        merged = _merge(merged, self._overrides)
        checked = _validate(self._schema, merged, "", issues)
        if checked is _MISSING:
            raise ConfigError("配置合并后无法通过校验")

        origins: dict[str, str] = {}
        for layer, data in (
            ("default", self._defaults), ("user", user), ("environment", env_layer),
            ("runtime", self._overrides),
        ):
            for key in _flatten(data):
                origins[key] = layer
        self._revision += 1
        return ConfigSnapshot(
            data=_freeze(checked),
            path=str(self.user_path),
            issues=tuple(issues),
            origins=MappingProxyType(origins),
            revision=self._revision,
            loaded_at=datetime.now().isoformat(timespec="seconds"),
        )

    # ---------------------------------------------------------------- 变更
    def reload(self, *, force: bool = False) -> ConfigChange:
        """重新读取用户配置并原子替换快照。"""
        with self._lock:
            old = self._snapshot
            new = self._assemble()
            self._snapshot = new
            if old is None or force:
                changed: tuple[str, ...] = ()
            else:
                before = _flatten(_thaw(old.data))
                after = _flatten(_thaw(new.data))
                changed = tuple(sorted(
                    key for key in set(before) | set(after)
                    if before.get(key, _MISSING) != after.get(key, _MISSING)
                ))
            change = ConfigChange(new, changed, self._restart_for(changed), False, str(self.user_path))
        self._notify(change)
        return change

    def update(self, patch: Mapping, *, persist: bool = True) -> ConfigChange:
        """校验后更新；默认先落盘再替换内存引用。

        ``patch`` 支持嵌套字典或 ``{"retrieval.top_k": 6}``。校验失败不会破坏当前配置。
        """
        nested = _expand_dotted(patch)
        with self._lock:
            current = _thaw(self.snapshot.data)
            candidate = _merge(current, nested)
            issues: list[ConfigIssue] = []
            checked = _validate(self._schema, candidate, "", issues)
            if checked is _MISSING:
                raise ConfigError("更新后的配置未通过校验")
            errors = [issue for issue in issues if issue.severity == "error"]
            if errors:
                raise ConfigError("配置未保存：" + "；".join(str(issue) for issue in errors))
            flat_before = _flatten(current)
            flat_after = _flatten(checked)
            changed = tuple(sorted(
                key for key in set(flat_before) | set(flat_after)
                if flat_before.get(key, _MISSING) != flat_after.get(key, _MISSING)
            ))
            persisted = False
            if persist:
                self._persist(checked)
                persisted = True
            self._revision += 1
            new = ConfigSnapshot(
                data=_freeze(checked), path=str(self.user_path), issues=tuple(issues),
                origins=MappingProxyType({**dict(self.snapshot.origins),
                                          **{key: "user" for key in changed}}),
                revision=self._revision, loaded_at=datetime.now().isoformat(timespec="seconds"),
            )
            self._snapshot = new
            change = ConfigChange(new, changed, self._restart_for(changed), persisted, str(self.user_path))
        self._notify(change)
        return change

    def reset(self, *, persist: bool = True) -> ConfigChange:
        """恢复内置默认：删除用户配置文件后重载。"""
        with self._lock:
            backup = None
            if self.user_path.exists():
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                backup = self.user_path.with_name(f"{self.user_path.name}.bak-{stamp}")
                try:
                    self.user_path.replace(backup)
                except OSError as exc:
                    raise ConfigError(f"无法移走用户配置：{exc}") from exc
            old = _flatten(_thaw(self.snapshot.data))
            self._overrides = {}
            new = self._assemble()
            changed = tuple(sorted(
                key for key in set(old) | set(_flatten(_thaw(new.data)))
                if old.get(key, _MISSING) != _flatten(_thaw(new.data)).get(key, _MISSING)
            ))
            self._snapshot = new
            change = ConfigChange(new, changed, self._restart_for(changed), persist, str(self.user_path))
        LOGGER.info("配置已恢复默认%s", f"，旧文件备份为 {backup.name}" if backup else "")
        self._notify(change)
        return change

    def _persist(self, effective: Mapping):
        """写用户层（只写与默认值不同的键），临时文件 + ``os.replace`` 原子替换。"""
        user_layer = _reduced(effective, self._defaults)
        payload = json.dumps(user_layer, ensure_ascii=False, indent=2) + "\n"
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.user_path.with_name(self.user_path.name + ".tmp")
        try:
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, self.user_path)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ConfigError(f"配置写入失败：{self.user_path}：{exc}") from exc

    def export(self, path) -> Path:
        """导出当前完整配置（含默认值），便于手工编辑。"""
        target = Path(path)
        target.write_text(
            json.dumps(_thaw(self.snapshot.data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        return target

    def _restart_for(self, changed) -> tuple[str, ...]:
        return tuple(key for key in changed if not self._restart.get(key, True))

    # ---------------------------------------------------------------- 订阅
    def subscribe(self, callback: Callable[[ConfigChange], None]) -> None:
        if callback not in self._subscribers:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[ConfigChange], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def _notify(self, change: ConfigChange):
        for callback in list(self._subscribers):
            try:
                callback(change)
            except Exception:  # 订阅方异常不能影响配置本身
                LOGGER.exception("配置订阅回调执行失败")

    # ---------------------------------------------------------------- 校验
    def validate(self, data: Mapping) -> tuple[dict, tuple[ConfigIssue, ...]]:
        """给外部（设置页/测试）复用的校验接口。"""
        issues: list[ConfigIssue] = []
        checked = _validate(self._schema, dict(data), "", issues)
        return ({} if checked is _MISSING else _thaw(checked)), tuple(issues)

    def describe(self) -> dict:
        """诊断页使用的配置摘要。"""
        snapshot = self.snapshot
        return {
            "path": snapshot.path,
            "exists": self.user_path.exists(),
            "revision": snapshot.revision,
            "loaded_at": snapshot.loaded_at,
            "issues": [str(issue) for issue in snapshot.issues],
            "restart_required": [key for key, reloadable in self._restart.items() if not reloadable],
            "effective": snapshot.as_dict(),
        }


def load_manager(**kwargs) -> ConfigManager:
    """便捷入口；失败时抛 :class:`ConfigError`。"""
    return ConfigManager(**kwargs)

