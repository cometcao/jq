#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""六环状态卡生成器（唯一出口，禁止手写卡片）。

规则来源：
  R1.1 五段布局  R1.3 基准小字  R1.4 不写状态词  R1.5 字号
  R1.6 顶部=链条完整性  R1.7 小图规范  R1.8 关系量并入环  R1.9 单一网格

数据来源（全部读权威文件，不重算）：
  reports/state-market.json   ← relations_by_ring / chain_coverage（七锚输出）
  data/facts/<日期>/<id>.json ← 当期值、数据期、档位
  data/history/<id>.jsonl     ← 位置条与小图（形状）
  data/thresholds.json        ← 阈值

用法：
  python scripts/card.py --layer market --out reports/card-market.html
  python scripts/card.py --layer market --stdout
"""
import io
import os
import re
import sys
import json
import glob
from event_rules import filter_events as _filter_events, rule_text as _unlock_rule, thresholds as _ev_th
import argparse
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FACTS = os.path.join(ROOT, "data", "facts")
HIST = os.path.join(ROOT, "data", "history")

# ---------------------------------------------------------------- R1.5 字号（唯一常量表）
# ---------------------------------------------------------------- 格式定稿（唯一来源：data/card_spec.json）
def _load_spec():
    try:
        with io.open(os.path.join(ROOT, "data", "card_spec.json"), encoding="utf-8-sig") as _f:
            return json.load(_f)
    except Exception:
        return {}


SPEC = _load_spec()
FS = dict(SPEC.get("font") or {"ring": 13, "value": 12.5, "name": 12.5, "delta": 12, "sub": 10.5, "cap": 9})
FS["bar_h"] = SPEC.get("bar_h", 6)
FS["line_h"] = SPEC.get("line_h", 18)
_G = SPEC.get("grid") or {}
CCOL = SPEC.get("colors") or {}
COLS = _G.get("columns", "minmax(64px,0.55fr) minmax(150px,1.7fr) minmax(78px,0.8fr) minmax(66px,0.7fr) minmax(108px,1.15fr)")
# R1.7：五列全部按比例伸缩，整行填满卡片宽度；小图容器随列宽缩放（不再定死 px）
MINI_W = "100%"   # 小图容器填满所在列（随卡片宽缩放）

# 卡内禁止出现的状态词（R1.4）——只允许出现在证据行
STATE_WORDS = ["偏松", "偏紧", "扩", "缩", "变贵", "变便宜", "加杠杆", "去杠杆",
               "结构偏活", "结构偏死", "参与度", "广度强", "广度弱", "结构聚", "结构散",
               "份额升", "份额降", "偏贵", "偏便宜", "散户增", "机构减", "机构增",
               "不可读"]

# 每个判据在卡上的一行：(环, 指标名, 指标id, 值格式, 频率标签)
ROWS = []          # 由 reports/state-market.json 的 card_rows 提供（不再硬编码）
GROUP_NAME = {"C1": "基准利率", "C2": "货币与信贷", "C3": "资金价格",
              "C4": "杠杆与抵押", "C5": "市场参与者", "C6": "成交与结构"}
# 卡上要出现的"阈值类/区间类"判据（无序列，直接写比较式或区间）
EXTRA = []         # 同上：阈值/区间类也由 card_rows 提供
# 关系量的 id 组合 → 卡上名称与小数字（值取 relations_by_ring）
REL_META = {
    ("MKT_M2_YOY", "MKT_M1_YOY"): ("▪ 剪刀差 M2−M1", "pp"),
    ("MKT_M2_YOY", "MKT_RMB_LOAN_YOY"): ("▪ M2−贷款同比", "pp"),
    ("MKT_MARGIN_BAL", "MKT_MARGIN_COLLATERAL"): ("▪ 融资÷担保物", "%"),
    ("MKT_DR007", "MKT_CGB10Y"): ("▪ 期限差 DR007−10Y", "pp"),
}
ID_NAME = {"MKT_M2_YOY": "M2 同比", "MKT_M1_YOY": "M1 同比", "MKT_RMB_LOAN_YOY": "人民币贷款余额同比",
           "MKT_MARGIN_BAL": "融资余额", "MKT_MARGIN_COLLATERAL": "两融担保物", "MKT_DR007": "DR007",
           "MKT_CGB10Y": "中国 10Y"}


_SHAPES = {}


def shape_of(iid):
    global _SHAPES
    if not _SHAPES:
        try:
            with io.open(os.path.join(ROOT, "data", "series_shape.json"), encoding="utf-8") as f:
                _SHAPES = (json.load(f) or {}).get("shapes") or {}
        except Exception:
            _SHAPES = {}
    return (_SHAPES.get(iid) or {}).get("visual") or "位置条"


def _unused_shape_of(iid):
    """R9/ADR-041：波形决定画什么图。未登记默认按波动（最保守）。"""
    return (SHAPES.get(iid) or {}).get("visual") or "位置条"


def load(fp, default=None):
    try:
        with io.open(fp, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def fact(iid):
    fs = sorted(glob.glob(os.path.join(FACTS, "*", f"{iid}.json")))
    return load(fs[-1]) if fs else None


def num(t):
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(t or ""))
    return float(m.group(0).replace(",", "")) if m else None


def series(iid, n=60):
    fp = os.path.join(HIST, f"{iid}.jsonl")
    rows = []
    if os.path.exists(fp):
        rows = [json.loads(x) for x in io.open(fp, encoding="utf-8").read().splitlines() if x.strip()]
        rows = [r for r in rows if r.get("value") is not None]
        # 统一到基础单位：history 行有 base_value 就用它（否则同一序列会出现 15.19 与 158200 混排）
        for r in rows:
            if r.get("base_value") is not None:
                r["value"] = r["base_value"]
        rows.sort(key=lambda r: r["data_period"])
    f = fact(iid)
    if f:
        dp = f.get("data_period")
        # 优先用 facts 里已归一的基础值（units.py 写入）；老记录才退回量级启发式
        v = f.get("base_value")
        if v is None:
            v = num((f.get("current_state") or {}).get("数值"))
            if v is not None and rows:
                _ref = abs(rows[-1]["value"]) or 1e-9
                _r = v / _ref if _ref else 1
                if _r < 0.01:
                    v = v * 1e4
                elif _r > 100:
                    v = v / 1e4
        if v is not None and dp:
            if not rows or rows[-1]["data_period"] < dp:
                rows.append({"data_period": dp, "value": v})
            elif rows[-1]["data_period"] == dp:
                rows[-1]["value"] = v
    return rows[-n:]


def fmt(v, kind, iid=None):
    if v is None:
        return "—"
    if iid == "INST_INSIDER_NET" and kind == "cnt":
        # 值 = 减持公告 − 增持公告；负=增持公告更多。直接写清方向，避免把符号读成净卖出
        return f"增持多 {abs(v):.0f} 条" if v < 0 else (f"减持多 {v:.0f} 条" if v > 0 else "持平")
    if kind == "pct1":
        return f"{v:.2f}%"
    if kind == "pct4":
        return f"{v:.4f}%"
    if kind == "yi":
        return f"{v:,.0f} 亿" if abs(v) >= 1000 else f"{v:,.2f} 亿"
    if kind == "yi2":
        return f"{v:,.2f} 亿"
    if kind == "wan":
        return f"{v:,.2f} 万户"
    if kind == "trillion":
        return f"{v:.2f} 万亿"
    if kind == "usd":
        return f"{v:.2f} 十亿美元"
    if kind == "cnt":
        return f"{v:+.0f} 条"
    if kind == "pp":
        return f"{v:+.2f}pp"
    return f"{v}"


def delta(cur, prev, kind):
    if prev is None:
        return "—", "grey", "无上期"
    d = cur - prev
    if abs(d) < 1e-12:
        return "0", "fl", ""
    arrow = "▲" if d > 0 else "▼"
    if kind == "yi":
        mag = f"{abs(d):,.0f} 亿" if abs(d) >= 1000 else f"{abs(d):,.2f} 亿"
    elif kind in ("yi2", "wan"):
        mag = f"{abs(d):,.2f} " + ("亿" if kind == "yi2" else "万户")
    elif kind == "trillion":
        mag = f"{abs(d):.2f} 万亿"
    elif kind == "usd":
        mag = f"{abs(d):.2f} 十亿美元"
    elif kind == "cnt":
        mag = f"{abs(d):.0f} 条"
    elif kind == "pct4":
        mag = f"{abs(d)*100:.1f}bp"
    else:
        mag = f"{abs(d):.2f}pp"
    return f"{arrow}{mag}", ("up" if d > 0 else "dn"), ""


def pos_pct(vals):
    if len(vals) < 2:
        return None
    v = vals[-1]
    return sum(1 for x in vals[:-1] if x < v) / (len(vals) - 1) * 100


def _thin(vals, n):
    """等距抽稀到 ≤n 个点（必保首尾）。

    卡片体积大头是 SVG 路径坐标：60 点 × 15 行 ≈ 1.3 万字符，而人眼对
    24 点与 60 点的走势形状几乎无差（2026-12-03 实测：18.7k → 约 8k）。
    """
    if n <= 2 or len(vals) <= n:
        return vals
    step = (len(vals) - 1) / (n - 1)
    idx = sorted({int(round(i * step)) for i in range(n)} | {0, len(vals) - 1})
    return [vals[i] for i in idx]


def spark_svg(vals):
    if len(vals) < 2:
        return None
    vals = _thin(vals, int(SPEC.get("spark_points") or 24))
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    W, H = 100, FS["line_h"]
    # 坐标取整：viewBox 是 100×18，保留 1 位小数没有视觉收益，占体积 ~40%
    pts = [(round(i / (len(vals) - 1) * W), round(2 + (1 - (v - lo) / rng) * (H - 4)))
           for i, v in enumerate(vals)]
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    return d, pts[-1], lo, hi


def _rev_suffix(iid, period):
    """本期值发生过修订时给一个小标记（只标变化次数，不改任何数值）。"""
    if not iid:
        return ""
    d = os.path.join(ROOT, "data", "revisions", iid)
    if not os.path.isdir(d):
        return ""
    fp = os.path.join(d, f"{(period or '')[:10]}.jsonl")
    if not os.path.exists(fp):
        return ""
    vals = []
    for line in io.open(fp, encoding="utf-8").read().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        m = re.search(r"[-+]?\d+(?:\.\d+)?", str(r.get("value")).replace(",", ""))
        if m:
            vals.append(float(m.group(0)))
    if len(vals) < 2:
        return ""
    n = sum(1 for a, b in zip(vals, vals[1:]) if abs(a - b) > max(abs(a) * 1e-9, 1e-9))
    return f" ·修订{n}" if n else ""


def basis_of(iid, period):
    """R1.3：基准 = 该指标自己的上期（MM-DD），并写明"上期的口径"。

    日频 → 前一交易日；月频 → 前一月；季频 → 前一季。
    只写 MM-DD 会让人误以为"应该和昨天比"，所以频率必须显式（V2.146.0）。
    """
    s = series(iid, 60)
    if len(s) < 2:
        return "无上期"
    prev = s[-2]["data_period"][5:10]
    cur = s[-1]["data_period"][:10]
    gap = ""
    try:
        import datetime as _dt
        d1 = _dt.date.fromisoformat(prev if len(prev) == 10 else f"{cur[:4]}-{prev}")
        d0 = _dt.date.fromisoformat(cur)
        m = (d0.year - d1.year) * 12 + (d0.month - d1.month)
        if m == 1:
            gap = "前一月"
        elif m in (3, 4):
            gap = "前一季"
        elif 0 < m <= 0:
            gap = ""
        elif m > 12:
            gap = f"前 {m} 个月"
    except Exception:
        gap = ""
    if not gap:
        # 日频：相邻两期相隔 1–4 天（含周末）
        try:
            import datetime as _dt
            a = _dt.date.fromisoformat(s[-2]["data_period"][:10]); b = _dt.date.fromisoformat(cur)
            gap = "前一交易日" if 0 < (b - a).days <= 4 else ""
        except Exception:
            gap = ""
    return f"vs {gap + ' ' if gap else ''}{prev}"


def cell_pos(pos, n):
    if pos is None:
        return '<div class="none">无序列</div>'
    lbl = "最低" if pos <= 2 else ("最高" if pos >= 98 else f"{pos:.0f}%")
    return (f'<div class="pbar"><span class="pf" style="left:{max(0,min(100,pos)):.0f}%"></span></div>'
            f'<div class="plbl">{n} 期 {lbl}</div>')


def cell_visual(vals, iid):
    """R9：累积→增速条；阶梯→档位；季节→较均值；区间汇总→不画；波动→位置条。

    未登记时按 detect_visual 自动判断（与右侧小图同口径）。
    """
    vis = detect_visual(iid, vals)[0] if iid else "位置条"
    if vis == "不画":
        return '<div class="none">区间汇总</div>'
    if len(vals) < 2:
        return '<div class="none">无序列</div>'
    cur = vals[-1]
    if vis == "增速":
        # 近 20 期增幅，并给出该增幅在历史上的分位（R9：累积型用增速，位置恒 100% 无信息）
        win = 20
        if len(vals) <= win:
            win = max(1, len(vals) - 1)
        gs = [(vals[i] - vals[i - win]) / vals[i - win] * 100 for i in range(win, len(vals)) if vals[i - win]]
        if not gs:
            return '<div class="none">无序列</div>'
        g = gs[-1]
        pct = sum(1 for x in gs[:-1] if x < g) / max(len(gs) - 1, 1) * 100
        cls = "up" if g > 0 else ("dn" if g < 0 else "fl")
        return (f'<div class="pbar"><span class="pf" style="left:{pct:.0f}%"></span></div>'
                f'<div class="plbl"><span class="{cls}">{g:+.2f}%</span>（{win} 期 · {pct:.0f}% 位）</div>')
    if vis == "档位":
        uniq = sorted(set(vals))
        rank = uniq.index(cur) + 1
        lbl = "最低档" if rank == 1 else ("最高档" if rank == len(uniq) else f"第 {rank}/{len(uniq)} 档")
        return f'<div class="plbl">{lbl}</div>'
    if vis == "较均值":
        n = min(20, len(vals))
        ma = sum(vals[-n:]) / n
        d = (cur - ma) / ma * 100 if ma else None
        if d is None:
            return '<div class="none">无序列</div>'
        cls = "up" if d > 0 else ("dn" if d < 0 else "fl")
        return (f'<div class="pbar"><span class="pf" style="left:{min(abs(d)/60*100,100):.0f}%"></span></div>'
                f'<div class="plbl"><span class="{cls}">{d:+.1f}%</span> 较 {n} 日均值</div>')
    # 波动 → 位置条
    return cell_pos(pos_pct(vals), len(vals))


def _registered(iid):
    global _SHAPES
    shape_of(iid)          # 触发加载
    return _SHAPES.get(iid)


def detect_visual(iid, vals):
    """小图口径：先看登记，登记缺失时按序列自身特征判断（V2.144.0）。

    自动判「累积」的三条同时成立：
      ① 非降比例 ≥ 0.9（只增不减）
      ② 区间振幅 > 3%（不是近似恒定）
      ③ 不同取值 > 8 个（排除 LPR 这类离散档位）
    登记优先：已登记为「档位/较均值/增速」的一律按登记，不被自动判断覆盖。
    """
    reg = _registered(iid)
    if reg and (reg.get("visual") or ""):
        return reg["visual"], True
    vs = [v for v in vals if v is not None]
    if len(vs) < 6:
        return "位置条", False
    d = [vs[i + 1] - vs[i] for i in range(len(vs) - 1)]
    mono = sum(1 for x in d if x >= 0) / len(d) if d else 0
    lo, hi = min(vs), max(vs)
    amp = ((hi - lo) / abs(lo) * 100) if lo else 0
    uniq = len(set(round(v, 6) for v in vs))
    if mono >= 0.9 and amp > 3 and uniq > 8:
        return "增速", False
    return "位置条", False


def _growth_series(vals, win=None):
    """累积型序列 → 增速序列（相对 win 期前的变化%）。只增不减的水位曲线没有信息。"""
    n = len(vals)
    if n < 4:
        return []
    w = win or min(20, max(1, n // 2))
    if w < 1:
        return []
    out = []
    for i in range(w, n):
        base = vals[i - w]
        out.append(((vals[i] - base) / abs(base) * 100) if base else 0.0)
    return out


def _freq_label(dates):
    """按 data_period 的实际间隔判定频次（不靠序列长度猜）。

    2026-12-14：比价行原本用 `len(vals) <= 24` 判"月频"，M2/M1 从 24 期变 25 期后
    月频的剪刀差、M2−贷款两行角标被错标成「日频 25期」。
    """
    ds = sorted({str(d)[:10] for d in (dates or []) if d and len(str(d)) >= 10})
    if len(ds) < 2:
        return "日频"
    import datetime as _dt
    try:
        days = [(_dt.date.fromisoformat(ds[i + 1]) - _dt.date.fromisoformat(ds[i])).days
                for i in range(len(ds) - 1)]
    except Exception:
        return "日频"
    days = sorted(d for d in days if d > 0)
    if not days:
        return "日频"
    med = days[len(days) // 2]
    if med <= 2:
        return "日频"
    if med <= 10:
        return "周频"
    if med <= 45:
        return "月频"
    if med <= 130:
        return "季频"
    return "年频"


def cell_spark(vals, freq, iid=None):
    """小图：默认画水位；累积型改画增速，季节型改画"较均值偏离"。"""
    vis = detect_visual(iid, vals)[0] if iid else ""
    label = ""
    if vis == "增速":
        w = min(20, max(1, len(vals) // 2))
        g = _growth_series(vals, w)
        if len(g) < 2:
            return '<div class="mini none">无序列</div>'
        vals = g
        label = f"增速({w}期)"
    elif vis == "较均值":
        n = min(20, len(vals))
        if n < 2:
            return '<div class="mini none">无序列</div>'
        ma = sum(vals[-n:]) / n
        vals = [((v - ma) / ma * 100) if ma else 0.0 for v in vals[-n:]]
        label = "较均值"
    sp = spark_svg(vals)
    if not sp:
        return '<div class="mini none">无序列</div>'
    d, (lx, ly), lo, hi = sp
    H = FS["line_h"]
    bs = CCOL.get("baseline_stroke", "#d5dae1")
    bd = CCOL.get("baseline_dash", "2,3")
    ss = CCOL.get("spark_stroke", "#8497ab")
    sw = CCOL.get("spark_width", 1.1)
    dr = CCOL.get("spark_dot_r", 1.4)
    return (f'<div class="mini"><svg viewBox="0 0 100 {H}" preserveAspectRatio="none" width="100%" height="{H}">'
            f'<line x1="0" y1="{H/2}" x2="100" y2="{H/2}" stroke="{bs}" stroke-width="0.7" stroke-dasharray="{bd}"/>'
            f'<path d="{d}" fill="none" stroke="{ss}" stroke-width="{sw}" vector-effect="non-scaling-stroke"/>'
            f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="{dr}" fill="#1f2328"/></svg>'
            f'<div class="mcap"><span>{label + " " if label else ""}{lo:.2f}–{hi:.2f}</span><span>{freq} {len(vals)}期</span></div></div>')


def build_market():
    st = load(os.path.join(ROOT, "reports", "state-market.json")) or {}
    rel_by_ring = st.get("relations_by_ring") or {}
    cov = st.get("chain_coverage") or {}

    # ---- 顶部条（R1.6）：按**证据行**统计每环 有值/总数（与 R1.6 示例口径一致）
    per_ring = {}
    for rec in (st.get("lines") or []):
        ring = rec.get("ring")
        if ring not in GROUP_NAME:
            continue
        per_ring.setdefault(ring, [0, 0])
        per_ring[ring][1] += 1
        if "不可读" not in (rec.get("raw") or rec.get("state") or ""):
            per_ring[ring][0] += 1
    for ring in GROUP_NAME:
        per_ring.setdefault(ring, [0, 0])

    html = [css(), '<div class="mk"><div class="top">']
    total_ok = total_n = 0
    broken = []
    for ring in ("C1", "C2", "C3", "C4", "C5", "C6"):
        ok, n = per_ring.get(ring, [0, 0])
        total_ok += ok
        total_n += n
        if ok < n:
            broken.append(ring)
        lite = " lite" if ok < n else ""
        html.append(f'<div><div class="cv"><b>{ring}</b> {ok}/{n}</div>'
                    f'<div class="tbar"><div class="tfill{lite}" style="width:{(ok/n*100 if n else 0):.0f}%"></div></div></div>')
    html.append("</div>")
    btxt = "、".join(broken) if broken else "无"
    html.append(f'<div class="sum">共 <b>{total_ok}/{total_n}</b> 条有值 · 断点：{btxt}'
                f' · 断点处不可跨环推断</div><div class="g">')

    def gh(ring):
        ok, n = per_ring.get(ring, [0, 0])
        html.append(f'<div class="gh"><b>{ring}</b>{GROUP_NAME[ring]}'
                    f'<span style="float:right">{ok}/{n}</span></div>')

    def metric_row(ring, label, iid, kind, freq):
        s = series(iid, 60)
        if not s:
            html.append(f'<div class="rn">{ring}</div><div class="nm">{label}</div>'
                        '<div class="dcol grey">—<div class="bs">无上期</div></div>'
                        '<div class="none">无序列</div><div class="mini none">无序列</div>')
            return
        vals = [x["value"] for x in s]
        cur, prev = vals[-1], (vals[-2] if len(vals) > 1 else None)
        dtxt, dcls, _ = delta(cur, prev, kind)
        html.append(
            f'<div class="rn">{ring}</div><div class="nm">{label} <b>{fmt(cur, kind, iid)}</b></div>'
            f'<div class="dcol"><span class="{dcls}">{dtxt}</span><div class="bs">{basis_of(iid, s[-1]["data_period"])}{_rev_suffix(iid, s[-1]["data_period"])}</div></div>'
            f'<div class="pos">{cell_visual(vals, iid)}</div>{cell_spark(vals, freq, iid)}')

    def rel_rows(ring):
        for r in rel_by_ring.get(ring, []):
            order = r.get("operand_order") or ""
            parts = re.split(r"[÷−]", order)
            key = (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else None
            if key and key in REL_META:
                name, unit = REL_META[key]
            elif key:
                name = "▪ " + " ÷ ".join(ID_NAME.get(x, x) for x in key)
                unit = "%" if "÷" in order else "pp"
            else:
                name, unit = "▪ 关系量", "pp"
            periods = [x["data_period"] for x in series(parts[0].strip(), 60)] if key else []
            if key and unit == "pp":
                A = dict((x["data_period"], x["value"]) for x in series(parts[0].strip(), 60))
                B = dict((x["data_period"], x["value"]) for x in series(parts[1].strip(), 60))
                s = [(d, A[d] - B[d]) for d in sorted(set(A) & set(B))]
            elif key:
                A = dict((x["data_period"], x["value"]) for x in series(parts[0].strip(), 60))
                B = dict((x["data_period"], x["value"]) for x in series(parts[1].strip(), 60))
                s = [(d, A[d] / B[d] * 100) for d in sorted(set(A) & set(B))]
            else:
                s = []
            vals = [v for _, v in s]
            auth = r.get("value") or "—"
            if len(vals) >= 2:
                d = vals[-1] - vals[-2]
                arrow = "▲" if d > 0 else ("▼" if d < 0 else "—")
                dcls = "up" if d > 0 else ("dn" if d < 0 else "fl")
                dtxt = f'{arrow}{abs(d):.2f}{unit}'
                basis = basis_of(parts[0].strip() if key else "", None)
                posc = cell_pos(pos_pct(vals), len(vals))
                # 频次必须按**日期间隔**判定：此前用 `len(vals) <= 24` 猜，M2/M1 序列从 24 期
                # 变 25 期后，月频的剪刀差/M2−贷款两行角标被错标成「日频 25期」（2026-12-14）。
                spk = cell_spark(vals, _freq_label([d_ for d_, _ in s]))
            else:
                dtxt, dcls, basis, posc, spk = "—", "grey", "无序列", '<div class="none">无序列</div>', '<div class="mini none">无序列</div>'
            html.append(f'<div class="rn"></div><div class="nm rel">{name} <b>{auth}</b></div>'
                        f'<div class="dcol"><span class="{dcls}">{dtxt}</span><div class="bs">{basis}</div></div>'
                        f'<div class="pos">{posc}</div>{spk}')

    # 逐环输出：完全由 state 的 card_rows 驱动（不再硬编码任何数值/名称）
    rows = st.get("card_rows") or []
    by_ring = {}
    for r in rows:
        by_ring.setdefault(r["ring"], []).append(r)

    def render_metric(ring, r):
        iid, kind, freq = r.get("indicator_id"), r.get("value_kind"), r.get("freq", "日频")
        label = r["label"]
        if not r.get("has_series"):
            # 无序列（区间汇总/阈值类）：只给现值与基准，不画位置条
            _b = ("阈值 50%" if ("占比" in label) else (r.get("freq") or "无上期"))
            html.append(f'<div class="rn">{ring}</div><div class="nm">{label} <b>{fmt(r["value"], kind, iid)}</b></div>'
                        f'<div class="dcol grey">—<div class="bs">{_b}</div></div>'
                        '<div class="none">无序列</div><div class="mini none">区间/阈值</div>')
            return
        ser = [x["value"] for x in series(iid, 60)]
        cur = r["value"]
        prev = r.get("prev")
        dtxt, dcls, _ = delta(cur, prev, kind)
        basis = (basis_of(iid, None) if r.get("prev_period") else "无上期") + _rev_suffix(iid, r.get("period"))
        html.append(
            f'<div class="rn">{ring}</div><div class="nm">{label} <b>{fmt(cur, kind, iid)}</b></div>'
            f'<div class="dcol"><span class="{dcls}">{dtxt}</span><div class="bs">{basis}</div></div>'
            f'<div class="pos">{cell_visual(ser, iid)}</div>{cell_spark(ser, freq, iid)}')

    for ring in ("C1", "C2", "C3", "C4", "C5", "C6"):
        gh(ring)
        for r in by_ring.get(ring, []):
            if r.get("kind") == "unreadable":
                html.append(f'<div class="rn">{ring}</div><div class="nm grey">{r["label"]}</div>'
                            '<div class="dcol grey">—<div class="bs">无上期</div></div>'
                            '<div class="none">不可读</div><div class="mini none">无源/无前值</div>')
            else:
                render_metric(ring if r is by_ring[ring][0] else "", r)
        if ring in ("C2", "C3", "C4"):
            rel_rows(ring)

    html.append("</div>")
    html.append('<div class="ft">关系量取七锚输出（reports/state-market.json · relations_by_ring）：现值按七锚口径；'
                '位置条与小图取精确序列 · 各指标上期日期不同，<b>不可横向比较新旧</b> · 灰底块 = 关系量，不计入覆盖率分母</div></div>')
    return "".join(html)


def css():
    return f"""<style>
