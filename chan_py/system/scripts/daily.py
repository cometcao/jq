#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日一条命令：刷新 → 生成两张卡 → 自检 → 打印指纹。

设计要点（2026-12-03 教训）：
1. **20:30 之后才跑**：18:30 跑会拿到未定稿的龙虎榜（18:00 后才陆续齐），
   且板块两融仍停在 T+1，等于少半天数据。默认在 20:30 前会拒绝执行，`--force` 可强制。
2. **先补缺口**：调用 catchup.py，避免"昨天没跑"导致序列断点。
3. **交付指纹**：最后打印两张卡的 sha256 与字符数，供粘贴时自证没改。

用法：
    python scripts/daily.py              # 标准每日刷新（20:30 后）
    python scripts/daily.py --force      # 忽略时间窗
    python scripts/daily.py --no-catchup # 跳过缺口补齐
"""
import argparse
import datetime as dt
import hashlib
import io
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
BEST_AFTER = (20, 30)


def run(args, timeout=1800):
    r = subprocess.run([PY, "-B"] + args, capture_output=True, text=True,
                       encoding="utf-8", cwd=ROOT, timeout=timeout)
    return r


def step(name, args, timeout=1800, show=2):
    print(f"… {name}", flush=True)
    t0 = dt.datetime.now()
    r = run(args, timeout)
    dur = (dt.datetime.now() - t0).total_seconds()
    out = (r.stdout or "").strip().splitlines()
    tail = out[-1] if out else (r.stderr or "").strip().splitlines()[-1:] or [""]
    ok = r.returncode == 0
    print(f"  {'✓' if ok else '✗'} {name:<10} {dur:5.1f}s  {str(tail)[:80]}")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-catchup", action="store_true")
    ap.add_argument("--sectors", action="store_true",
                    help="同时更新板块层（申万面板/广度/两融/板块页），约多 3 分钟")
    a = ap.parse_args()

    now = dt.datetime.now()
    early = (now.hour, now.minute) < BEST_AFTER
    if early and not a.force:
        print(f"现在 {now:%H:%M}，早于建议时点 20:30——此时龙虎榜未定稿、板块两融仍是 T+1。")
        print("如确实要跑，加 --force；否则请 20:30 后再来。")
        return 2

    steps = []
    # 顺序很重要：必须**先刷新再补缺口**。反过来的话，当天数据必然"缺"，
    # catchup 会对每个序列跑一遍全量回补（2026-12-04 实测多花 17 分钟）。
    steps.append(("刷新", ["scripts/refresh.py"] + ([] if a.sectors else ["--skip-sectors"])))
    if not a.no_catchup:
        steps.append(("补缺口", ["scripts/catchup.py", "--days", "14"]))
    steps += [
        ("市场层", ["scripts/state.py", "--layer", "market", "--write", "--archive", "--json"]),
        ("板块层", ["scripts/state.py", "--layer", "sector", "--all-sectors"]),
        ("状态卡", ["scripts/card.py", "--out", "reports/card-market.html"]),
        ("事件卡", ["scripts/card.py", "--layer", "events", "--out", "reports/card-events.html"]),
        ("自检", ["scripts/selftest.py", "--deep"]),
    ]
    bad = []
    for name, args in steps:
        if not step(name, args):
            bad.append(name)

    print("\n卡片指纹：")
    for k, fp in (("market", "reports/card-market.html"), ("events", "reports/card-events.html")):
        p = os.path.join(ROOT, fp)
        if os.path.exists(p):
            b = io.open(p, "rb").read()
            print(f"  {k}: sha256={hashlib.sha256(b).hexdigest()[:16]} chars={len(b.decode('utf-8'))}")
    if bad:
        print(f"\n✗ 失败步骤：{', '.join(bad)}")
        return 1
    print("\n✓ 全部完成。粘贴卡片请用：python scripts/show_cards.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
