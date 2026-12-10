#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""子进程启动的唯一入口：永远带 -B 且禁用字节码写入。

为什么需要它（2026-12-10 bug）：
    refresh.py 用 `subprocess.run([PY] + args)` 拉起 13 个子步骤，子进程 import 时
    就地写 scripts/__pycache__，而 selftest 有一条硬断言「scripts 无 __pycache__」。
    结果是**交付前的自检被交付流程自己踩坏**：只要 refresh 真干活，selftest 必挂。

    只修 refresh.py 不够：test_regression.py 起 card.py 也会写，换个入口又漏。
    所以把「怎么启动子进程」收成一个函数，并配一条静态断言（见 test_units.py）
    禁止任何脚本再裸写 subprocess.run([sys.executable, ...])。
"""
import os
import subprocess
import sys

PY = sys.executable
PYB = [PY, "-B"]


def child_env(extra=None):
    """子进程环境：显式禁止写 .pyc（-B 只管本进程，环境变量管整棵树）。"""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def run(args, cwd=None, timeout=None, env=None):
    """等价于 subprocess.run([PY, '-B'] + args, ...)。args 不含解释器本身。"""
    return subprocess.run(PYB + list(args), cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", timeout=timeout,
                          env=child_env(env))
