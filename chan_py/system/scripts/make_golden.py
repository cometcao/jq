#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成当日数值金标（tests/golden/market-<as-of>.json）—— 带新鲜度闸门。

为什么需要闸门（2026-12-13 BUG-3）：
    12-11 20:06 跑了 refresh、20:10 生成金标，用的是**未定稿**的龙虎榜（-2.29）；
    21 点后数据修订为 -3.86，金标永久错位，单元测试从此天天失败。
    金标一旦写入就被当成"正确值"，所以**必须在数据定稿后**才能生成。

闸门规则：
    1. 现在必须 >= 定稿时点（默认 20:30，可用 --after HH:MM 覆盖）；
    2. 每个指标的最新 revision 时间必须 <= 现在 - 冷却期（默认 5 分钟），
       即"10 分钟内没有新修订"才算定稿；龙虎榜/ETF 这类盘后陆续齐的指标靠这条拦住；
    3. 拒绝写入时以退出码 2 结束，不覆盖已有金标。

用法：
    python -B scripts/make_golden.py                # 生成/覆盖当日金标（需满足闸门）
    python -B scripts/make_golden.py --check        # 只检查闸门是否通过
    python -B scripts/make_golden.py --force        # 跳过闸门（仅限手工确认后使用）
"""
import argparse
import datetime as dt
import glob
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

IDS = {
    "MKT_M2_YOY": "央行金融统计数据报告",
    "MKT_M1_YOY": "同上",
    "MKT_RMB_LOAN_YOY": "央行·贷款余额同比",
    "MKT_DR007": "中国货币网 DR007（B）",
    "MKT_CGB10Y": "中债官方曲线 10Y（B）",
    "MKT_MARGIN_BAL": "交易所两融汇总",
    "MKT_MARGIN_BAL_SZ": "深交所 ShowReport（B）",
    "MKT_MARGIN_COLLATERAL": "两融担保物总价值",
    "MKT_MMF_SCALE": "中基协月报（B）",
    "MKT_BREADTH": "乐咕涨跌家数",
    "MKT_TURNOVER": "沪深交易所官方",
    "SECTOR_AMT_CONC": "同花顺 Top5 板块成交占比",
    "INST_LHB_NET": "东财龙虎榜机构统计",
    "INST_INSIDER_NET": "巨潮公告条数差（30d 窗口）",
}


def _last_revision_time(iid, period):
    fp = os.path.join(ROOT, "data", "revisions", iid, f"{period}.jsonl")
    if not os.path.exists(fp):
        return None
    last = None
    for line in io.open(fp, encoding="utf-8").read().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        t = r.get("observed_at")
        if t:
            last = t
    return last


def gate(as_of, after=(20, 30), cooldown_min=5):
    """返回 (是否通过, 说明列表)。"""
    now = dt.datetime.now()
    msgs, ok = [], True
    # 定稿时点是 **as-of 那一天**的 20:30，不是"现在几点"：
    # 2026-12-29 00:49 为 12-28 出金标时曾用 now.hour<20:30 误判成"未定稿"。
    try:
        _deadline = dt.datetime.combine(dt.date.fromisoformat(str(as_of)[:10]),
                                        dt.time(after[0], after[1]))
    except Exception:
        _deadline = None
    if _deadline is not None and now < _deadline:
        ok = False
        msgs.append(f"现在 {now:%Y-%m-%d %H:%M} 早于 {as_of} 的定稿时点 {after[0]:02d}:{after[1]:02d}"
                    "（龙虎榜/大宗此时未定稿）")
    # 最近修订必须已经"静默"了 cooldown_min 分钟
    import state as S
    hot = []
    for iid in IDS:
        per = S.period(iid)
        if not per:
            continue
        t = _last_revision_time(iid, per[:10])
        if not t:
            continue
        try:
            tt = dt.datetime.fromisoformat(t)
        except Exception:
            continue
        if (now - tt).total_seconds() < cooldown_min * 60:
            hot.append(f"{iid}({t[11:19]})")
    if hot:
        ok = False
        msgs.append(f"以下指标在 {cooldown_min} 分钟内还被改写过，数据未定稿：{', '.join(hot[:6])}")
    return ok, msgs


def build(as_of):
    import state as S
    vals = {}
    for iid, d in IDS.items():
        v = S.val(iid)
        vals[iid] = {"value": (round(v, 4) if v is not None else None),
                     "period": S.period(iid), "derivation": d}
    bal = vals["MKT_MARGIN_BAL"]["value"]
    col = vals["MKT_MARGIN_COLLATERAL"]["value"]
    g = {"as_of": as_of,
         "frozen_after": dt.datetime.now().isoformat(timespec="seconds"),
         "note": "数值金标；每条含 derivation。由 scripts/make_golden.py 在定稿后生成。",
         "values": vals,
         "derived": {
             "剪刀差 M2−M1": {"op": "diff", "lhs": vals["MKT_M2_YOY"]["value"],
                          "rhs": vals["MKT_M1_YOY"]["value"],
                          "value": round(vals["MKT_M2_YOY"]["value"] - vals["MKT_M1_YOY"]["value"], 2),
                          "tol": 0.02},
             "M2−贷款同比": {"op": "diff", "lhs": vals["MKT_M2_YOY"]["value"],
                         "rhs": vals["MKT_RMB_LOAN_YOY"]["value"],
                         "value": round(vals["MKT_M2_YOY"]["value"] - vals["MKT_RMB_LOAN_YOY"]["value"], 2),
                         "tol": 0.02},
             "融资÷担保物": {"op": "ratio", "lhs": bal, "rhs": (col or 0) * 10000,
                         "value": round(bal / (col * 10000) * 100, 2) if (bal and col) else None,
                         "tol": 0.4},
         }}
    return g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--after", default="20:30")
    a = ap.parse_args()
    as_of = a.as_of or os.path.basename(sorted(glob.glob(os.path.join(ROOT, "reports", "*-market-state.md")))[-1])[:10]
    hh, mm = (int(x) for x in a.after.split(":"))
    ok, msgs = gate(as_of, after=(hh, mm))
    for m in msgs:
        print(("✗ " if not ok else "· ") + m)
    if a.check:
        print("闸门：", "通过" if ok else "未通过")
        return 0 if ok else 2
    if not ok and not a.force:
        print("拒绝写金标（数据未定稿）；确认后可用 --force。")
        return 2
    g = build(as_of)
    fp = os.path.join(ROOT, "tests", "golden", f"market-{as_of}.json")
    json.dump(g, io.open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"金标已写入 {os.path.relpath(fp, ROOT)}（as-of {as_of}）")
    for k, v in g["values"].items():
        print(f"  {k:<24}{v['value']!s:<12}{v['period']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
