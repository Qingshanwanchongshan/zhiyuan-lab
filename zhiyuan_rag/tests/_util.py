"""测试用临时目录。

不用 tempfile.mkdtemp：当前机器上 mkdtemp 建出来的目录带受限权限，
Python 自己都写不进去；改用 os.makedirs 建在工作区里，测完删掉。
"""
from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
from pathlib import Path

_WORK = Path(__file__).resolve().parent / "_work"
_counter = 0


@contextmanager
def temp_dir(name: str = "case"):
    global _counter
    _WORK.mkdir(parents=True, exist_ok=True)
    _counter += 1
    path = _WORK / f"{name}_{os.getpid()}_{_counter}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
