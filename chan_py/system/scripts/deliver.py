#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付稿生成器：把「总结陈词」也交给机器出，避免我每天手写、写着写着就漏。

用法：
    python scripts/deliver.py            # 打印三段式交付稿（交付通道提示 + 总结陈词）
    python scripts/deliver.py --md       # 只打印总结陈词（Markdown）
    python scripts/deliver.py --card-blocks   # 打印两张卡的外层壳与元信息（交付通道参数）

三段式（V2.160.0 起为硬规则）：
    ① 状态卡 card-market.html
    ② 事件卡 card-events.html
    ③ 总结陈词：六环一句话 / 比价 / 资金在干什么 / 事件节点 / 口径提醒

⚠️ V2.162.0 起 ①② 必须走 **render_ui 的 html 块**（沙箱 iframe），
**不是把 HTML 原文贴进正文** —— 本 GUI 的 Markdown 管道会把 HTML 转义成纯文本，
贴原文必然显示成源码（2026-12-09 两次踩）。参数由 scripts/card_blocks.py 生成。

所有数字都从已落盘的 reports/state-market.json、reports/*-market-state.md、
data/events/calendar-*.json、data/skips/<date>.jsonl 读取，不手写、不推断。
"""
import argparse
import glob
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(p, default=None):
    try:
        with io.open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def latest(pattern):
    fs = sorted(glob.glob(pattern))
    return fs[-1] if fs else None


def state_json():
    return load(os.path.join(ROOT, "reports", "state-market.json"), {}) or {}


def rows_by_ring(st):
    out = {}
    for r in (st.get("card_rows") or []):
        out.setdefault(r.get("ring"), []).append(r)
    return out


def num(v, nd=2, unit=""):
    if v is None:
        return "—"
    try:
        return f"{float(v):,.{nd}f}{unit}"
    except Exception:
        return f"{v}{unit}"


def evidence_lines(st):
    """六环证据行：优先读状态页（含边界与来源），没有就从 state json 拼。"""
    as_of = st.get("as_of") or ""
    fp = os.path.join(ROOT, "reports", f"{as_of}-market-state.md")
    if os.path.exists(fp):
        t = io.open(fp, encoding="utf-8").read()
        out = [l for l in t.splitlines() if re.match(r"^C[1-6] ", l)]
        if out:
            return out
    out = []
    for r in st.get("lines") or []:
        if isinstance(r, dict) and r.get("raw"):
            out.append(r["raw"])
    return out


def relations(st):
    out = []
    for ring, items in (st.get("relations_by_ring") or {}).items():
        for it in items or []:
            out.append((ring, it.get("value"), it.get("period"), it.get("operand_order")))
    return out


def readings(st):
    """读法：状态页里的「读法」段（资金视角），逐条摘出来。"""
    as_of = st.get("as_of") or ""
    fp = os.path.join(ROOT, "reports", f"{as_of}-market-state.md")
    if not os.path.exists(fp):
        return []
    t = io.open(fp, encoding="utf-8").read()
    m = re.search(r"\*\*读法（资金视角）\*\*\s*\n(.*?)(?:\n\s*元信息|\Z)", t, re.S)
    seg = m.group(1) if m else ""
    if not seg:
        idx = t.find("读法")
        seg = t[idx: idx + 4000] if idx >= 0 else ""
    return [l.strip() for l in seg.splitlines() if l.strip().startswith("- C")]


def next_events(n=5):
    cal = load(latest(os.path.join(ROOT, "data", "events", "calendar-*.json")), {}) or {}
    evs = [e for e in (cal.get("events") or []) if e.get("event_status") == "未来预定"]
    evs.sort(key=lambda e: (e.get("event_date") or "", e.get("event_time") or ""))
    return evs[:n], (cal.get("as_of") or "")


def caveats(st):
    as_of = st.get("as_of") or ""
    out = []
    fp = os.path.join(ROOT, "data", "skips", f"{as_of}.jsonl")
    if os.path.exists(fp):
        rows = [json.loads(l) for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip()]
        names = [r.get("indicator_id") for r in rows]
        if names:
            out.append(f"今日跳过 {len(names)} 条：{'、'.join(names[:6])}"
                       + ("…" if len(names) > 6 else ""))
    # 期次落后于 as-of 的指标（* 行）
    late = []
    for r in (st.get("card_rows") or []):
        per = (r.get("period") or "")[:10]
        if per and per < as_of and r.get("indicator_id"):
            late.append(f"{r.get('label')}（{per}）")
    if late:
        out.append("数据期早于 as-of：" + "、".join(late[:6]) + ("…" if len(late) > 6 else ""))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", action="store_true")
    ap.add_argument("--card-blocks", action="store_true",
                    help="打印两张卡的 render_ui html 块参数（交付通道）")
    a = ap.parse_args()

    if a.card_blocks:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import card_blocks as _cb
        _saved = sys.argv
        sys.argv = ["card_blocks.py", "--print"]   # card_blocks 自己解析 argv
        try:
            return _cb.main()
        finally:
            sys.argv = _saved

    st = state_json()
    as_of = st.get("as_of") or "—"
    lines = evidence_lines(st)
    rel = relations(st)
    rd = readings(st)
    evs, cal_as_of = next_events()
    cav = caveats(st)
    hashes = load(os.path.join(ROOT, "reports", "card-hashes.json"), {}) or {}

    out = []
    if not a.md:
        _fr = (load(os.path.join(ROOT, "data", "card_frame.json"), {}) or {}).get("frames") or {}
        for _n, _k, _f in (("①", "market", "card-market.html"), ("②", "events", "card-events.html")):
            _sh = hashes.get(_f, {}).get("sha256", "?")
            _cfg = _fr.get(_k) or {}
            _tail = ""
            if _cfg:
                _tail = f"  height={_cfg.get('height')} zoom={_cfg.get('zoom')}"
            out.append(f"{_n} {'状态卡' if _k == 'market' else '事件卡'} → render_ui 的 html 块"
                       f"（**不要贴原文**）sha256 {_sh}{_tail}")
        out.append("   画框参数：python scripts/card_blocks.py --print")
        out.append("")
    out.append(f"## 总结陈词 · as-of {as_of}")
    out.append("")
    out.append(f"### 一、六环（{len([l for l in lines if '不可读' not in l])}/{len(lines)} 条有值）")
    out.append("")
    out.append("```")
    for l in lines:
        out.append(l[:300])
    out.append("```")
    if rel:
        out.append("")
        out.append("### 二、比价")
        out.append("")
        out.append("```")
        for ring, val, per, order in rel:
            o = re.sub(r"\bMKT_[A-Z0-9_]+", lambda m: m.group(0).replace("MKT_", ""), order or "")
            out.append(f"{o:<34} = {val:<10}（{per}）")
        out.append("```")
    if rd:
        out.append("")
        out.append("### 三、资金在干什么（读法，只用已落盘数字）")
        out.append("")
        for l in rd:
            out.append(l)
    if evs:
        out.append("")
        out.append(f"### 四、接下来的节点（as-of {cal_as_of}）")
        out.append("")
        out.append("```")
        for e in evs:
            out.append(f"{e.get('event_date')} {(e.get('event_time') or ''):<5} "
                       f"{(e.get('event_type') or ''):<4} {(e.get('scope') or '')[:40]}")
        out.append("```")
    if cav:
        out.append("")
        out.append("### 五、口径提醒")
        out.append("")
        for c in cav:
            out.append(f"- {c}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
