"""PyInstaller 打包入口：把包路径补进来再调用 main。

打包后 ``__file__`` 指向临时解压目录，真正的路径解析统一由
``zhiyuan_rag.infra.resource`` 负责；这里只负责启动。
"""

from __future__ import annotations

import multiprocessing
import sys


def run() -> int:
    from zhiyuan_rag.main import main

    return main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(run())
