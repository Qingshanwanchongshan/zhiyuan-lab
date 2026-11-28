"""Password hashing, request principals, RBAC decorators, and allowlist redaction."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import hashlib
import hmac
import inspect
import os
import re
from typing import Callable, Iterable, Iterator, Mapping

PBKDF2_ITERATIONS = 210_000
_CURRENT: ContextVar["Principal | None"] = ContextVar("zhiyuan_principal", default=None)


class AuthenticationError(PermissionError):
    pass


class AuthorizationError(PermissionError):
    pass


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    role: str = "user"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS, salt: bytes | None = None) -> str:
    if len(password) < 8:
        raise ValueError("密码至少需要 8 个字符")
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt_hex, expected_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds),
        )
        return hmac.compare_digest(actual, bytes.fromhex(expected_hex))
    except (ValueError, TypeError):
        return False


@contextmanager
def as_principal(principal: Principal) -> Iterator[Principal]:
    token = _CURRENT.set(principal)
    try:
        yield principal
    finally:
        _CURRENT.reset(token)


def current_principal() -> Principal:
    principal = _CURRENT.get()
    if principal is None:
        raise AuthenticationError("当前操作没有已认证账号")
    return principal


def require_role(*roles: str):
    allowed = frozenset(roles)
    if not allowed:
        raise ValueError("require_role 至少需要一个角色")

    def decorate(function):
        @wraps(function)
        def guarded(*args, **kwargs):
            principal = current_principal()
            if principal.role not in allowed:
                raise AuthorizationError(f"角色 {principal.role} 无权执行 {function.__name__}")
            return function(*args, **kwargs)
        return guarded
    return decorate


def _owner_of(value, field: str):
    if isinstance(value, Mapping):
        return value.get(field)
    return getattr(value, field, None)


def scope_to_owner(owner_arg: str = "owner_id", *, result_field: str = "owner_id"):
    """Force non-admin calls into their own owner scope and validate returned objects.

    The decorated function must expose ``owner_arg`` or accept ``**kwargs``. This makes
    missing ownership predicates fail closed instead of silently returning global data.
    """
    def decorate(function):
        signature = inspect.signature(function)
        accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
        if owner_arg not in signature.parameters and not accepts_kwargs:
            raise TypeError(f"{function.__name__} 必须声明 {owner_arg} 参数")

        @wraps(function)
        def guarded(*args, **kwargs):
            principal = current_principal()
            bound = signature.bind_partial(*args, **kwargs)
            requested = bound.arguments.get(owner_arg)
            if not principal.is_admin:
                if requested is not None and int(requested) != principal.user_id:
                    raise AuthorizationError("已拦截水平越权访问")
                kwargs[owner_arg] = principal.user_id
            result = function(*args, **kwargs)
            if principal.is_admin:
                return result
            values = result if isinstance(result, (list, tuple, set)) else [result]
            for value in values:
                if value is None:
                    continue
                owner = _owner_of(value, result_field)
                if owner is None or int(owner) != principal.user_id:
                    raise AuthorizationError("数据层返回了作用域外的数据")
            return result
        return guarded
    return decorate


DEFAULT_SENSITIVE = (
    re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*([^\s,;]+)"),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


class Redactor:
    """Regex redaction with explicit allowlist patterns applied before masking."""

    def __init__(self, allow_patterns: Iterable[str] = (), mask: str = "***"):
        self.allow = [re.compile(pattern) for pattern in allow_patterns]
        self.mask = mask

    def redact(self, value: object) -> str:
        text = str(value)
        protected: list[str] = []

        def protect(match):
            protected.append(match.group(0))
            return f"\x00ALLOW{len(protected) - 1}\x00"

        for pattern in self.allow:
            text = pattern.sub(protect, text)
        for index, pattern in enumerate(DEFAULT_SENSITIVE):
            if index == 0:
                text = pattern.sub(lambda match: f"{match.group(1)}={self.mask}", text)
            else:
                text = pattern.sub(self.mask, text)
        for index, original in enumerate(protected):
            text = text.replace(f"\x00ALLOW{index}\x00", original)
        return text
