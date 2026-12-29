#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令补齐"漏跑的日子"。

背景（2026-12-03）：昨天没跑刷新 → 12-01/12-02 序列缺口 → 手工逐来源回补，
花了 15 分钟且踩到多个 latent bug。本脚本把这件事收敛成一条命令：

    python scripts/catchup.py                 # 自动找缺口 → 逐序列回补 → 复核
    python scripts/catchup.py --days 7        # 只看最近 7 天
    python scripts/catchup.py --sectors       # 同时补申万板块历史（慢，约 2 分钟）
    python scripts/catchup.py --dry-run       # 只报告缺口，不回补

退出码：0 = 无缺口；1 = 仍有缺口（会打印剩余缺口与原因）。
"""
import argparse
import datetime as dt
import glob
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
HIST = os.path.join(ROOT, "data", "history")

# 可回补的日频序列 → 回补函数名（history.py 里的方法）
BACKFILL = {
    "MKT_TURNOVER": "backfill_turnover_official",
    "MKT_DR007": "backfill_dr007",
    "MKT_CGB10Y": "backfill_cgb",
    "MKT_MARGIN_BAL": "backfill_margin",
    "MKT_MARGIN_BAL_SZ": "backfill_margin_sz",
    "RTL_MARGIN_INVESTORS": "backfill_margin_inv",
    "MKT_MARGIN_COLLATERAL": "backfill_collateral",
}
# 回补函数的默认参数（历史遗留签名不一致）
ARGS = {"backfill_margin": 60, "backfill_margin_inv": 60, "backfill_dr007": 3, "backfill_cgb": 30}


def trade_days(days=14):
    """最近 N 个自然日里的交易日（周一至周五；法定节假日不在源码内，仅作缺口参照）。"""
    out = []
    d = dt.date.today()
    for i in range(days):
        x = d - dt.timedelta(days=i)
        if x.weekday() < 5:
            out.append(x.isoformat())
    return sorted(out)


def have_dates(iid):
    fp = os.path.join(HIST, iid + ".jsonl")
    if not os.path.exists(fp):
        return set()
    out = set()
    for line in io.open(fp, encoding="utf-8").read().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        p = str(r.get("data_period") or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", p) and r.get("value") is not None:
            out.add(p)
    return out


def _first_dates():
    """每个序列的最早期次：早于它的日期不算缺口（序列建库前不可能有数据）。"""
    out = {}
    for iid in BACKFILL:
        hs = have_dates(iid)
        if hs:
            out[iid] = min(hs)
    return out


def skipped_days():
    """有合法跳过登记的 (指标, 日) → {iid: {day}}。

    2026-12-29：12-28 的四个两融指标早已在 data/skips/2026-12-28.jsonl 登记
    「源最新期 2026-12-25 < 交易日 2026-12-28（数据尚未发布）」，但 catchup 复核
    只认 history 有没有这一期 → 仍报「缺 1 天」，daily 以「补缺口 失败」exit 1。
    跳过登记就是合法理由：有登记（且指标在该 day 的文件里）就不该再计成缺口。
    """
    out = {}
    for fp in glob.glob(os.path.join(ROOT, "data", "skips", "*.jsonl")):
        day = os.path.basename(fp)[:-6]
        try:
            for line in io.open(fp, encoding="utf-8"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                iid = r.get("indicator_id")
                if iid:
                    out.setdefault(iid, set()).add(day)
        except Exception:
            continue
    return out


def gaps(ref_days, allow_lag=0):
    """每序列缺哪些参照日。allow_lag=1 表示 T+1 披露的序列允许缺最后一天。"""
    res = {}
    _sk = skipped_days()
    for iid in BACKFILL:
        hs = have_dates(iid)
        ref = ref_days[: len(ref_days) - allow_lag] if allow_lag else ref_days
        miss = [d for d in ref if d not in hs and d not in _sk.get(iid, set())]
        if miss:
            res[iid] = miss
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--sectors", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    ref = trade_days(a.days)
    if not ref:
        print("没有参照交易日")
        return 1
    # 两融类 T+1：最新一天允许缺席
    lag1 = {"MKT_MARGIN_BAL", "MKT_MARGIN_BAL_SZ", "RTL_MARGIN_INVESTORS", "MKT_MARGIN_COLLATERAL"}
    # 当天（ref[-1]）一律视为"待刷新"而不是缺口：刷新会把当天数写进 history。
    # 否则每次 daily 都会先把每个序列全量回补一遍（2026-12-04：17 分钟纯浪费）。
    _today = ref[-1]
    _first = _first_dates()
    _sk = skipped_days()
    before = {}
    for iid in BACKFILL:
        hs = have_dates(iid)
        end = -1 if iid in lag1 else -1
        r = [d for d in ref[:end] if d < _today and d >= _first.get(iid, "0000")]
        miss = [d for d in r if d not in hs and d not in _sk.get(iid, set())]
        if miss:
            before[iid] = miss

    print(f"参照交易日({len(ref)})：{ref[0]} ~ {ref[-1]}")
    _excused = [(iid, d) for iid in BACKFILL for d in ref[:-1]
                if d >= _first.get(iid, "0000") and d not in have_dates(iid)
                and d in _sk.get(iid, set())]
    if _excused:
        print(f"（已登记跳过、不计缺口：{len(_excused)} 条 —— "
              + "；".join(f"{i}@{d}" for i, d in _excused[:4]) + ("…" if len(_excused) > 4 else "") + "）")
    if not before:
        print("✓ 无缺口")
    else:
        print(f"发现缺口 {len(before)} 个序列：")
        for iid, miss in before.items():
            print(f"  {iid:<22} 缺 {len(miss)} 天：{', '.join(miss[-4:])}")
    if a.dry_run or not before:
        return 0 if not before else 1

    import history as H
    print("\n开始回补：")
    failed = {}
    for iid in before:
        fn = getattr(H, BACKFILL[iid], None)
        if fn is None:
            failed[iid] = "回补函数缺失"
            continue
        arg = ARGS.get(BACKFILL[iid])
        try:
            n = fn(arg) if arg is not None else fn()
            print(f"  ✓ {iid:<22} → 序列 {n} 期")
        except Exception as e:
            failed[iid] = f"{type(e).__name__}: {e}"
            print(f"  ✗ {iid:<22} {failed[iid][:70]}")

    if a.sectors:
        import subprocess
        print("  … 申万板块历史（--backfill --limit 200）")
        r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "sw_sectors.py"),
                            "--append"], capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=600)
        print("   ", (r.stdout or "").strip()[-60:] or r.stderr[-60:])

    # 复核
    after = {}
    for iid in BACKFILL:
        hs = have_dates(iid)
        r = [d for d in ref[:-1] if d < _today and d >= _first.get(iid, "0000")]
        miss = [d for d in r if d not in hs and d not in _sk.get(iid, set())]
        if miss:
            after[iid] = miss
    print("\n复核：")
    if not after:
        print("✓ 缺口已补齐")
        return 0
    for iid, miss in after.items():
        print(f"  ✗ {iid:<22} 仍缺 {len(miss)} 天：{', '.join(miss[-4:])}"
              + (f"（{failed.get(iid,'')}）" if iid in failed else ""))
    return 1


if __name__ == "__main__":
    sys.exit(main())