.mk{{font:{FS['name']}px/1.4 system-ui,-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;color:var(--dsw-alias-label-primary)}}
.top{{display:grid;grid-template-columns:repeat(6,1fr);gap:8px;margin:0 0 4px}}
.cv{{font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary)}}.cv b{{color:var(--dsw-alias-label-primary);font-size:11px}}
.tbar{{height:{FS['bar_h']}px;border-radius:3px;background:var(--dsw-alias-border-l2);overflow:hidden;margin-top:2px}}
.tfill{{height:{FS['bar_h']}px;background:#5b6672;border-radius:3px}}.tfill.lite{{background:#aab3bd}}
.sum{{font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary);margin-bottom:6px}}
.g{{display:grid;grid-template-columns:{COLS};column-gap:{_G.get("column_gap_px",12)}px;row-gap:{_G.get("row_gap_px",4)}px;align-items:start}}
.gh{{grid-column:1/-1;font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary);border-bottom:1px solid var(--dsw-alias-border-l2);padding:7px 0 2px;margin-top:4px}}
.gh b{{font-size:{FS['ring']}px;color:var(--dsw-alias-label-primary);font-weight:600;margin-right:5px}}
.rn{{font-size:{FS['ring']}px;font-weight:600}}.nm{{font-size:{FS['name']}px}}.nm b{{font-family:ui-monospace,Consolas,monospace}}
.nm.rel{{color:#5b6672}}.nm.rel b{{color:#3d4550}}
.dcol{{font-size:{FS['delta']}px;font-family:ui-monospace,Consolas,monospace}}
.bs{{font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary);font-family:system-ui,sans-serif}}
.up{{color:#d03050}}.dn{{color:#2477b3}}.fl{{color:var(--dsw-alias-label-secondary)}}.grey{{color:#a8aeb6}}
.pos{{font-size:{FS['sub']}px}}
.pbar{{position:relative;height:{FS['bar_h']}px;border-radius:3px;background:linear-gradient(90deg,#e8ecf1,#d5dce4)}}
.pf{{position:absolute;top:-2px;width:2.5px;height:{FS['bar_h']+4}px;border-radius:1.2px;background:#2477b3;transform:translateX(-1.2px)}}
.plbl{{font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary);margin-top:1px;white-space:nowrap}}
.none{{font-size:{FS['sub']}px;color:#b6bcc5}}
.mini{{border:{_G.get('mini_border','1px solid rgba(31,35,40,.07)')};border-radius:{_G.get('mini_radius_px',3)}px;background:transparent;padding:1px 3px;width:{MINI_W};box-sizing:border-box}}
.mini.none{{border-color:rgba(31,35,40,.05);color:#b6bcc5;text-align:center}}
.mcap{{display:flex;justify-content:space-between;font-size:{FS['cap']}px;color:#8a8f99;margin-top:-2px}}
.ft{{margin-top:9px;font-size:{FS['sub']}px;color:var(--dsw-alias-label-secondary);border-top:1px solid var(--dsw-alias-border-l2);padding-top:6px;line-height:1.7}}
</style>"""


# ---------------------------------------------------------------- 事件日历卡（脚本生成，禁止手写）
def _short_label(e):
    """格子里的短标签（按事件类型）。"""
    t = e.get("scope") or ""
    cat = e.get("category") or ""
    ev = e.get("event_type") or ""
    if "限售解禁" in t:
        m = re.search(r"限售解禁：([\d]+) 家(?:，解禁市值 ([\d.]+) 亿)?", t)
        if m:
            return f"解禁 {m.group(1)} 家" + (f" {float(m.group(2)):.0f}亿" if m.group(2) else "")
    if "逆回购到期" in t:
        m = re.search(r"([\d,]+) 亿元", t)
        return (f"到期 {m.group(1)} 亿" if m else "逆回购到期")[:16]
    if "新股申购" in t:
        m = re.search(r"新股申购：([^（(]+)", t)
        return ("新股 " + (m.group(1).strip() if m else ""))[:14]
    if ev == "数据发布":
        tm = e.get("event_time") or ""
        nm = re.sub(r"月度报告|报告$", "", t)[:8]
        return (f"{tm[:5]} {nm}").strip()
    return t[:12]


# ---------------------------------------------------------------- R8 事件影响环条（分支 × 环）
RINGS = [("C1", "政策设定"), ("C2", "资金供给"), ("C3", "资金价格"),
         ("C4", "杠杆抵押"), ("C5", "主体行为"), ("C6", "市场结果"), ("BG", "背景")]
EVENT_RINGS = load(os.path.join(ROOT, "data", "event_rings.json")) or {}


def rings_of_event(e, scen):
    """该事件触及哪些环（R8）。返回 (命中的环 id 集合, 规则说明)。

    - 数据发布：由分支 affected_indicators 的 channel 决定（背景类 → BG）
    - 其他：按 data/event_rings.json 登记；未登记 = 不映射（显式标注，不许静默消失）
    """
    reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json")) or {}
    hit, rule = set(), ""
    if scen:
        for o in (scen.get("possible_outcomes") or []):
            for i in (o.get("affected_indicators") or []):
                ch = (reg.get(i) or {}).get("channel") or ""
                if ch in ("C1", "C2", "C3", "C4", "C5", "C6"):
                    hit.add(ch)
                elif ch == "背景":
                    hit.add("BG")
        rule = "由分支受影响指标的通道决定"
        return hit, rule
    # 1) 关键词层（先看事件标题，解决"逆回购到期"被记为政策会议的问题）
    sc = e.get("scope") or ""
    for kw, r in (EVENT_RINGS.get("_keyword") or {}).items():
        if kw and kw in sc:
            _rr = r.get("rings")
            return (set(_rr) if isinstance(_rr, list) else set()), (r.get("rule") or "")
    # 2) 事件类型层
    for key in (e.get("category") or "", e.get("event_type") or ""):
        if not key:
            continue
        r = EVENT_RINGS.get(key)
        if r:
            _rr = r.get("rings")
            # "dynamic" 表示"由分支决定"：无分支记录时不能把字符串当集合拆成字母（2026-12-03 事故）
            if not isinstance(_rr, list):
                return set(), ("该事件当前无分支记录" if _rr == "dynamic" else (r.get("rule") or ""))
            return set(_rr), (r.get("rule") or "")
    return set(), "未登记归属（按不映射处理）"


def _affect_text(e, scen):
    """R8 文字模式（V2.140.0 定稿）：用一句中文写清楚"这个事件影响哪一环"。

    不画圆点、不用符号：读者不需要记图例。格式固定为
        受影响环节：C3 资金价格；背景
    或
        受影响环节：不映射六环（日历事件）
    """
    hit, rule = rings_of_event(e, scen)
    if not hit:
        note = rule if rule and "未登记" not in rule else ""
        return f'<div class="rt">受影响环节：不映射六环（日历事件）{("；" + note) if note else ""}</div>'
    names = []
    for rid, rname in RINGS:
        if rid in hit:
            names.append("背景" if rid == "BG" else f"{rid} {rname}")
    return f'<div class="rt">受影响环节：{"；".join(names)}</div>'


def _ring_tag(e, scen):
    """格子短标签后的环归属（一眼可见，不用悬停）。"""
    hit, _ = rings_of_event(e, scen)
    order = [r for r, _n in RINGS if r in hit]
    if not order:
        return ""
    return " · " + "/".join(order)



def _tip_html(e, scen):
    """悬停窗：标题 + 发行人 + 状态 + （数据发布）受影响指标与分支。"""
    _scope = e.get("scope", "") or ""
    _scope = (_scope[:40] + "…") if len(_scope) > 40 else _scope
    out = [f'<div class="tip"><b>{e.get("event_date")} {e.get("event_time") or ""} {_scope}</b>',
           f'<span class="u">{e.get("issuer","")} · {e.get("event_status","")}</span>']
    out.append(_affect_text(e, scen))
    if scen:
        reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json")) or {}
        ids_list = []
        for o in (scen.get("possible_outcomes") or []):
            for i in (o.get("affected_indicators") or []):
                nm = (reg.get(i) or {}).get("name") or i
                ch = {"C1": "C1", "C2": "C2", "C3": "C3", "C4": "C4", "C5": "C5", "C6": "C6"}.get((reg.get(i) or {}).get("channel"), "")
                lab = f"{nm}（{ch}）" if ch else nm
                if lab not in ids_list:
                    ids_list.append(lab)
        # 受影响指标已由 R8 环条表达，这里不再重复（省体积、避免两处口径）
        # 分支文字：读数变化 + 对六环的影响（不许把环影响截掉）
        _hit2, _ = rings_of_event(e, scen)
        _rings_txt = "、".join(("背景" if r == "BG" else r) for r, _n in RINGS if r in _hit2) or "—"
        _dir_word = {"up": "同向上移", "down": "同向下移", "eq": "不变"}
        for o in scen.get("possible_outcomes") or []:
            _flag = (o.get("observable_flag") or o.get("outcome_label") or "")
            if "=" in _flag:      # 等于前值：数据保留，卡上不列（无新信息）
                continue
            note = o.get("impact_note") or ""
            # 取"读数怎么变"那一段（第一个 '；' 之前），去掉"高于前值 → "前缀
            _read = note.split("；")[0]
            _read = re.sub(r"^(高于前值|低于前值|等于前值)\s*→\s*", "", _read).strip()
            _read = _read.replace("<", "&lt;").replace(">", "&gt;")
            if len(_read) > 34:
                _read = _read[:34] + "…"
            _d = "up" if (">" in _flag or "高于" in _flag) else ("down" if ("<" in _flag or "低于" in _flag) else "eq")
            _ring_effect = f"对 {_rings_txt}：{_dir_word[_d]}"
            lab = _flag or (o.get("outcome_label") or "")
            out.append(f'<div class="o"><em>{lab}</em>{_read}；{_ring_effect}</div>')
        out.append('<div class="rn2">等于前值未列（数据保留三分支）</div>')
    out.append("</div>")
    return "".join(out)


def build_events():
    """事件日历卡：未来窗口按月网格；**每一个** event chip 都带悬停窗（不留裸 chip）。"""
    import calendar as _cal
    cals = sorted(glob.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    cal = load(cals[-1]) if cals else {}
    evs = cal.get("events") or []
    if not evs:
        return '<div class="mk">无事件数据</div>'
    as_of = cal.get("as_of") or ""
    # 分支模板（按日期 + 标题前 8 字匹配）
    # 分支模板按**事件日期**索引（event_summary 前 10 位是 YYYY-MM-DD），
    # 不能用 observation_time（那是生成时间，与事件日期不同）
    scen = {}
    for fp in glob.glob(os.path.join(ROOT, "data", "events", "scenario-*.json")):
        r = load(fp) or {}
        summary = r.get("event_summary") or ""
        m = re.match(r"(\d{4}-\d{2}-\d{2})", summary)
        if m:
            scen.setdefault(m.group(1), []).append(r)
    rows = [e for e in evs if e.get("event_status") == "未来预定"]
    rows.sort(key=lambda e: (e.get("event_date"), e.get("event_time") or ""))
    # 解禁显示阈值（V2.137.0）：低于阈值折叠，但写出折叠条数，不静默消失
    _turn = 0.0
    try:
        _st = load(os.path.join(ROOT, "reports", "state-market.json")) or {}
        for _r in (_st.get("card_rows") or []):
            if _r.get("indicator_id") == "MKT_TURNOVER" and _r.get("value"):
                _turn = float(_r["value"])
    except Exception:
        _turn = 0.0
    _all_future = len(rows)
    rows, _folded, _fold_note = _filter_events(rows, _turn)
    if not rows:
        return '<div class="mk">窗口内无未来事件</div>'
    months = sorted({e["event_date"][:7] for e in rows})
    by_day = {}
    for e in rows:
        by_day.setdefault(e["event_date"], []).append(e)
    html = [EVENT_CSS, '<div class="ec">']
    if _fold_note:
        html.append(f'<div class="en">{_fold_note}（未来共 {_all_future} 项，显示 {len(rows)} 项）</div>')
    for ym in months[:2]:
        y, m = int(ym[:4]), int(ym[5:7])
        html.append(f'<table><caption>{y} 年 {m} 月</caption>'
                    '<tr><th>一</th><th>二</th><th>三</th><th>四</th><th>五</th><th>六</th><th>日</th></tr>')
        first_wd = dt.date(y, m, 1).weekday()
        ndays = _cal.monthrange(y, m)[1]
        cells = [None] * first_wd + [dt.date(y, m, d).isoformat() for d in range(1, ndays + 1)]
        while len(cells) % 7:
            cells.append(None)
        for i in range(0, len(cells), 7):
            html.append("<tr>")
            for c in cells[i:i + 7]:
                if not c:
                    html.append("<td class='e'></td>")
                    continue
                cls = "td today" if c == as_of else "td"
                day = int(c[-2:])
                cell = [f"<td class='{cls}'><s>{day}</s>"]
                for e in by_day.get(c, []):
                    # 分支只挂给「数据发布」且标题完整命中的事件；
                    # 解禁/新股/央行操作没有三分支，硬套会张冠李戴（2026-11-24 教训）
                    sc = None
                    if e.get("event_type") == "数据发布":
                        _sc0 = (e.get("scope") or "").strip()
                        for r in scen.get(c, []):
                            if _sc0 and _sc0 in (r.get("event_summary") or ""):
                                sc = r
                                break
                    cell.append(f"<div class='ev'><span class='chip'>{_short_label(e)}{_ring_tag(e, sc)}</span>{_tip_html(e, sc)}</div>")
                cell.append("</td>")
                html.append("".join(cell))
            html.append("</tr>")
        html.append("</table>")
    _pl = _past_line(evs, as_of)
    if _pl:
        html.append(f'<div class="en" style="margin-top:6px">{_pl}</div>')
    html.append("</div>")
    return "".join(html)


def _past_line(evs, as_of, days=5, limit=3):
    """已发生回看：近 N 天市场层已发生事件，一行文字（R8 文字模式，不用符号）。

    只取市场层（个股公告 layer=个股 不进市场日历），按信息含量优先、最近的在前。
    """
    import datetime as _dt
    try:
        end = _dt.date.fromisoformat(as_of)
    except Exception:
        return ""
    start = (end - _dt.timedelta(days=days)).isoformat()
    past = [e for e in evs
            if e.get("event_status") == "已发生"
            and (e.get("layer") or "市场") == "市场"
            and start <= (e.get("event_date") or "") <= as_of]
    if not past:
        return ""
    # 按信息含量排序：数据发布/政策/公开市场操作优先，其次按日期新→旧
    _prio = {"数据发布": 3, "政策": 3, "公开市场操作": 3, "会议": 2, "解禁": 1}
    def _kw(e):
        t = (e.get("scope") or "")
        return 1 if any(k in t for k in ("逆回购", "MLF", "LPR", "降准", "利率", "统计数据", "发布")) else 0
    past.sort(key=lambda e: (_prio.get(e.get("event_type") or "", 0), _kw(e),
                             e.get("event_date") or "", e.get("event_time") or ""), reverse=True)
    parts = []
    for e in past[:limit]:
        t = (e.get("scope") or "").strip()
        parts.append(f"{(e.get('event_date') or '')[5:]} {t[:26]}")
    more = f"；另 {len(past) - limit} 条" if len(past) > limit else ""
    return (f"已发生（近 {days} 天，共 {len(past)} 条，仅市场层；个股公告另存 layer=个股）："
            + "；".join(parts) + more)


EVENT_CSS = """<style>
.ec{font:12.5px/1.4 system-ui,'Segoe UI',sans-serif;display:flex;gap:14px;color:var(--dsw-alias-label-primary);padding:10px 8px;position:relative}
.ec table{border-collapse:collapse;flex:1}
.ec caption{text-align:left;font-weight:600;font-size:13px;padding:2px 0 6px}
.ec th{font-size:10.5px;color:var(--dsw-alias-label-secondary);font-weight:400;padding:2px;text-align:center}
.ec td.td{border:1px solid var(--dsw-alias-border-l2);height:58px;width:14.2%;vertical-align:top;padding:2px 3px}
.ec td.e{border:none}
.ec td.today{outline:2px solid #d03050;outline-offset:-2px}
.ec s{font-size:10.5px;color:var(--dsw-alias-label-secondary);text-decoration:none;display:block}
.ec .ev{position:relative;margin-top:2px}
.ec .chip{display:block;font-size:9.5px;background:var(--dsw-alias-border-l2);border-radius:3px;padding:1px 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ec .ev:hover .chip{background:#d8e3ee}
.ec .tip{display:none;position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:90;width:470px;max-width:86vw;max-height:74vh;overflow:auto;background:#fff;color:#1f2328;border:1px solid #b9c0ca;border-radius:8px;padding:13px 15px;font:11.5px/1.8 system-ui,'Segoe UI',sans-serif;box-shadow:0 12px 36px rgba(0,0,0,.25);white-space:normal;text-align:left}
.ec .ev:hover .tip{display:block}
.ec .tip b{font-size:12px;display:block;margin:0 0 6px}
.ec .tip .u{color:#6b7280;display:block;margin-bottom:6px}
.ec .tip .o{margin:7px 0;padding-left:9px;border-left:3px solid #2477b3}
.ec .tip .o em{font-style:normal;font-weight:600;display:block;color:#2477b3;margin-bottom:1px}
.ec .rt{font-size:10.5px;color:#3d4550;margin:4px 0 2px;line-height:1.6}
.ec .rn2{font-size:9.5px;color:#8a8f99;margin:2px 0 4px}
.ec .en{font-size:10px;color:#8a8f99;margin:0 0 6px;flex-basis:100%}
</style>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", default="market", choices=["market", "events"])
    ap.add_argument("--out", default="")
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args()
    html = build_events() if a.layer == "events" else build_market()
    if a.out:
        os.makedirs(os.path.dirname(os.path.join(ROOT, a.out)) or ROOT, exist_ok=True)
        with io.open(os.path.join(ROOT, a.out), "w", encoding="utf-8") as f:
            f.write(html)
        print(f"{'事件卡' if a.layer == 'events' else '状态卡'}已生成：{a.out}（{len(html)} 字符）")
    if a.stdout or not a.out:
        print(html)
    return 0


if __name__ == "__main__":
    sys.exit(main())
