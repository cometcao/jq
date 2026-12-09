#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把两张卡片文件原样打印出来（**对账用，不是交付通道**）。

⚠️ V2.162.0 起：**不要把这个输出贴进回答**。
本 GUI 的 Markdown 管道会把 HTML 转义成纯文本，贴原文一定显示成源码
（2026-12-09 连续两次事故：套围栏是源码，不套围栏还是源码）。
交付通道已改为 render_ui 的 html 块，画框参数由 scripts/card_blocks.py 给出：

    python scripts/card_blocks.py --print    # 交付用这个
    python scripts/show_cards.py             # 只在核对内容/哈希时用

用法：
    python scripts/show_cards.py            # 两张都打印，带分隔标记
    python scripts/show_cards.py --market   # 只市场卡
    python scripts/show_cards.py --events   # 只事件卡
    python scripts/show_cards.py --hash     # 只打印 sha256 与字符数（对账用）

为什么要有这个脚本（V2.148.0）：
    2026-11-30 用户再次指出"卡片偏离约定格式"——原因是生成的文件对，
    但回答里被手写改成了表格/缩略图。交付环节无法用代码校验聊天内容，
    所以把它收敛成"一条命令打印、原样复制"，减少改写动机。

    该补丁在 V2.162.0 被取代：**"原样复制原文"这条路在本 GUI 上不成立**，
    改为"脚本出画框参数 + render_ui 渲染"（见 scripts/card_blocks.py）。
"""
import hashlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS = {
    "market": os.path.join(ROOT, "reports", "card-market.html"),
    "events": os.path.join(ROOT, "reports", "card-events.html"),
}


def main():
    args = set(sys.argv[1:])
    only = [k for k in CARDS if f"--{k}" in args]
    keys = only or list(CARDS)
    if "--hash" in args:
        for k in keys:
            fp = CARDS[k]
            if not os.path.exists(fp):
                print(f"{k}: 缺失 {fp}")
                continue
            b = io.open(fp, "rb").read()
            print(f"{k}: sha256={hashlib.sha256(b).hexdigest()[:16]} chars={len(b.decode('utf-8'))}")
        return 0
    for k in keys:
        fp = CARDS[k]
        if not os.path.exists(fp):
            print(f"<!-- {k} 缺失：{fp} -->")
            continue
        print(f"<!-- ==== {k} · {os.path.relpath(fp, ROOT)} ==== -->")
        print(io.open(fp, encoding="utf-8").read())
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
