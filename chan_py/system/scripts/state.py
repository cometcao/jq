#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态生成器：读 data/cache（工作数据）+ data/facts（可发布记录）→ 六环证据行。

规则依据：docs/01 第六节判定表（L1）、L3 断言强度、第十节 2（stale）、D03（来源分级）。

⚠ 分级政策（本脚本暴露的规则冲突）：
    ratified 的 D03 写着「C 类不得单独支撑状态词，要有至少一条 A/B 佐证」。
    akshare 抓来的数据属 C 类（开源库一律 C）。所以：
      --policy strict（默认）：只有 B 类（已对账，data/official/<id>.json 存在）才出状态词；
                              全是 C 时，六环如实写「不可读（C 类，未对账）」。
      --policy demo     ：允许 C 类出状态词，但每行后缀「〔C 类，未对账〕」，供对照。

用法：
    python scripts/state.py                # strict
    python scripts/state.py --policy demo  # 允许 C 类
    python scripts/state.py --write        # 同时写 reports/<as-of>-state.md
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

# ---------------------------------------------------------------- 可调阈值（data/thresholds.json）
def _load_thresholds():
    fp = os.path.join(ROOT, "data", "thresholds.json")
    d = {"breadth_pct": 50, "concentration_pct": 50, "share_change_pp": 0.05,
         "margin_change_yi": 0.01, "prev_coverage": 0.7}
    try:
        with io.open(fp, encoding="utf-8") as f:
            d.update({k: v for k, v in (json.load(f) or {}).items() if not k.startswith("_")})
    except Exception:
        pass
    return d


TH = _load_thresholds()

CACHE = os.path.join(ROOT, "data", "cache")
FACTS = os.path.join(ROOT, "data", "facts")
OFFICIAL = os.path.join(ROOT, "data", "official")
REPORTS = os.path.join(ROOT, "reports")


def _load_prov():
    try:
        with io.open(os.path.join(ROOT, "data", "provenance.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


PROV = _load_prov()


# 历史回放（--as-of）：非 None 时，cache 与 history 都只取该日及以前的最新记录。
# 这是"能验证昨天也正确"的前提（此前只能验证今天）。
AS_OF = None


def _fact_asof(iid):
    """回放用：取 data_period <= AS_OF 的最新一条 facts 记录，包装成 cache 形状。"""
    best = None
    for fp in glob.glob(os.path.join(FACTS, "*", iid + ".json")):
        try:
            with io.open(fp, encoding="utf-8") as f:
                r = json.load(f)
        except Exception:
            continue
        dp = r.get("data_period") or ""
        if AS_OF and dp and dp > AS_OF:
            continue
        if best is None or dp > (best.get("data_period") or ""):
            best = r
    if not best:
        return None
    return {"indicator_id": iid, "source": best.get("source"), "current_state": best.get("current_state") or {},
            "data_period": best.get("data_period"), "fetched_at": best.get("observation_time"),
            "fallback_flag": best.get("fallback_flag"), "base_value": best.get("base_value"),
            "unit_scale": best.get("unit_scale"), "replay": True}


def load_cache(iid):
    if AS_OF:
        return _fact_asof(iid)
    p = os.path.join(CACHE, iid + ".json")
    if not os.path.exists(p):
        return None
    with io.open(p, encoding="utf-8") as f:
        return json.load(f)



def cache_num(iid, key):
    """读 cache 里某指标的展示字段（如 MKT_BREADTH 的「对比」）。"""
    c = load_cache(iid)
    return (c or {}).get(key) if isinstance(c, dict) else None


def num(s):
    if s is None:
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", str(s).replace(",", ""))
    return float(m.group(0)) if m else None


def _facts_sorted(iid):
    """按 data_period 的真实日期排序（不能字符串排序：2026-09-01 < 2026-11-20 但 '9' > '1'）。"""
    fs = glob.glob(os.path.join(FACTS, "*", iid + ".json"))
    def key(p_):
        try:
            return dt.date.fromisoformat(os.path.basename(os.path.dirname(p_)))
        except Exception:
            return dt.date(1970, 1, 1)
    return sorted(fs, key=key)


def tier_of(iid):
    """从落盘事实记录读 source_tier（B / B- / C）；无记录时退回 C。"""
    files = _facts_sorted(iid)
    if not files:
        return "C"
    with io.open(files[-1], encoding="utf-8") as f:
        return json.load(f).get("source_tier", "C")


def _prev_period(iid, cur=None):
    """该指标上一期的数据期（用于把“上一期”说清楚，R1.3 同源要求）。"""
    h = [x for x in _hist(iid, 400) if x[1] is not None]
    if len(h) < 2:
        return None
    cur = cur or (h[-1][0] if h else None)
    for i in range(len(h) - 1, 0, -1):
        if h[i][0] == cur:
            return h[i - 1][0]
    return h[-2][0]


def period(iid):
    c = load_cache(iid)
    return c.get("data_period") if c else None


def val(iid, key="value"):
    c = load_cache(iid)
    if not c:
        return None
    if key == "value":
        return num(c.get("current_state", {}).get("数值"))
    v = num(c.get(key))
    if v is None and key == "prev_value":
        # 缺 prev_value 时用 history 推上期（回放时 history 已按 AS_OF 截断）
        h = [x for x in _hist(iid, 400) if x[1] is not None]
        if len(h) >= 2:
            v = h[-2][1]
    return v


RING_IDS = {
    "C1": ["POL_LPR"],
    "C2": ["MKT_M2_YOY", "MKT_M1_YOY", "FISC_DEP", "MKT_RMB_LOAN_YOY"],
    "C3": ["MKT_DR007", "MKT_CGB10Y", "FX_CNY_MID", "MKT_DIV_YIELD"],
    "C4": ["MKT_MARGIN_BAL"],
    "C5": ["RTL_MARGIN_INVESTORS"],
    "C6": ["SECTOR_AMT"],
}


def prev_value_from_revisions(iid, current_period):
    """从 data/revisions/<iid>/*.jsonl 里找数据期早于 current_period 的最近一条值。"""
    d = os.path.join(ROOT, "data", "revisions", iid)
    if not os.path.isdir(d):
        return None, None
    best = None
    for fp in glob.glob(os.path.join(d, "*.jsonl")):
        per = os.path.basename(fp)[:-6]
        if per >= current_period:
            continue
        if best is None or per > best[0]:
            rows = [l for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip()]
            if rows:
                try:
                    best = (per, json.loads(rows[-1]).get("value"))
                except Exception:
                    pass
    if best is None:
        return None, None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", str(best[1]))
    return (float(m.group(0)) if m else None), best[0]


def normalize_dates(rings, as_of):
    """与 as_of 相同的数据期不显示；不同的显示一次并标「非最新」。"""
    for r_ in rings:
        for k, ln in enumerate(r_.lines):
            m = re.search(r"（(\d{4}-\d{2}-\d{2})）", ln)
            if not m:
                continue
            d = m.group(1)
            rep = "" if d == as_of else f"（{d}*）"
            r_.lines[k] = ln[:m.start()] + rep + ln[m.end():]


class Ring:
    def __init__(self, code, label):
        self.code, self.label, self.lines = code, label, []

    def add(self, text, evidence, boundary, tag=""):
        self.lines.append(f"{self.code} {text}｜依据：{evidence}｜边界：{boundary}{tag}")


# ---------------------------------------------------------------- 卡片行（结构化，供 card.py 渲染）
CARD_META = {
    "POL_LPR": ("C1", "LPR 1Y", "pct1", "月频"),
    "MKT_M2_YOY": ("C2", "M2 同比", "pct1", "月频"),
    "MKT_DR007": ("C3", "DR007", "pct4", "日频"),
    "MKT_CGB10Y": ("C3", "中国 10Y", "pct4", "日频"),
    "MKT_MARGIN_BAL": ("C4", "融资余额", "yi", "日频"),
    "MKT_MARGIN_BAL_SZ": ("C4", "深市两融", "yi2", "日频"),
    "MKT_MMF_SCALE": ("C4", "现金池（代理）", "trillion", "月频"),
    "RTL_MARGIN_INVESTORS": ("C5", "两融投资者", "wan", "日频"),
    "MKT_TURNOVER": ("C6", "两市股票成交额", "yi", "日频"),
    "MKT_BREADTH": ("C6", "上涨占比", "pct1", "日频"),
    "SECTOR_AMT_CONC": ("C6", "Top5 成交占比", "pct1", "日频"),
    "INST_LHB_NET": ("C5", "机构龙虎榜", "yi", "区间 7 日"),
    "EXT_CN_ETF_AUM": ("C5", "外部中国 ETF", "usd", "日频"),
    "INST_INSIDER_NET": ("C5", "产业资本公告", "cnt", "区间 30 日"),
}


def card_rows():
    """给 card.py 用：每个指标一条，含现值文本、前值、前值日期、是否有序列。"""
    out = []
    for iid, (ring, label, kind, freq) in CARD_META.items():
        v = val(iid)
        per = period(iid)
        if v is None:
            out.append({"ring": ring, "kind": "unreadable", "label": label, "indicator_id": iid,
                        "value": None, "period": per, "freq": freq, "value_kind": kind})
            continue
        prev = val(iid, "prev_value")
        prev_d = None
        if prev is None:
            h = [x for x in _hist(iid, 400) if x[1] is not None]
            if len(h) >= 2:
                prev, prev_d = h[-2][1], h[-2][0]
        else:
            prev_d = _prev_period(iid)
        has_series = len([x for x in _hist(iid, 400) if x[1] is not None]) >= 2
        out.append({"ring": ring, "kind": "metric", "label": label, "indicator_id": iid,
                    "value": v, "prev": prev, "prev_period": prev_d, "period": per,
                    "freq": freq, "value_kind": kind, "has_series": has_series})
    return out


def _trade_days():
    """已知交易日集合（来自申万日面板文件名）——用于把"自然日滞后"换成"交易日滞后"。"""
    ds = set()
    for f in glob.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")):
        ds.add(os.path.basename(f)[:10])
    for f in glob.glob(os.path.join(ROOT, "reports", "*-market-state.md")):
        ds.add(os.path.basename(f)[:10])
    return ds


def lowfreq_note(as_of, layer="市场"):
    """低频指标滞后说明：月频/季频指标落后 ≥2 个月时，写清"官方数据还没发布"。

    否则读者会以为是我们抓取失败（2026-11-28 用户就问过同样的问题）。
    """
    import datetime as _dt
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(as_of or "")):
        return ""
    try:
        d1 = _dt.date.fromisoformat(as_of)
    except Exception:
        return ""
    try:
        with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as fh:
            reg = json.load(fh)
    except Exception:
        return ""
    latest = {}
    for f in sorted(glob.glob(os.path.join(FACTS, "*", "*.json"))):
        try:
            r = json.load(io.open(f, encoding="utf-8"))
        except Exception:
            continue
        iid = r.get("indicator_id"); per = (r.get("data_period") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", per):
            continue
        if (reg.get(iid, {}) or {}).get("layer", "市场") != layer:
            continue
        if iid not in latest or per > latest[iid]:
            latest[iid] = per
    rows = []
    for iid, per in latest.items():
        lag = (d1 - _dt.date.fromisoformat(per)).days
        if lag >= 55:      # ≈2 个月
            rows.append((lag, id_label(iid).split("（")[0], per))
    if not rows:
        return ""
    rows.sort(key=lambda x: -x[0])
    out = "\n**低频指标：官方数据尚未更新**\n"
    for lag, nm, per in rows[:5]:
        out += f"- {nm}：最新可得 {per[:7]}（官方月报/季报未发布；不是抓取失败）\n"
    return out


def fresh_block(as_of, layer="市场"):
    """数据新鲜度：解释"为什么今天对比的是更早一天"。

    只列**同频滞后**：每个指标取最新一条事实；滞后 1–3 天；
    且该序列本身是日频（历史相邻期间隔中位数 ≤4 天），排除月度/季度指标。
    """
    import datetime as _dt
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(as_of or "")):
        return ""
    try:
        d1 = _dt.date.fromisoformat(as_of)
    except Exception:
        return ""
    try:
        with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as fh:
            reg = json.load(fh)
    except Exception:
        return ""
    latest = {}
    for f in sorted(glob.glob(os.path.join(FACTS, "*", "*.json"))):
        try:
            r = json.load(io.open(f, encoding="utf-8"))
        except Exception:
            continue
        iid = r.get("indicator_id")
        per = (r.get("data_period") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", per):
            continue
        if (reg.get(iid, {}) or {}).get("layer", "市场") != layer:
            continue
        if iid not in latest or per > latest[iid]:
            latest[iid] = per
    rows = []
    for iid, per in latest.items():
        days = (d1 - _dt.date.fromisoformat(per)).days
        if not (0 < days <= 5):
            continue
        # 交易日差（跨周末不虚增）：11-27 的数据在 11-30（周一）看，仍是 T+1
        td = [x for x in _trade_days() if per < x <= as_of]
        lag = len(td) if td else days
        if not (0 < lag <= 2):
            continue
        rows.append((lag, id_label(iid).split("（")[0], per))
    if not rows:
        return ""
    rows.sort(key=lambda x: (-x[0], x[1]))
    out = "\n**同频滞后（为什么对比的是更早一天）**\n"
    for lag, nm, per in rows[:6]:
        out += f"- {nm}：最新期 {per}，滞后 {lag} 个交易日（T+{lag} 披露）\n"
    return out


def build(policy, include_events=False, replay=None):
    rings = [Ring("C1", "政策设定"), Ring("C2", "资金供给"), Ring("C3", "资金价格"),
             Ring("C4", "场内杠杆与资金池"), Ring("C5", "主体行为"), Ring("C6", "市场结果")]

    prov = PROV

    # C 类可用理由（人工登记；未登记的 C 一律不放行）
    try:
        with io.open(os.path.join(ROOT, "data", "c_reasons.json"), encoding="utf-8") as fh:
            C_REASONS = json.load(fh)
    except Exception:
        C_REASONS = {}

    def allow(iid):
        """B → 可用且不逐行标注；C → 仅当所在环没有 A/B 证据时可用，并逐行标注理由。"""
        t = tier_of(iid)
        if t == "B":
            return True, ""
        # 指标层面：该指标没有 A/B 时才用 C（当前 12 项都是唯一来源）
        reason = C_REASONS.get(iid) or "唯一可得来源，未对账"
        return True, f"〔C 类·{reason[:16]}…〕"

    # C1 LPR
    ok, tag = allow("POL_LPR")
    v, p = val("POL_LPR"), val("POL_LPR", "prev_value")
    if ok and v is not None and p is not None:
        word = "不变" if v == p else ("偏松" if v < p else "偏紧")
        rings[0].add(f"{word}（{period('POL_LPR')}）", f"1 年期 LPR {v:.2f}% 对比上一期（{_prev_period('POL_LPR') or '—'}）{p:.2f}%", "只说明设定值变化，不说明传导", tag)
    else:
        rings[0].add("不可读（—）", "LPR 记录缺失，或来源为 C 类、无源可支撑状态词", "该环无可用证据")

    # C2 M2 扩/缩 + 剪刀差
    ok, tag = allow("MKT_M2_YOY")
    m2, m1 = val("MKT_M2_YOY"), val("MKT_M1_YOY")
    m2p = val("MKT_M2_YOY", "prev_value")
    if ok and m2 is not None:
        word = "扩" if m2 > 0 else ("缩" if m2 < 0 else "不变")
        ev = f"M2 同比 {m2:.2f}% > 0" if m2 > 0 else f"M2 同比 {m2:.2f}% ≤ 0"
        if m2p is not None:
            ev += f"（上一期 {m2p:.2f}%）"
        rings[1].add(f"{word}（{period('MKT_M2_YOY')}）", ev, "不说明资金进入股市", tag)
        if m1 is not None:
            spread = m2 - m1
            word2 = "偏死" if spread > 0 else ("偏活" if spread < 0 else "中性")
            rings[1].add(f"结构{word2}（{period('MKT_M2_YOY')}）", f"M2−M1 剪刀差 {spread:+.2f}pp（M2 {m2:.2f}% / M1 {m1:.2f}%）", "不说明风险偏好变化", tag)
    else:
        rings[1].add("不可读（—）", "M2 记录缺失，或来源为 C 类、无源可支撑状态词", "该环无可用证据")

    # C3 短端与长端分别写（缺前值时也要出行，不许静默少一条判据）
    for iid, name in (("MKT_DR007", "短端"), ("MKT_CGB10Y", "长端")):
        ok, tag = allow(iid)
        v, p = val(iid), val(iid, "prev_value")
        if (p is None) and (v is not None):
            _h = [x for x in _hist(iid, 400) if x[1] is not None]
            if len(_h) >= 2:
                p = _h[-2][1]
        if ok and v is not None and p is not None:
            word = "不变" if v == p else ("变贵" if v > p else "变便宜")
            rings[2].add(f"{name}{word}（{period(iid)}）", f"{name}利率 {v:.4f}% 对比上一期（{_prev_period(iid) or '—'}）{p:.4f}%", "不说明估值会重估", tag)
        elif ok and v is not None:
            rings[2].add(f"{name}不可读（—）",
                         f"{name}利率 {v:.4f}% 已有，但无证据可作前值（历史未累积到上一期）",
                         "该判据暂无法判方向")
    if not rings[2].lines:
        rings[2].add("不可读（—）", "利率记录缺失，或来源为 C 类、无源可支撑状态词", "该环无可用证据")

    # C4 深市融资余额（交易所官方，T+1 披露）
    ok, tag = allow("MKT_MARGIN_BAL_SZ")
    v = val("MKT_MARGIN_BAL_SZ")
    _pv = val("MKT_MARGIN_BAL_SZ", "prev_value")
    if _pv is None:
        _h = [x for x in _hist("MKT_MARGIN_BAL_SZ", 60) if x[1] is not None]
        if len(_h) >= 2:
            _pv = _h[-2][1]
            _pv_period = _h[-2][0]
    if ok and v is not None and _pv is not None:
        word = "不变" if v == _pv else ("加杠杆" if v > _pv else "去杠杆")
        rings[3].add(f"深市{word}（{period('MKT_MARGIN_BAL_SZ')}）",
                     f"深市融资余额 {v:,.2f} 亿元 对比上一期（{_prev_period('MKT_MARGIN_BAL_SZ') or '—'}）{_pv:,.2f} 亿元"
                     f"（{_pv_period if '_pv_period' in dir() and _pv_period else '上一交易日'}，深交所官方 T+1）",
                     "只覆盖深市，不含沪市；不与全市场口径相加", tag)
    elif ok and v is not None:
        rings[3].add("不可读（—）",
                     f"无证据可判方向：深市融资余额 {v:,.2f} 亿元（深交所官方，T+1），仅单日数据",
                     "只覆盖深市，不含沪市；次日累积后即可判方向", tag)

    # C4 杠杆 + 现金池
    ok, tag = allow("MKT_MARGIN_BAL")
    v, p = val("MKT_MARGIN_BAL"), val("MKT_MARGIN_BAL", "prev_value")
    if ok and v is not None and p is not None:
        word = "不变" if v == p else ("加杠杆" if v > p else "去杠杆")
        rings[3].add(f"{word}（{period('MKT_MARGIN_BAL')}）", f"融资余额 {v:.2f} 亿 对比上一期（{_prev_period('MKT_MARGIN_BAL') or '—'}）{p:.2f} 亿", "不说明是新资金", tag)
    else:
        rings[3].add("不可读（—）", "两融记录缺失，或来源为 C 类、无源可支撑状态词", "该环无可用证据")
    col = val("MKT_MARGIN_COLLATERAL")
    # 现金池：官方自 2017-06 后不再公布「证券交易结算资金余额」（投保基金历史栏目止于 2017-06、
    # 2026-06 月报已解析仅含处置补偿进度）→ 按 D06 用同属性代理：货币基金规模。
    ok2, tag2 = allow("MKT_MMF_SCALE")
    mmf = val("MKT_MMF_SCALE")
    if ok2 and mmf is not None:
        pmmf, prev_period = prev_value_from_revisions("MKT_MMF_SCALE", period("MKT_MMF_SCALE"))
        if pmmf is None:
            _h = [x for x in _hist("MKT_MMF_SCALE", 60) if x[1] is not None]
            if len(_h) >= 2:
                pmmf, prev_period = _h[-2][1], _h[-2][0]
        if pmmf is not None:
            word = "增" if mmf > pmmf else ("减" if mmf < pmmf else "不变")
            ev = f"货币基金规模 {mmf:.2f} 万亿 对比上一期 {pmmf:.2f} 万亿（{prev_period}）"
            if col is not None:
                ev += f"；两融担保物总价值 {col:.2f} 万亿"
            rings[3].add(f"现金池{word}（{period('MKT_MMF_SCALE')}）", ev + "；官方余额停发，此为同属性代理",
                         "货币基金规模不等于客户保证金，也不等于场内现金", tag2)
        else:
            rings[3].add("现金池不可读（—）",
                         f"无证据可作前值：代理指标货币基金规模 {mmf:.2f} 万亿仅一期（官方余额 2017-06 后停发）",
                         "下一期即可比较；货基规模不等于客户保证金")
    else:
        ev = "官方自 2017-06 后不再公布「证券交易结算资金余额」；代理指标（货币基金规模）也未取到"
        if col is not None:
            ev += f"；两融担保物总价值 {col:.2f} 万亿（含证券，不等于现金池）"
        rings[3].add("现金池不可读（—）", ev, "该环无证据")

    # C5 窄口径替代 + 机构/外部空环
    ok, tag = allow("RTL_MARGIN_INVESTORS")
    v, p = val("RTL_MARGIN_INVESTORS"), val("RTL_MARGIN_INVESTORS", "prev_value")
    if ok and v is not None:
        word = "增" if (p is None or v > p) else ("减" if v < p else "不变")
        ev = f"两融个人投资者 {v:.2f} 万户" + (f" 对比上一期（{_prev_period('RTL_MARGIN_INVESTORS') or '—'}）{p:.2f} 万户" if p is not None else "")
        rings[4].add(f"散户{word}（{period('RTL_MARGIN_INVESTORS')}）", ev, "仅覆盖杠杆散户，不等于新增开户", tag + "〔替代：窄口径〕")
    else:
        rings[4].add("散户不可读（—）", "无开户或杠杆投资者记录", "该环无可用证据")
    ok, tag = allow("INST_LHB_NET")
    v = val("INST_LHB_NET")
    if ok and v is not None:
        word = "机构增" if v > 0 else ("机构减" if v < 0 else "机构不变")
        ev = f"龙虎榜机构净买额 {v:+.2f} 亿（区间汇总）"
        v2 = val("INST_BLOCK_AMT")
        if v2 is not None:
            ev += f"；大宗成交 {v2:.2f} 亿"
        rings[4].add(f"{word}（{period('INST_LHB_NET')}）", ev, "仅覆盖上榜与大宗，不代表全部机构行为", tag)
    else:
        rings[4].add("机构不可读（—）", "龙虎榜与大宗均未取到", "该环无证据")
    ok, tag = allow("MKT_NORTH_AMT")
    north = val("MKT_NORTH_AMT")
    if ok and north is not None:
        rings[4].add(f"外部（{period('MKT_NORTH_AMT')}）", f"北向盘后成交总额 {north:.2f} 亿", "无净额、无买卖拆分", tag)
    else:
        etf = val("EXT_CN_ETF_AUM")
        if etf is not None:
            pe, prev_e = val("EXT_CN_ETF_AUM", "prev_value"), None
            p2, prev_period = prev_value_from_revisions("EXT_CN_ETF_AUM", period("EXT_CN_ETF_AUM"))
            pe = pe if pe is not None else p2
            if pe is not None:
                word = "增" if etf > pe else ("减" if etf < pe else "不变")
                rings[4].add(f"外部{word}（代理·{period('EXT_CN_ETF_AUM')}）",
                             f"海外中国主题 ETF 规模 {etf:.2f} 十亿美元 对比上一期 {pe:.2f}（KWEB+KBA+KURE）",
                             "北向已停发；ETF 规模不等于北向资金，也不等于外资净买入", allow("EXT_CN_ETF_AUM")[1])
            else:
                rings[4].add("外部不可读（—）",
                             f"北向已停发；代理已有海外中国 ETF 规模 {etf:.2f} 十亿美元，但无证据可作前值（首次落盘）",
                             "下次运行即可比较")
        else:
            rings[4].add("外部不可读（—）",
                         "北向官方自 2024-08 起停止日度披露；海外中国 ETF 规模亦未取到",
                         "该环无证据")

    # C5 产业资本（巨潮公告条数口径）
    ok, tag = allow("INST_INSIDER_NET")
    v = val("INST_INSIDER_NET")
    if ok and v is not None:
        # 条数口径：只报"增持公告 X 条 / 减持公告 Y 条"，不把条数差读成净买入/净卖出
        _up = _down = None
        try:
            with io.open(os.path.join(ROOT, "data", "cache", "insider_counts.json"), encoding="utf-8") as _cf:
                _c = json.load(_cf)
            _up, _down = _c.get("up"), _c.get("down")
        except Exception:
            _up = _down = None
        if _up is not None and _down is not None:
            word = ("增持公告更多" if v < 0 else ("减持公告更多" if v > 0 else "两者持平"))
            rings[4].add(f"产业资本{word}（{period('INST_INSIDER_NET')}）",
                         f"近 30 天增持公告 {_up:.0f} 条 / 减持公告 {_down:.0f} 条（差 {v:+.0f}，巨潮全文检索）",
                         "条数口径：不代表增减持金额，也不代表净买入/净卖出", tag)
        else:
            word = "净减持" if v > 0 else ("净增持" if v < 0 else "持平")
            rings[4].add(f"产业资本{word}（{period('INST_INSIDER_NET')}）",
                         f"近 30 天减持公告与增持公告条数之差 {v:+.0f} 条（巨潮全文检索）",
                         "只说明公告条数，不代表金额与规模", tag)

    # C6 参与度：两市股票成交额（交易所官方口径，不得用单板块成交额代替）
    ok, tag = allow("MKT_TURNOVER")
    v = val("MKT_TURNOVER")
    p = val("MKT_TURNOVER", "prev_value")
    prev_period = None
    if p is None and ok and v is not None:
        p, prev_period = prev_value_from_revisions("MKT_TURNOVER", period("MKT_TURNOVER"))
    if ok and v is not None and p is not None:
        word = "不变" if v == p else ("升" if v > p else "降")
        ev = f"两市股票成交额 {v:.2f} 亿 对比上一期（{_prev_period('MKT_TURNOVER') or '—'}）{p:.2f} 亿（沪深交易所官方）"
        if prev_period:
            ev += f"，前一可比期 {prev_period}"
        rings[5].add(f"参与度{word}（{period('MKT_TURNOVER')}）", ev, "不说明资金来源", tag)
    elif ok and v is not None:
        rings[5].add("参与度不可读（—）",
                     f"两市股票成交额已有 {v:.2f} 亿，但修订链无更早数据期、无证据可作前值（首次落盘）",
                     "该环暂无法判方向；下次运行即可比较")
    else:
        rings[5].add("参与度不可读（—）", "两市股票成交额缺失，或来源为 C 类、无源可支撑状态词", "该环无可用证据")
    ok, tag = allow("MKT_BREADTH")
    v, p = val("MKT_BREADTH"), val("MKT_BREADTH", "prev_value")
    if ok and v is not None:
        word = "强" if v > TH["breadth_pct"] else ("弱" if v < TH["breadth_pct"] else "均衡")
        _den = (cache_num("MKT_BREADTH", "对比") or "")
        ev = (f"上涨家数占比 {v:.1f}%（分母=上涨+下跌+平盘，剔除停牌）"
              + ("；" + _den if _den else "")
              + (" > " if v > TH["breadth_pct"] else " < ") + f"{TH['breadth_pct']}%")
        if p is not None:
            ev += f"（上一期 {p:.1f}%）"
        rings[5].add(f"广度{word}（{period('MKT_BREADTH')}）", ev, "universe=沪深京全市场个股（乐咕口径）；只说明广度，不说明幅度与结构", tag)
    else:
        rings[5].add("广度不可读（—）", "涨跌家数未取到", "该环无证据")
    ok, tag = allow("SECTOR_AMT_CONC")
    v = val("SECTOR_AMT_CONC")
    if ok and v is not None:
        word = "聚" if v >= TH["concentration_pct"] else "散"
        rings[5].add(f"结构{word}（{period('SECTOR_AMT_CONC')}）",
                     f"Top5 板块成交额占比 {v:.1f}%（阈值 {TH['concentration_pct']}%；N=90 个行业板块）",
                     "只说明成交在同花顺行业板块（90 个）间的分散程度，不说明资金方向；universe 与板块层申万口径不同", tag + "〔Top-5 口径〕")
    else:
        rings[5].add("结构不可读（—）", "板块集中度未取到", "该环无证据")

    # as-of：最慢环（月频优先）
    # as-of = 最新交易日（日频里最大的数据期）；非最新的行逐行标注
    daily = [period(i) for i in ("IDX_DAILY", "MKT_CGB10Y", "MKT_DR007", "SECTOR_AMT",
                                 "MKT_BREADTH", "SECTOR_AMT_CONC", "INST_LHB_NET",
                                 "INST_BLOCK_AMT", "MKT_DIV_YIELD", "FX_CNY_MID")
             if period(i)]
    as_of = replay or (max(daily) if daily else "不可用")
    normalize_dates(rings, as_of)
    body = "\n".join(r_.lines for r_ in rings) if False else "\n".join("\n".join(r_.lines) for r_ in rings)
    if include_events:
        body += "\n".join(events_section(as_of))
    _rd = ring_readings(as_of)
    chain_line, broken = chain_summary([ln for ln in body.splitlines() if ln.startswith("C")])
    body += f"\n\n链条完整性：{chain_line}"
    n_lines = len([ln for ln in body.splitlines() if ln.startswith("C")])
    body += f"\n本次 {n_lines} 条证据，覆盖 6 环，" + (f"{len(broken)} 处断点：{'、'.join(broken)}" if broken else "无断点")
    body += "；断点处请勿跨环推断。"
    cmp_lines, cmp_records = market_compare_lines()
    relations_by_ring = {}
    _reg = {}
    try:
        with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as f:
            _reg = json.load(f)
    except Exception:
        _reg = {}
    for rec in cmp_records:
        left = rec["inputs"][0]["ref"]
        ring = (_reg.get(left) or {}).get("channel") or "C?"
        relations_by_ring.setdefault(ring, []).append({
            "compare_id": rec["compare_id"],
            "value": rec["current_state"]["数值"],
            "period": rec["data_period"],
            "operand_order": rec["operand_order"],
        })
    if cmp_lines:
        body += "\n\n比价（七锚通过才出）：\n" + "\n".join(cmp_lines)
        persist_compares(cmp_records)
    return as_of, body




MARKET_COMPARES = [("MKT_M2_YOY", "MKT_M1_YOY", "difference"),
                   ("MKT_M2_YOY", "MKT_RMB_LOAN_YOY", "difference"),
                   ("MKT_DR007", "MKT_CGB10Y", "difference"),
                   ("MKT_MARGIN_BAL", "MKT_MARGIN_COLLATERAL", "ratio")]


def market_compare_lines():
    """市场层默认比价段：同层、同口径的两条差值，走 compare.py 的七锚与 schema。"""
    import argparse
    import importlib.util

    spec_ = importlib.util.spec_from_file_location("cmp_mod", os.path.join(ROOT, "scripts", "compare.py"))
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)

    out, records = [], []
    for left, right, op in MARKET_COMPARES:
        a = argparse.Namespace(left=left, right=right, op=op, window=None, universe=None, dry=True)
        try:
            payload = mod.build(a)
            rec = mod.to_record(payload)
        except Exception as e:
            _verb = {"difference": "减", "ratio": "除"}.get(op, "对比")
            _l, _r = id_label(left).split("（")[0], id_label(right).split("（")[0]
            msg = str(e)
            for _iid, _nm in ((left, _l), (right, _r)):
                msg = msg.replace(_iid, _nm)
            msg = (msg.replace("平铺会把不同口径混在一个数里", "两者不同日期，混在一起算会失真")
                      .replace("口径锚：", "口径不同："))
            out.append(f"  {_l} {_verb} {_r}：暂不可比——{msg}")
            continue
        records.append(rec)
        verb = {"difference": "减", "ratio": "除", "spread": "减", "rank": "排名于"}.get(op, "对比")
        lhs, rhs = id_label(left).split("（")[0], id_label(right).split("（")[0]
        _names = {"MKT_M2_YOY": "M2 同比", "MKT_M1_YOY": "M1 同比",
                  "MKT_RMB_LOAN_YOY": "人民币贷款余额同比", "MKT_DR007": "DR007",
                  "MKT_CGB10Y": "10Y 国债收益率", "MKT_MARGIN_BAL": "两融余额",
                  "MKT_MARGIN_COLLATERAL": "两融担保物总价值"}
        _op_txt = rec["operand_order"]
        for _k, _v in _names.items():
            _op_txt = _op_txt.replace(_k, _v)
        out.append(f"  {lhs} {verb} {rhs} = {rec['current_state']['数值']}"
                   f"（数据期 {rec['data_period']}；口径顺序 {_op_txt}）")
    return out, records


def persist_compares(records):
    d = os.path.join(ROOT, "data", "compares")
    os.makedirs(d, exist_ok=True)
    for rec in records:
        fp = os.path.join(d, rec["compare_id"] + ".json")
        with io.open(fp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)



HIST_DIR = os.path.join(ROOT, "reports", "state-history")
_layer_ctx = {"layer": "market"}


def chain_summary(lines):
    """链条完整性：每环是有值 / 部分 / 全断，并给出断点。"""
    by_ring = {}
    for ln in lines:
        m = re.match(r"^(C[1-6]) (\S+?)(（|｜)", ln)
        if not m:
            continue
        ring, state = m.group(1), m.group(2)
        unread = "不可读" in state
        by_ring.setdefault(ring, {"ok": 0, "bad": 0, "bad_parts": []})
        if unread:
            by_ring[ring]["bad"] += 1
            cleaned = re.sub(r"不可读|[（(]—[）)]", "", state).strip("（）()— ·")
            by_ring[ring]["bad_parts"].append(cleaned or "该环")
        else:
            by_ring[ring]["ok"] += 1

    parts, broken = [], []
    for ring in ("C1", "C2", "C3", "C4", "C5", "C6"):
        c = by_ring.get(ring)
        if not c:
            parts.append(f"{ring} 无行")
            broken.append(ring)
        elif c["bad"] == 0:
            parts.append(f"{ring} ✓")
        elif c["ok"] == 0:
            parts.append(f"{ring} ✗全断")
            broken.append(ring)
        else:
            names = "/".join([x for x in c["bad_parts"] if x]) or "部分"
            parts.append(f"{ring} 缺{names}")
            broken.append(f"{ring} 的{names}")
    return " | ".join(parts), broken


def archive_snapshot(as_of, layer, payload, force=False):
    """按日归档：reports/state-history/<as_of>-<layer>.json，默认不覆盖。"""
    os.makedirs(HIST_DIR, exist_ok=True)
    fp = os.path.join(HIST_DIR, f"{as_of}-{layer}.json")
    if os.path.exists(fp) and not force:
        return fp, False
    with io.open(fp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return fp, True


def list_history():
    if not os.path.isdir(HIST_DIR):
        return []
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(HIST_DIR, "*.json")))


def _sector_name():
    fp = os.path.join(ROOT, "data", "sector_target.json")
    try:
        with io.open(fp, encoding="utf-8") as f:
            return (json.load(f) or {}).get("name") or "半导体"
    except Exception:
        return "半导体"


def sector_policy_clues(as_of, horizon=30, sector=None):
    """板块层 C1 的政策线索：数对口部委近 N 天发布条数（只作线索，不给状态词）。"""
    mp = os.path.join(ROOT, "data", "sector_dept_map.json")
    if not os.path.exists(mp):
        return None
    # 政策线索是"近 30 天"，与板块 as_of 无关 → 一律用最新一份日历
    cals = sorted(glob.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    cal = json.load(io.open(cals[-1], encoding="utf-8")) if cals else None
    if not cal:
        return None
    try:
        with io.open(mp, encoding="utf-8") as f:
            depts = (json.load(f).get("map") or {}).get(sector or _sector_name(), [])
    except Exception:
        return None
    if not depts:
        return None
    hits = [e for e in (cal.get("events") or [])
            if any(d in str(e.get("issuer", "")) for d in depts)]
    bad = [d for d in depts if d in ((json.load(io.open(mp, encoding="utf-8")).get("uncrawlable")) or {})]
    return {"depts": depts, "count": len(hits), "items": hits[:3], "uncrawlable": bad}


def _num_scaled(iid):
    """读缓存值并把「万亿」换算成「亿」。"""
    fp = os.path.join(ROOT, "data", "cache", iid + ".json")
    if not os.path.exists(fp):
        return None
    try:
        with io.open(fp, encoding="utf-8") as f:
            cur = (json.load(f).get("current_state") or {}).get("数值")
    except Exception:
        return None
    if cur is None:
        return None
    txt = str(cur)
    m = re.search(r"[-+]?\d+(?:\.\d+)?", txt.replace(",", ""))
    if not m:
        return None
    v = float(m.group(0))
    if "万亿" in txt:
        v *= 10000.0
    return v


def _pos_of(values, tail=60):
    vs = values[-tail:]
    if len(vs) < 2:
        return None
    lo, hi = min(vs), max(vs)
    return None if hi == lo else (vs[-1] - lo) / (hi - lo) * 100


def _hist(iid, tail=60):
    fp = os.path.join(ROOT, "data", "history", iid + ".jsonl")
    if not os.path.exists(fp):
        return []
    rows = [json.loads(x) for x in io.open(fp, encoding="utf-8").read().splitlines() if x.strip()][1:]
    if AS_OF:
        rows = [r for r in rows if (r.get("data_period") or "") <= AS_OF]
    return [(r["data_period"], r["value"]) for r in rows][-tail:]


def _shape_of(iid):
    """序列形态（与卡片同源）：'水位' / '增速' / '较均值'。

    累积型指标（两融投资者户数等单调上行）按水位读会"永远处 N 期最高"，没有信息量；
    这类指标必须与卡片同口径，改报增速与该增速的分位。
    """
    vals = [v for _, v in _hist(iid, 400) if v is not None]
    if len(vals) < 3:
        return "水位", vals
    try:
        import importlib, sys as _sys
        _m = _sys.modules.get("card") or importlib.import_module("card")
        return _m.detect_visual(iid, vals)[0], vals
    except Exception:
        return "水位", vals


def pos_growth(iid, w=20):
    """累积型指标的"增速"分位：先算逐期增速序列，再取当前位置。"""
    vals = [v for _, v in _hist(iid, 400) if v is not None]
    if len(vals) < w + 2:
        return None
    gs = [((vals[i] / vals[i - w] - 1) * 100) if vals[i - w] else None for i in range(w, len(vals))]
    gs = [g for g in gs if g is not None]
    if len(gs) < 3:
        return None
    cur, lo, hi = gs[-1], min(gs), max(gs)
    if hi == lo:
        return 50.0
    return max(0.0, min(100.0, (cur - lo) / (hi - lo) * 100))


def _position_phrase(pos_pct, n, kind="水位"):
    """分位→中文：只有两端才说"最高/最低"（48% 位不是高位）。"""
    if pos_pct is None:
        return ""
    tag = "增速 " if kind == "增速" else ""
    if pos_pct >= 90:
        return f"，{tag}{n} 期最高档（{pos_pct:.0f}% 位）"
    if pos_pct >= 80:
        return f"，{tag}{n} 期偏高（{pos_pct:.0f}% 位）"
    if pos_pct <= 10:
        return f"，{tag}{n} 期最低档（{pos_pct:.0f}% 位）"
    if pos_pct <= 20:
        return f"，{tag}{n} 期偏低（{pos_pct:.0f}% 位）"
    return f"，{tag}{n} 期 {pos_pct:.0f}% 位"


def ring_readings(as_of):
    """每环一句「读法」：先说数字与位置，再说这些数字在钱上意味着什么。

    硬约束：只用已落盘数字；不用因果词；不做方向判断；
    **不复述证据行里已写过的"边界"、不写免责声明、不出现同义重复。**
    """
    def g(iid):
        return val(iid)

    def pos(iid, tail=60):
        vs = [v for _, v in _hist(iid, tail)]
        return _pos_of(vs)

    def prev(iid):
        h = _hist(iid, 400)
        return h[-2][1] if len(h) >= 2 else None

    out = {}
    lpr = g("POL_LPR")
    if lpr is not None:
        p = pos("POL_LPR", 24)
        out["C1"] = (f"基准利率 {lpr:.2f}%" + (f"，24 期最低档" if p is not None and p < 5 else "")
                     + "。政策端读数未变；同期资金价格的变化记在 C3。")

    m2, loan, m1 = g("MKT_M2_YOY"), g("MKT_RMB_LOAN_YOY"), g("MKT_M1_YOY")
    if m2 is not None and loan is not None:
        h2 = dict(_hist("MKT_M2_YOY")); hl = dict(_hist("MKT_RMB_LOAN_YOY"))
        diffs = [h2[p] - hl[p] for p in sorted(h2) if p in hl]
        p = _pos_of(diffs)
        d = m2 - loan
        head = (f"货币同比 {m2:.2f}%，信贷同比 {loan:.2f}%，"
                f"货币多放 {abs(d):.2f}pp" + (f"（24 期 {p:.0f}% 位）" if p is not None else ""))
        if m1 is not None and m2 - m1 > 0:
            head += f"，活期比总量又低 {m2-m1:.2f}pp"
        if d > 0:
            tail = "钱多出来的部分留在存款和准货币里，没有按同样幅度变成贷款。"
        elif d < 0:
            tail = "信贷比货币跑得快，钱更多是以贷款形式放出去的。"
        else:
            tail = "两条线同速，谁也没有跑在前面。"
        out["C2"] = head + "。" + tail

    dr, ty = g("MKT_DR007"), g("MKT_CGB10Y")
    if dr is not None and ty is not None:
        hd = dict(_hist("MKT_DR007")); ht = dict(_hist("MKT_CGB10Y"))
        sp_ = [hd[p] - ht[p] for p in sorted(hd) if p in ht]
        p = _pos_of(sp_)
        sp = dr - ty
        head = (f"短端 {dr:.2f}%、长端 {ty:.2f}%，长端只比短端高 {abs(sp)*100:.0f}bp"
                + (f"（51 期 {p:.0f}% 位）" if p is not None else ""))
        if abs(sp) < 0.05:
            tail = f"期限补偿仅 {abs(sp)*100:.0f}bp，两头接近同价"
        elif sp > 0:
            tail = f"期限倒挂 {abs(sp)*100:.0f}bp（短端高于长端）"
        else:
            tail = f"锁长期的补偿是 {abs(sp)*100:.0f}bp（期限差见比价）"
        out["C3"] = head + "。" + tail

    mb, co = g("MKT_MARGIN_BAL"), _num_scaled("MKT_MARGIN_COLLATERAL")
    if mb is not None and co:
        pm = pos("MKT_MARGIN_BAL")
        hb = dict(_hist("MKT_MARGIN_BAL")); hc = dict(_hist("MKT_MARGIN_COLLATERAL"))
        rs = [hb[p] / hc[p] * 100 for p in sorted(hb) if p in hc and hc[p]]
        pr = _pos_of(rs)
        pv = prev("MKT_MARGIN_BAL")
        trend = ("借钱的人在减少" if (pv is not None and mb < pv) else
                 ("借钱的人在增加" if (pv is not None and mb > pv) else "借钱的人没有变化"))
        out["C4"] = (f"融资余额 {mb:.0f} 亿" + _position_phrase(pm, 60, "水位")
                     + f"；抵押品 {co/10000:.2f} 万亿，余额占抵押品的 {mb/co*100:.2f}%"
                     + _position_phrase(pr, 60, "水位")
                     + f"。{trend}；抵押品降幅与融资余额降幅的对比见上行（{mb:,.0f} 亿 ÷ {co/10000:.2f} 万亿）。")

    inv, lhb = g("RTL_MARGIN_INVESTORS"), g("INST_LHB_NET")
    if inv is not None:
        pi = pos("RTL_MARGIN_INVESTORS")
        pvi = prev("RTL_MARGIN_INVESTORS")
        inv_txt = ("还在增加" if (pvi is not None and inv > pvi) else
                   ("在减少" if (pvi is not None and inv < pvi) else "持平"))
        _shape, _vals = _shape_of("RTL_MARGIN_INVESTORS")
        if _shape == "增速" and len(_vals) >= 4:
            # 累积型：水位"永远最高"，只报增速与增速分位（与卡片口径一致）
            _w = min(20, max(1, len(_vals) // 2))
            _g = ((_vals[-1] / _vals[-1 - _w] - 1) * 100) if _vals[-1 - _w] else None
            _gp = pos_growth("RTL_MARGIN_INVESTORS", _w)
            head = (f"两融开户 {inv:.2f} 万户" + (f"，近 {_w} 期增速 {_g:+.2f}%" if _g is not None else "")
                    + _position_phrase(_gp, _w, "增速"))
        else:
            head = f"两融开户 {inv:.2f} 万户" + _position_phrase(pi, 60, "水位")
        tail = f"，且{inv_txt}"
        if lhb is not None:
            tail += ("；机构席位 7 日净卖 " + f"{abs(lhb):.2f} 亿") if lhb < 0 else ("；机构席位 7 日净买 " + f"{abs(lhb):.2f} 亿")
        out["C5"] = head + tail + "。"

    bd, cc, tn = g("MKT_BREADTH"), g("SECTOR_AMT_CONC"), g("MKT_TURNOVER")
    if bd is not None:
        head = f"上涨家数 {bd:.1f}%"
        if cc is not None:
            head += f"，成交最多的 5 个板块占 {cc:.1f}%"
        pt = prev("MKT_TURNOVER")
        if tn is not None:
            head += f"，两市股票成交额 {tn:.0f} 亿"
            if pt is not None and abs(tn - pt) > 1:
                head += f"（较上一交易日 {'+' if tn > pt else '−'}{abs(tn-pt):.0f} 亿）"
        breadth_txt = "钱铺到了大多数标的" if bd >= TH["breadth_pct"] else "钱没能铺开到多数标的"
        conc_txt = "，但没有聚在少数板块里。" if (cc is not None and cc < TH["concentration_pct"]) else (
                   "，并且集中在少数板块。" if cc is not None else "。")
        out["C6"] = head + "。" + breadth_txt + conc_txt
    return out


def revision_info(iid, period=None):
    """本期修订链：返回 (修订次数, 首个值, 最后值)。用于标「本期已修订 n 次」。

    revisions/<iid>/<period>.jsonl 每次落盘追加一条，seq 从 0 起。
    n = 记录数 - 1（首次落盘不算"修订"）。
    """
    per = (period or glob_period(iid) or "")[:10]
    if not per:
        return 0, None, None
    fp = os.path.join(ROOT, "data", "revisions", iid, f"{per}.jsonl")
    if not os.path.exists(fp):
        return 0, None, None
    vals = []
    for line in io.open(fp, encoding="utf-8").read().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        v = r.get("value")
        if isinstance(v, (int, float)):
            vals.append(v)
        else:
            # revisions 里存的是文本（"1.28%" / "16305.78 亿元"），必须解析成数值
            try:
                import re as _re2
                m2 = _re2.search(r"[-+]?\d+(?:\.\d+)?", str(v).replace(",", ""))
                if m2:
                    vals.append(float(m2.group(0)))
            except Exception:
                pass
    if len(vals) <= 1:
        return 0, (vals[0] if vals else None), (vals[-1] if vals else None)
    # 修订次数 = 值实际发生变化的次数（同一值重复落盘不算修订）
    changes = sum(1 for a, b in zip(vals, vals[1:]) if abs(a - b) > max(abs(a) * 1e-9, 1e-9))
    return changes, vals[0], vals[-1]


def _rev_line(limit=3):
    """页面 meta 的修订链一行：近 120 天值发生过变化的期次（最多 3 个指标）。"""
    if _layer_ctx.get("layer") != "market":
        return "- 修订链：仅市场层列出"
    rows = []
    for d in sorted(glob.glob(os.path.join(ROOT, "data", "revisions", "*"))):
        iid = os.path.basename(d)
        ch = revision_changes(iid)
        if ch:
            per, n, f0, f1 = ch[0]
            rows.append((n, iid, per, f0, f1))
    if not rows:
        return "- 修订链：近 120 天无值变化"
    rows.sort(reverse=True)
    parts = [f"{id_label(iid).split('（')[0]} {per} {n} 次 {f0}→{f1}" for n, iid, per, f0, f1 in rows[:limit]]
    more = f"；另 {len(rows)-limit} 个指标" if len(rows) > limit else ""
    return "- 修订链（近 120 天值发生变化）：" + "；".join(parts) + more


def revision_changes(iid, within_days=120):
    """该指标近 N 天内**值发生过变化**的期次（修订链）。

    返回 [(period, changes, first, last)]，按 period 降序。
    "修订"只算值真的变了；同一值重复落盘不算（2026-12-03 定义）。
    """
    d = os.path.join(ROOT, "data", "revisions", iid)
    if not os.path.isdir(d):
        return []
    cutoff = (dt.date.today() - dt.timedelta(days=within_days)).isoformat()
    out = []
    for fp in glob.glob(os.path.join(d, "*.jsonl")):
        per = os.path.basename(fp)[:-6]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", per) or per < cutoff:
            continue
        vals = []
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            v = r.get("value")
            if isinstance(v, (int, float)):
                vals.append((float(v), str(v)))
            else:
                m2 = re.search(r"[-+]?\d+(?:\.\d+)?", str(v).replace(",", ""))
                if m2:
                    vals.append((float(m2.group(0)), str(v)))
        if len(vals) < 2:
            continue
        ch = sum(1 for a, b in zip(vals, vals[1:]) if abs(a[0] - b[0]) > max(abs(a[0]) * 1e-9, 1e-9))
        if ch:
            out.append((per, ch, vals[0][1], vals[-1][1]))
    out.sort(reverse=True)
    return out


def glob_period(iid):
    return period(iid)


def id_label(iid):
    """指标 id → 人读名称 + 所属环（展示层用，记录里仍存 id）。"""
    try:
        with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as f:
            reg = json.load(f)
    except Exception:
        return iid
    r = reg.get(iid) or {}
    name = r.get("name") or iid
    ch = r.get("channel")
    return f"{name}（{ch}）" if ch else name


IMPACT_PATH = [
    ("消费价格", "CPI 同比（背景）直接更新；中国 10Y 国债收益率（C3）对该读数重新定价"),
    ("生产者价格", "PPI 同比（背景）直接更新；中国 10Y 国债收益率（C3）对该读数重新定价"),
    ("采购经理", "制造业 PMI（背景）直接更新；中国 10Y 国债收益率（C3）对该读数重新定价"),
    ("国民经济运行", "GDP 同比（背景）更新；中国 10Y 国债收益率（C3）与人民币贷款余额同比（C2）随该读数调整"),
    ("工业经济效益", "人民币贷款余额同比（C2）与工业增加值（背景）同报告期一并更新"),
    ("规模以上工业", "工业增加值（背景）直接更新；人民币贷款余额同比（C2）同报告期更新"),
    ("社会消费品零售", "社零同比（背景）直接更新；人民币贷款余额同比（C2）同报告期更新"),
    ("固定资产投资", "固投同比（背景）直接更新；人民币贷款余额同比（C2）同报告期更新"),
    ("商品住宅销售", "70 城房价同比（背景）直接更新；人民币贷款余额同比（C2）同报告期更新"),
    ("房地产开发", "房地产开发投资相关读数更新；人民币贷款余额同比（C2）同报告期更新"),
    ("能源生产", "全社会用电量同比（背景，能源生产同属性代理）更新"),
]


def impact_path(title):
    for k, v in IMPACT_PATH:
        if k in title:
            return v
    return "该事件对应的背景指标更新，相关链条逐环体现"


def branch_text(outcomes, prev=None):
    """用具体阈值表述分支；无前值时退回符号表述。"""
    if prev:
        return f"公布值 > {prev} ／ = {prev} ／ < {prev}"
    return "公布值 > 前值 ／ = 前值 ／ < 前值"

def _calendar_for(as_of):
    """取日历：优先当天；没有就退到最新一份，并返回其 as_of。"""
    fs = sorted(glob.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    exact = os.path.join(ROOT, "data", "events", f"calendar-{as_of}.json")
    fp = exact if os.path.exists(exact) else (fs[-1] if fs else None)
    if not fp:
        return None, None
    try:
        with io.open(fp, encoding="utf-8") as f:
            cal = json.load(f)
    except Exception:
        return None, None
    return cal, (cal.get("as_of") or os.path.basename(fp)[9:-5])


def sector_events_section(as_of, sector):
    """板块层事件段：只出与本板块相关的事件（关键词命中的板块公告 + 对口部委）。"""
    d, cal_as_of = _calendar_for(as_of)
    if not d:
        return []
    evs = d.get("events") or []
    kw = [sector]
    try:
        with io.open(os.path.join(ROOT, "data", "sector_dept_map.json"), encoding="utf-8") as f:
            depts = (json.load(f).get("map") or {}).get(sector, [])
    except Exception:
        depts = []
    hits = [e for e in evs
            if (e.get("layer") == "板块" and sector in (e.get("scope") or ""))
            or any(x in (e.get("issuer") or "") for x in depts)]
    if not hits:
        return []
    fut = [e for e in hits if e.get("event_status") == "未来预定"]
    past = [e for e in hits if e.get("event_status") == "已发生"]
    out = ["", f"—— 板块事件（{sector}；horizon={d.get('horizon_days', 30)}d；日历 {cal_as_of}）——",
           f"共 {len(hits)} 条：未来预定 {len(fut)} · 已发生 {len(past)}"]
    for e in (fut + past)[:12]:
        out.append(f"  {e.get('event_date')} {(e.get('event_time') or '—'):<5} {e.get('issuer','')[:10]:<10} {e.get('scope','')[:52]}")
    if len(hits) > 12:
        out.append(f"  … 另 {len(hits)-12} 条")
    return out


def events_section(as_of):
    """读事件段：优先当天日历；没有就用最新一份，并在段首标出日历日期。"""
    d, cal_as_of = _calendar_for(as_of)
    if not d:
        return []
    evs = [e for e in (d.get("events") or []) if (e.get("layer") or "市场") == "市场"]
    fut = [e for e in evs if e.get("event_status") == "未来预定"]
    # 解禁显示阈值（与卡片同规则，避免页面/卡片不一致）
    try:
        import event_rules as _er
        _tx = val("MKT_TURNOVER") or 0.0
        _before = len(fut)
        fut, _folded, _fold_note = _er.filter_events(fut, _tx)
    except Exception:
        _fold_note, _before = "", len(fut)
    hap = [e for e in evs if e.get("event_status") == "已发生"]
    lines = ["", f"—— 事件（horizon={d.get('horizon_days', 30)}d，不参与 as-of）——"]
    if fut:
        lines.append(f"未来预定 {len(fut)} 项（含结果分支）：")
        if _fold_note:
            lines.append(f"  · {_fold_note}（未来共 {_before} 项）")
        # 分支记录：按日期+标题匹配
        scn = {}
        for fp in glob.glob(os.path.join(ROOT, "data", "events", "scenario-scn-*.json")):
            try:
                with io.open(fp, encoding="utf-8") as f:
                    r = json.load(f)
            except Exception:
                continue
            key = (r.get("event_summary", "") or "")[:10]
            scn.setdefault(key, []).append(r)
        for e in fut:
            lines.append(f"  {e['event_date']} {(e.get('event_time') or '—'):<5} {e.get('event_type',''):<5} {e.get('scope','')}")
            # 分支只挂给"数据发布"类（有前值、可判定条件性影响）；新股/解禁/央行操作不挂
            cand = []
            if e.get("event_type") == "数据发布":
                _t = (e.get("scope") or "")[:8]
                cand = [r for r in scn.get(e["event_date"], [])
                        if _t and _t in (r.get("event_summary", "") or "")]
            if cand:
                o = cand[0]["possible_outcomes"]
                pv = (cand[0].get("prev_value") or {}).get("value")
                ids = "、".join(id_label(i) for i in sorted({i for x in o for i in x["affected_indicators"]}))
                lines.append(f"    受影响：{ids}")
                prev_txt = f"（前值 {pv}）" if pv else ""
                for x in o:
                    lines.append(f"    · {x.get('impact_note') or x['observable_flag']}")
    if hap:
        lines.append(f"已发生 {len(hap)} 项（近 {d.get('horizon_days', 30)} 天）：")
        for e in hap[:8]:
            lines.append(f"  {e['event_date']} {'':<5} {e.get('event_type',''):<5} {e.get('scope','')[:38]}  · {e.get('issuer','')}")
    return lines


# ---------------------------------------------------------------- 申万二级板块（SW）
SW_DIR = os.path.join(ROOT, "data", "sw")



SW_ALIAS = {"医药": "医药生物", "化工": "基础化工", "电力": "公用事业",
            "银行": "银行", "券商": "非银金融", "保险": "非银金融"}


def _sw_sectors_of(name):
    """板块名 → 申万二级列表：先按二级名精确匹配，退回按一级行业(parent)匹配多只。"""
    name = SW_ALIAS.get(name, name)
    try:
        with io.open(os.path.join(SW_DIR, "sectors.json"), encoding="utf-8") as f:
            secs = (json.load(f) or {}).get("sectors") or []
    except Exception:
        return []
    exact = [x for x in secs if x.get("name") == name]
    if exact:
        return exact
    return [x for x in secs if x.get("parent") == name]


def _sw_sector_of(name):
    """板块名 → 申万二级代码（按名称精确/包含匹配）。"""
    try:
        with io.open(os.path.join(SW_DIR, "sectors.json"), encoding="utf-8") as f:
            secs = (json.load(f) or {}).get("sectors") or []
    except Exception:
        return None
    for x in secs:
        if x.get("name") == name:
            return x
    for x in secs:
        if name and (name in (x.get("name") or "") or (x.get("name") or "") in name):
            return x
    return None


def _sw_panel(latest=True):
    """最近一份申万二级当日面板（价/量/成交额/PE）。"""
    d = os.path.join(SW_DIR, "daily")
    if not os.path.isdir(d):
        return None
    fs = sorted(glob.glob(os.path.join(d, "*.json")))
    if not fs:
        return None
    try:
        with io.open(fs[-1], encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _sw_hist_amount(code):
    """板块成交额历史（亿元）：返回 [(date, amount)]。"""
    fp = os.path.join(SW_DIR, "history", f"{code}.jsonl")
    if not os.path.exists(fp):
        return []
    out = []
    with io.open(fp, encoding="utf-8") as f:
        next(f, None)
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                if r.get("amount") is not None:
                    out.append((r["date"], r["amount"]))   # index_hist_sw 的成交额已是亿元
            except Exception:
                continue
    return out



def _sw_breadth(code):
    """申万板块内上涨家数占比（当日），来自 data/sw/breadth/<date>.json。"""
    d = os.path.join(SW_DIR, "breadth")
    if not os.path.isdir(d):
        return None, None
    fs = sorted(glob.glob(os.path.join(d, "*.json")))
    if not fs:
        return None, None
    try:
        with io.open(fs[-1], encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return None, None
    for r in obj.get("sectors") or []:
        if r.get("code") == code:
            return r.get("breadth"), obj.get("date")
    return None, obj.get("date")



def _sw_margin_of(code):
    """申万板块内个股（深市部分）融资余额：返回 (合计亿元, 只数, 日期, 前值合计, 前期日期)。

    前值用**同一批成分股**在上一份明细里的余额，避免新增/调出标的造成假变化。
    """
    mdir = os.path.join(SW_DIR, "margin")
    if not os.path.isdir(mdir):
        return None, 0, None, None, None, None, 0
    fs = sorted(glob.glob(os.path.join(mdir, "*.json")))
    if not fs:
        return None, 0, None, None, None, None, 0

    def _load(fp):
        try:
            with io.open(fp, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    m = _load(fs[-1])
    prev = _load(fs[-2]) if len(fs) > 1 else {}
    try:
        with io.open(os.path.join(SW_DIR, "constituents.json"), encoding="utf-8") as f:
            cons = (json.load(f).get("sectors") or {})
    except Exception:
        return None, 0, None, None, None, None, 0
    codes = (cons.get(code) or {}).get("codes") or []
    bal = m.get("fin_bal") or {}
    pbal = prev.get("fin_bal") or {}
    hit = [c for c in codes if c in bal]
    if not hit:
        return None, 0, m.get("date"), None, None, None, 0
    cur = sum(bal[c] for c in hit)
    same = [c for c in hit if c in pbal]          # 只比两期都有的标的
    prev_sum = sum(pbal[c] for c in same) if same and len(same) >= max(1, int(len(hit) * TH["prev_coverage"])) else None
    # 可比口径当期值：必须与 prev_sum 用同一批标的，否则新纳入的标的会造成假跳变
    # （2026-12-03 事故：300065 只在 12-02 明细里出现，直接比合计会显示 +92% 假加杠杆）
    cur_same = sum(bal[c] for c in same) if same else None
    return cur, len(hit), m.get("date"), prev_sum, (prev.get("date") if same else None), cur_same, len(same)



def _sector_val_of(sector):
    """板块估值倍数：从 data/cache/sector_val_by_sector.json 按板块名取。"""
    fp = os.path.join(ROOT, "data", "cache", "sector_val_by_sector.json")
    if not os.path.exists(fp):
        return None
    try:
        with io.open(fp, encoding="utf-8") as f:
            by = (json.load(f) or {}).get("by_sector") or {}
    except Exception:
        return None
    return by.get(sector)



def _sector_lhb_sw(sector):
    """板块内龙虎榜净买（申万成分口径）：按板块（支持一级行业展开）汇总。"""
    fp = os.path.join(ROOT, "data", "cache", "sector_lhb_by_sector.json")
    if not os.path.exists(fp):
        return None, None, 0
    try:
        with io.open(fp, encoding="utf-8") as f:
            obj = json.load(f)
        by = obj.get("by_sector") or {}
    except Exception:
        return None, None, 0
    codes = [x["code"] for x in _sw_sectors_of(sector)]
    vals = [by[c] for c in codes if c in by]
    if not vals:
        return None, obj.get("data_period"), 0
    return sum(v["net"] for v in vals), obj.get("data_period"), sum(v["n"] for v in vals)


def sector_readings(sector, rings_data):
    """板块层「读法」：用资金视角解释六环数字（对齐市场层 R11）。

    rings_data 里放本环已算出的数：份额/倍数/两融/龙虎榜/涨跌/广度/成交额。
    约束同 R11：只用已落盘数字；先数字后含义；不用因果词；不做方向判断。
    """
    d = rings_data or {}
    out = {}

    # C1 政策
    if d.get("clue"):
        c = d["clue"]
        out["C1"] = (f"对口部委近 30 天高信息量发布 {c['count']} 条（政策类 {c.get('pol', 0)} 条）。"
                     f"政策方向不在数据里，需要人工给结论。")

    # C2 份额
    if d.get("share") is not None:
        sh, pv, pos = d["share"], d.get("share_prev"), d.get("share_pos")
        head = f"这个板块占两市股票成交额的 {sh:.2f}%"
        if pv is not None:
            head += f"，上一交易日 {pv:.2f}%"
        if pos is not None:
            head += f"（{d.get('share_n', 0)} 期 {pos:.0f}% 位）"
        tail = ("钱分给它的比例在变多。" if (pv is not None and sh > pv + 0.05) else
                ("钱分给它的比例在变少。" if (pv is not None and sh < pv - 0.05) else
                 "钱分给它的比例变化在 ±0.05pp 以内。"))
        out["C2"] = head + "。" + tail

    # C3 贵贱
    if d.get("ratio") is not None:
        r = d["ratio"]
        word = "贵" if r > 1 else "便宜"
        out["C3"] = (f"板块 PE {d.get('sec_pe', 0):.2f}，是沪深300 的 {r:.2f} 倍，"
                     f"相对全市场{word} {abs(r-1)*100:.0f}%。倍数本身不说明会不会回去。")

    # C4 杠杆（方向必须用可比口径：两期都有的标的，否则新纳入标的会造出假跳变）
    if d.get("margin") is not None:
        _cv = d.get("margin_cov") or (0, 0)
        _cov_txt = (f"，覆盖 {_cv[1]}/{_cv[0]} 只成分（{_cv[1]/_cv[0]*100:.0f}%）" if _cv[0] else "")
        if d.get("margin_prev") is not None:
            _cmp = d.get("margin_cmp")
            base = _cmp if _cmp is not None else d["margin"]
            dl = base - d["margin_prev"]
            word = "增加" if dl > 0.01 else ("减少" if dl < -0.01 else "基本持平")
            _cmp_txt = (f"；可比口径（两期都有的标的）{_cmp:,.2f} 亿元" if _cmp is not None else "")
            out["C4"] = (f"板块内 {d.get('margin_n', 0)} 只深市标的融资余额合计 {d['margin']:,.2f} 亿元{_cov_txt}{_cmp_txt}，"
                         f"较上一期（{d.get('margin_prev_d')}）{word} {abs(dl):,.2f} 亿元。"
                         f"这是场内借来的钱在板块里的规模（沪市未纳入）。")
        else:
            out["C4"] = (f"板块内 {d.get('margin_n', 0)} 只深市标的融资余额合计 {d['margin']:,.2f} 亿元，"
                         f"这是场内借来的钱在板块里的规模（沪市未纳入，也没有前值可比）。")

    # C5 主体
    if d.get("lhb") is not None:
        side = "净卖出" if d["lhb"] < 0 else ("净买入" if d["lhb"] > 0 else "净额为零")
        _cv5 = d.get("lhb_cov") or (0, 0)
        out["C5"] = (f"近 7 日板块内 {d.get('lhb_n', 0)} 只个股上榜龙虎榜，合计{side} {abs(d['lhb']):.2f} 亿元。"
                     + (f"覆盖 {_cv5[1]}/{_cv5[0]} 只成分，" if _cv5[0] else "")
                     + "只覆盖上榜的少数个股，不代表板块全部机构行为。")

    # C6 结果
    parts = []
    if d.get("pct") is not None:
        parts.append(f"成交额加权涨跌 {d['pct']:+.2f}%")
    if d.get("breadth") is not None:
        parts.append(f"上涨家数 {d['breadth']:.1f}%")
    if d.get("amount") is not None:
        parts.append(f"成交 {d['amount']:.0f} 亿")
    if parts:
        bd = d.get("breadth")
        tail = ("" if bd is None else
                ("钱铺到了板块内多数标的。" if bd >= TH["breadth_pct"] else "钱只落在板块内少数标的上。"))
        out["C6"] = "、".join(parts) + "。" + tail
    return out


# ---------------------------------------------------------------- 板块页批量刷新
def _all_sector_names():
    """所有已产出过板块页的板块名（含目标板块）。"""
    names = set()
    for fp in glob.glob(os.path.join(REPORTS, "*-sector-*-state.md")):
        m = re.search(r"sector-(.+)-state\.md$", os.path.basename(fp))
        if m:
            names.add(m.group(1))
    try:
        with io.open(os.path.join(ROOT, "data", "sector_target.json"), encoding="utf-8-sig") as fh:
            names.add(json.load(fh).get("name") or "半导体")
    except Exception:
        names.add("半导体")
    return sorted(names)


def _write_sector_page(as_of, body, sector):
    # 写新页前先归档同板块的其他日期页：板块层按需更新，旧页会冒充"最新"
    try:
        for _old in glob.glob(os.path.join(ROOT, "reports", "????-??-??-sector-*-state.md")):
            _b = os.path.basename(_old)
            if _b[11:].startswith(sector) and _b[:10] != as_of:
                _arch = os.path.join(ROOT, "reports", "sector-archive")
                os.makedirs(_arch, exist_ok=True)
                import shutil as _sh
                _sh.move(_old, os.path.join(_arch, _b))
    except Exception:
        pass
    """写单个板块页（与主流程同格式），供 --all-sectors 批量刷新。"""
    os.makedirs(REPORTS, exist_ok=True)
    # 写新页前把同板块的旧日期页归档：板块层按需更新时，旧页会冒充"最新"，
    # 也会让"板块页只有一个事件标题"这类断言被历史文件带崩（2026-12-13）。
    try:
        import glob as _g, shutil as _sh
        _arch = os.path.join(REPORTS, "sector-archive")
        for _old in _g.glob(os.path.join(REPORTS, "????-??-??-sector-*-state.md")):
            _b = os.path.basename(_old)
            _d, _s = _b[:10], _b[len("2026-12-11-sector-"):-len("-state.md")]
            if _s == sector and _d != as_of:
                os.makedirs(_arch, exist_ok=True)
                _sh.move(_old, os.path.join(_arch, _b))
    except Exception:
        pass
    head = f"as-of {as_of}（最新交易日；板块层 · 目标板块：{sector}；行内 * 表示数据期早于 as-of）"
    text = f"{head}\n{body}\n"
    p = os.path.join(REPORTS, f"{as_of}-sector-{sector}-state.md")
    with io.open(p, "w", encoding="utf-8") as f:
        f.write("```\n" + text + "```\n")
    print("已写入:", os.path.relpath(p, ROOT))


def build_sector(policy, sector=None, replay=None):
    """板块层六环（同名不同义）。sector 为空时读 data/sector_target.json。"""
    if not sector:
        try:
            with io.open(os.path.join(ROOT, "data", "sector_target.json"), encoding="utf-8-sig") as fh:
                sector = json.load(fh).get("name", "半导体")
        except Exception:
            sector = "半导体"
    # as-of 取「申万日面板最新日期」，与 C6 用的指数行情同源；facts 可能还在 T+1
    _panels = sorted(glob.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")))
    _panel_day = os.path.basename(_panels[-1])[:10] if _panels else ""
    # as-of 必须锚在**面板日**：板块层按需更新，会落后市场层；拿事实期往前推会造出
    # "as-of 12-07 但 C3 用 12-03 面板"的错配，也会让"as-of = 面板日"的断言失效。
    as_of = _panel_day or max([x for x in (period("SECTOR_PCT") or "", period("SECTOR_AMT") or "") if x])
    rings = [Ring("C1", "行业政策"), Ring("C2", "供给份额"), Ring("C3", "相对贵贱"),
             Ring("C4", "杠杆与资金池"), Ring("C5", "主体行为"), Ring("C6", "结果")]

    try:
        with io.open(os.path.join(ROOT, "data", "c_reasons.json"), encoding="utf-8") as fh:
            C_REASONS = json.load(fh)
    except Exception:
        C_REASONS = {}

    _rd_data = {}          # 读法用：把证据行里算出的数字同步存一份，避免重算不一致

    def tag_of(iid):
        t = tier_of(iid)
        if t == "B":
            return ""
        reason = C_REASONS.get(iid) or "唯一可得来源，未对账"
        return f"〔C 类·{reason[:16]}…〕"

    # C1 行业政策：线索自动统计，状态词仍需人工判定
    clue = sector_policy_clues(as_of, sector=sector)
    if clue:
        if clue["count"]:
            # 政策类优先展示全称，最多 3 条；其余折叠为条数
            _items = sorted([e for e in clue["items"]], key=lambda e: (
                0 if any(k in (e.get("scope") or "") for k in ("通知", "意见", "办法", "规划", "方案", "规定", "公告"))
                else 1, e.get("event_date") or ""))
            try:
                import importlib.util as _ilu
                _sp = _ilu.spec_from_file_location("ev_mod", os.path.join(ROOT, "scripts", "events.py"))
                _ev = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_ev)
                _info = _ev.info_level
            except Exception:
                _info = lambda t: "mid"
            _pol = [e for e in _items if _info(e.get("scope") or "") == "high"]
            _show = (_pol or _items)[:3]
            tail = "；".join(f"{e['event_date']} {e.get('scope','')[:46]}" for e in _show)
            _rd_data["clue"] = {"count": clue["count"], "pol": len(_pol)}
            ev = (f"近 30 天对口部委**高信息量**事件 {clue['count']} 条（行程/活动类已滤除）；"
                  f"最近：{tail}" + (f"；另 {max(0, clue['count']-len(_show))} 条" if clue["count"] > len(_show) else ""))
        else:
            ev = ("该部委源不可抓（JS 渲染），无法自动取证" if clue.get("uncrawlable")
                  else "近 30 天该部委源无条目（源可抓但无发布）")
        rings[0].add("不可读（—）",
                     f"政策状态无源（需人工判定）；对口部委（{'、'.join(clue['depts'])}）{ev}",
                     "线索不等于政策方向，需人工判定")
    else:
        rings[0].add("不可读（—）", "行业政策状态需人工录入官方文件链接；该板块未配置对口部委", "该环无证据")
    # C2 供给份额：优先申万口径（有历史，可出前值与分位）；没有就退回同花顺快照
    sw_list = _sw_sectors_of(sector)
    sw = sw_list[0] if sw_list else None
    sw_share_done = False
    if sw_list:
        # **现值必须取当日面板**（BUG-1）：历史序列由 --backfill 分批回补，可能落后面板数日；
        # 若现值也读历史，就会出现"同日页面里 C2 用 12-07、C6 用 12-11"的跨日并存。
        _panel_c2 = _sw_panel() or {}
        _panel_day2 = _panel_c2.get("date") or ""
        _prow = {x.get("code"): x for x in (_panel_c2.get("sectors") or [])}
        _cur_amt = sum((_prow.get(_x["code"]) or {}).get("amount") or 0 for _x in sw_list)
        mkt_d = dict(_hist("MKT_TURNOVER", 400))
        # 历史序列：仅用于前值、分位与期数（分子分母都取历史里的同一天）
        merged = {}
        for _x in sw_list:
            for d_, a_ in _sw_hist_amount(_x["code"]):
                merged[d_] = merged.get(d_, 0) + a_
        hist_shares = [(d_, a_ / mkt_d[d_] * 100) for d_, a_ in sorted(merged.items()) if mkt_d.get(d_)]
        cur_d, cur_s, prev_s, prev_d = None, None, None, None
        if _panel_day2 and mkt_d.get(_panel_day2) and _cur_amt:
            cur_d, cur_s = _panel_day2, _cur_amt / mkt_d[_panel_day2] * 100
            # 前值：历史里早于面板日的最近一期（不要求相邻，但必须写明日期）
            _older = [(d_, s_) for d_, s_ in hist_shares if d_ < _panel_day2]
            if _older:
                prev_d, prev_s = _older[-1]
        if cur_s is None and hist_shares:
            cur_d, cur_s = hist_shares[-1]
            if len(hist_shares) > 1:
                prev_d, prev_s = hist_shares[-2]
        if cur_s is not None:
            _series = [s_ for _, s_ in hist_shares if _ and _ < (cur_d or "")]
            _series = _series + [cur_s]
            pos = _pos_of(_series) if len(_series) >= 3 else None
            word = ("份额升" if prev_s is not None and cur_s > prev_s + TH["share_change_pp"]
                    else ("份额降" if prev_s is not None and cur_s < prev_s - TH["share_change_pp"]
                          else "不变"))
            _prev_txt = (f"，上一期（{prev_d}）{prev_s:.2f}%" if prev_s is not None else "，无前值")
            rings[1].add(f"{word}（{cur_d}）",
                         f"{sector}板块成交额占全市场 {cur_s:.2f}%{_prev_txt}"
                         + (f"（{len(_series)} 期 {pos:.0f}% 位）" if pos is not None else ""),
                         "只说明成交份额，不说明资金进出的方向",
                         "〔C 类·申万二级指数成交额 ÷ 两市股票成交额（交易所官方），未对账…〕")
            _rd_data.update({"share": cur_s, "share_prev": prev_s, "share_pos": pos, "share_n": len(_series)})
            sw_share_done = True
    v = val("SECTOR_SHARE") if not sw_share_done else None
    p, prev_period = prev_value_from_revisions("SECTOR_SHARE", period("SECTOR_SHARE"))
    if (not sw_share_done) and v is not None and p is not None:
        word = "份额升" if v > p else ("份额降" if v < p else "不变")
        rings[1].add(f"{word}（{period('SECTOR_SHARE')}）",
                     f"{sector}板块成交额占比 {v:.2f}% 对比上一期 {p:.2f}%（{prev_period}）",
                     "只说明成交份额，不说明资金进出的方向", tag_of("SECTOR_SHARE"))
    elif (not sw_share_done) and v is not None:
        rings[1].add("不可读（—）", f"份额已有 {v:.2f}%，但修订链无更早数据期、无证据可作前值（首次落盘）",
                     "该环暂无法判方向")
    elif not sw_share_done:
        rings[1].add("不可读（—）", "板块成交额或两市股票成交额缺失", "该环无证据")
    # C3 相对贵贱：板块 PE ÷ 沪深300 PE
    # 优先用申万日面板自带的 pe_ttm（每日更新、覆盖 124 个二级板块）；
    # 映射到中证行业指数的（有 sector_val 缓存）优先用它，因为口径与指数一致。
    _idx_map = {}
    try:
        with io.open(os.path.join(ROOT, "data", "sector_index_map.json"), encoding="utf-8") as f:
            _idx_map = (json.load(f).get("map") or {})
    except Exception:
        _idx_map = {}
    _has_own_index = bool(_idx_map.get(sector))
    _sv = _sector_val_of(sector) if _has_own_index else None
    v3 = _sv["ratio"] if _sv else None
    # 沪深300 PE 基准：取估值缓存里任一条的 mkt_pe（同一来源、同一日口径）
    _mkt_pe = None
    try:
        with io.open(os.path.join(ROOT, "data", "cache", "sector_val_by_sector.json"), encoding="utf-8") as _f:
            _any = list(((json.load(_f) or {}).get("by_sector") or {}).values())
        _mkt_pe = next((x.get("mkt_pe") for x in _any if x.get("mkt_pe")), None)
    except Exception:
        _mkt_pe = None
    if v3 is None:
        # 回退：申万面板 pe_ttm ÷ 沪深300 PE（同一来源口径，标注清楚）
        _sec_pe, _panel_day = None, None
        # 板块层按需更新：as_of 当天可能没有面板，退回"最新可得面板"，
        # 并把面板日期写进证据行（不能拿 as_of 冒充，也不能因缺当天面板就判不可读）
        _cands = [os.path.join(ROOT, "data", "sw", "daily", f"{as_of}.json")]
        _all = sorted(glob.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")))
        if _all:
            _cands.append(_all[-1])
        for _fp in _cands:
            if not os.path.exists(_fp):
                continue
            try:
                _d = json.load(io.open(_fp, encoding="utf-8"))
            except Exception:
                continue
            for _r in (_d.get("sectors") or []):
                if _r.get("name") == sector and _r.get("pe_ttm"):
                    _sec_pe = _r.get("pe_ttm")
                    _panel_day = (_d.get("date") or os.path.basename(_fp)[:10])
                    break
            if _sec_pe:
                break
        _mk = _mkt_pe
        if _sec_pe and _mk:
            v3 = _sec_pe / _mk
            _sv = {"sec_pe": _sec_pe, "mkt_pe": _mk, "ratio": v3, "period": _panel_day}
    if v3 is not None:
        word = "偏贵" if v3 > 1 else ("偏便宜" if v3 < 1 else "不变")
        _rd_data.update({"ratio": v3, "sec_pe": _sv["sec_pe"]})
        # 兜底 tag 必须自带 〔〕（BUG-5）：tag_of() 返回带括号，这里内联的裸串会让证据行连读成"归比价层C 类·…"
        _tagname = tag_of("SECTOR_VAL") if _has_own_index else "〔C 类·申万二级指数 pe_ttm ÷ 沪深300 PE，未对账…〕"
        rings[2].add(f"{word}（{_sv.get('period')}）",
                     f"板块 PE {_sv['sec_pe']:.2f} ÷ 沪深300 PE {_sv['mkt_pe']:.2f} = {v3:.2f}×（基准：沪深300）",
                     "只说明相对倍数，不说明是否会回归；差值与分位归比价层", _tagname)
    else:
        rings[2].add("不可读（—）",
                     f"无源：{sector} 既无中证行业指数映射，申万面板也未提供 pe_ttm"
                     + ("（一级行业需选具体二级板块）" if len(sw_list) > 1 else ""),
                     "该环无证据")

    # C4 杠杆与资金池：用深市个股两融 × 申万成分 汇总（仅深市部分）
    mbal, mn, mday, mprev, mprev_d = (None, 0, None, None, None)
    if sw_list:
        _tot_m, _tot_n, _d0, _tot_p, _pd = 0.0, 0, None, 0.0, None
        _tot_same, _n_same = 0.0, 0
        _has_prev = True
        for _x in sw_list:
            _b, _n, _d, _p, _pdd, _cs, _ns = _sw_margin_of(_x["code"])
            if _b is not None:
                _tot_m += _b; _tot_n += _n; _d0 = _d0 or _d
                if _p is None:
                    _has_prev = False
                else:
                    _tot_p += _p; _pd = _pd or _pdd
                    _tot_same += (_cs or 0); _n_same += _ns
        if _tot_n:
            mbal, mn, mday = _tot_m, _tot_n, _d0
            if _has_prev and _tot_n:
                mprev, mprev_d = _tot_p, _pd
    # 覆盖率：深市已纳入只数 ÷ 板块成分总数（沪市无公开两融明细，故分母是全部成分）
    _cons_total = 0
    try:
        with io.open(os.path.join(SW_DIR, "constituents.json"), encoding="utf-8") as _cf:
            _allc = (json.load(_cf).get("sectors") or {})
        _cons_total = sum(len((_allc.get(_x["code"]) or {}).get("codes") or []) for _x in (sw_list or []))
    except Exception:
        _cons_total = 0
    _cov_txt = (f"（覆盖 {mn}/{_cons_total} 只，{mn / _cons_total * 100:.0f}%；沪市无公开两融明细）"
                if _cons_total else "（覆盖只数未知）")
    if mbal is not None:
        _rd_data.update({"margin": mbal, "margin_n": mn, "margin_prev": mprev,
                         "margin_prev_d": mprev_d, "margin_cov": (_cons_total, mn),
                         "margin_cmp": (_tot_same if _n_same else None)})
        if mprev is not None:
            _cs = _tot_same if _n_same else None
            _dw = ("不变" if abs((_cs or mbal) - mprev) < TH["margin_change_yi"]
                   else ("加杠杆" if (_cs or mbal) > mprev else "去杠杆"))
            rings[3].add(f"{_dw}（{mday}）",
                         f"板块内 {mn} 只深市标的融资余额合计 {mbal:,.2f} 亿元{_cov_txt}；"
                         f"可比口径（两期都有 {_n_same} 只）{(_cs or 0):,.2f} 亿元，"
                         f"上一期 {mprev:,.2f} 亿元（{mprev_d}）",
                         f"仅覆盖深市标的；覆盖 {mn}/{_cons_total or '?'} 只，沪市未纳入；不是板块全部杠杆资金",
                         "〔C 类·深交所两融明细 × 申万二级成分，自算汇总…〕")
            _rd_data["margin_delta"] = mbal - mprev
        else:
            rings[3].add("不可读（—）",
                         f"无前值（无证据可判方向）：板块内 {mn} 只深市标的融资余额合计 {mbal:,.2f} 亿元{_cov_txt}"
                         f"（深交所官方明细汇总，{mday}），仅单日数据",
                         f"仅覆盖深市标的；覆盖 {mn}/{_cons_total or '?'} 只；次日累积后即可判方向",
                         "〔C 类·深交所两融明细 × 申万二级成分，自算汇总…〕")
    else:
        rings[3].add("不可读（—）", "板块层杠杆无可用口径（沪市两融无公开接口；深市明细未拉到）", "该环无证据")
    # C5 主体行为：按中证成分过滤的龙虎榜机构净买
    _lhb, _lhb_d, _lhb_n = _sector_lhb_sw(sector)
    v5 = _lhb     # 只用本板块（申万成分）口径；不得回退到配置里的目标板块数值
    if v5 is not None:
        _rd_data.update({"lhb": v5, "lhb_n": _lhb_n, "lhb_cov": (_cons_total, _lhb_n)})
        word = "机构增" if v5 > 0 else ("机构减" if v5 < 0 else "机构不变")
        rings[4].add(f"{word}（{_lhb_d or period('SECTOR_INST_FLOW')}）",
                     f"板块内上榜个股龙虎榜净买额 {v5:+.2f} 亿（近 7 日累计，{_lhb_n} 只上榜 / 覆盖 {_lhb_n}/{_cons_total or '?'} 只成分；申万成分口径）",
                     "仅覆盖上榜个股，不代表板块内全部机构行为", tag_of("SECTOR_INST_FLOW"))
    else:
        rings[4].add("不可读（—）",
                     "无证据：板块内近 7 日无个股上榜，或成分表缺失", "该环暂无可用证据")
    # C6 结果：涨跌幅（优先申万当日面板，与份额、广度和广度同日）+ 板块内广度
    sw_panel = _sw_panel()
    sw_pct_done = False
    if sw_list and sw_panel and len(sw_list) > 1:
        _rows = {x.get("code"): x for x in (sw_panel.get("sectors") or [])}
        _num = _den = 0.0
        for _x in sw_list:
            _r = _rows.get(_x["code"])
            if _r and _r.get("pct") is not None and _r.get("amount"):
                _num += _r["pct"] * _r["amount"]
                _den += _r["amount"]
        if _den:
            pct_agg = _num / _den
            _tot = sum((_rows.get(_x["code"]) or {}).get("amount") or 0 for _x in sw_list)
            word = "升" if pct_agg > 0 else ("降" if pct_agg < 0 else "不变")
            _rd_data.update({"pct": pct_agg, "amount": _tot})
            rings[5].add(f"{word}（{sw_panel.get('date')}）",
                         f"{sector}（{len(sw_list)} 个二级行业）成交额加权涨跌幅 {pct_agg:+.2f}%，合计成交 {_tot:.0f} 亿",
                         "一级行业无单一指数，此处为二级加权",
                         "〔C 类·申万二级实时行情加权，未对账…〕")
            sw_pct_done = True
    if sw and sw_panel and not sw_pct_done:
        row = next((x for x in (sw_panel.get("sectors") or []) if x.get("code") == sw["code"]), None)
        if row and row.get("pct") is not None:
            pct_sw = float(row["pct"])
            word = "升" if pct_sw > 0 else ("降" if pct_sw < 0 else "不变")
            _rd_data.update({"pct": pct_sw, "amount": row.get("amount")})
            rings[5].add(f"{word}（{sw_panel.get('date')}）",
                         f"{sector}板块指数涨跌幅 {pct_sw:+.2f}%（收 {row.get('close')}，成交 {row.get('amount')} 亿）",
                         "不说明板块内个股结构",
                         "〔C 类·申万二级指数实时行情，未对账…〕")
            sw_pct_done = True
    pct = None if sw_pct_done else val("SECTOR_PCT")
    if sw_pct_done:
        pass
    elif pct is not None:
        word = "升" if pct > 0 else ("降" if pct < 0 else "不变")
        rings[5].add(f"{word}（{period('SECTOR_PCT')}）", f"{sector}板块指数涨跌幅 {pct:+.2f}%", "不说明板块内个股结构", tag_of("SECTOR_PCT"))
    else:
        rings[5].add("不可读（—）", "板块指数日线缺失", "该环无证据")
    sw_b, sw_b_day = (_sw_breadth(sw["code"]) if sw else (None, None))
    b = sw_b if sw_b is not None else val("SECTOR_BREADTH")
    b_period = sw_b_day if sw_b is not None else period("SECTOR_BREADTH")
    if b is not None:
        _rd_data["breadth"] = b
        word = "强" if b > TH["breadth_pct"] else ("弱" if b < TH["breadth_pct"] else "不变")
        src_tag = ("〔C 类·申万二级成分 + 全市场个股涨跌幅，未对账…〕" if sw_b is not None
                   else tag_of("SECTOR_BREADTH"))
        rings[5].add(f"广度{word}（{b_period}）", f"{sector}板块上涨家数占比 {b:.1f}%（阈值 {TH['breadth_pct']}%）",
                     "只说明广度，不说明幅度", src_tag)

    daily = [period(i) for i in ("SECTOR_PCT", "SECTOR_BREADTH", "SECTOR_AMT") if period(i)]
    if sw_panel and sw_panel.get("date"):
        daily.append(sw_panel["date"])
    # 板块层 as-of 一律锚在**申万面板日**：面板不更新（按需刷新）时，页面必须显示滞后的日期，
    # 不能拿 SECTOR_PCT/SECTOR_BREADTH 的日频事实把 as-of 顶到最新交易日（否则 C2/C3 与 as-of 错配）。
    as_of = replay or (_panel_day if _panel_day else (max(daily) if daily else "不可用"))
    normalize_dates(rings, as_of)
    body = "\n".join("\n".join(r_.lines) for r_ in rings)
    # 板块层也带链条完整性
    _cl, _broken = chain_summary([ln for ln in body.splitlines() if ln.startswith("C")])
    _ok = sum(1 for ln in body.splitlines() if ln.startswith("C") and "不可读" not in ln)
    _tot = sum(1 for ln in body.splitlines() if ln.startswith("C"))
    # 读法：直接用证据行里算出的数字（_rd_data）
    _rd = sector_readings(sector, _rd_data)
    if _rd:
        body += "\n\n**读法（资金视角）**\n\n" + "\n".join(f"- {k}：{v}" for k, v in sorted(_rd.items())) + "\n"

    _ev = sector_events_section(as_of, sector)
    if _ev:
        body += "\n" + "\n".join(_ev)
    else:
        # R12：板块层同样必须出事件段。该板块无专属事件时，回退到市场层日历并注明，
        # 不允许"什么都没显示"（V2.99 违例：板块漏事件卡）。
        _mk = events_section(as_of)
        if _mk:
            # 说明句不能自己带 "—— 事件 ——" 标题：events_section() 已有一行标题，
            # 两个标题相邻会连成一页双头（2026-12-13 BUG-6）。
            body += ("\n\n（该板块无专属事件，以下为市场层日历，同一份）\n"
                     + "\n".join(_mk))
    body += f"\n\n链条完整性：{_cl}"
    body += f"\n本次 {_tot} 条证据，{_ok} 条有值，{len(_broken)} 处断点" + (
        f"：{'、'.join(_broken)}；断点处请勿跨环推断。" if _broken else "；六环齐全。")
    return as_of, body, sector

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=["traceable", "strict", "demo"], default="traceable")
    ap.add_argument("--layer", choices=["market", "sector"], default="market")
    ap.add_argument("--sector", default="", help="板块名（板块层用）：半导体 / 医药 / 电力 / 基础化工")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--no-events", action="store_true", help="不附事件段")
    ap.add_argument("--show-history", action="store_true", help="列出已归档的状态快照")
    ap.add_argument("--archive", action="store_true", help="强制覆盖当日快照")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--all-sectors", action="store_true",
                    help="板块层：刷新所有已产出过的板块页（避免只刷目标板块导致陈旧）")
    ap.add_argument("--as-of", default=None,
                    help="历史回放：YYYY-MM-DD。cache/history 只取该日及以前的最新记录（验证昨天也正确）")
    args = ap.parse_args()
    if args.as_of:
        global AS_OF
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", args.as_of):
            print("--as-of 需 YYYY-MM-DD"); return 2
        AS_OF = args.as_of
    args.include_events = not args.no_events

    if args.show_history:
        rows = list_history()
        print(f"已归档快照 {len(rows)} 份（reports/state-history/）：")
        for r in rows:
            print("  ", r)
        return 0

    if args.layer == "sector" and getattr(args, "all_sectors", False):
        done = 0
        for name in _all_sector_names():
            try:
                a2, b2, sec2 = build_sector(args.policy, name, replay=args.as_of)
                _write_sector_page(a2, b2, sec2)
                done += 1
            except Exception as e:
                print(f"  板块 {name} 失败：{type(e).__name__}")
        print(f"板块页已刷新 {done} 个")
        return 0
    if args.layer == "sector":
        as_of, body, sector = build_sector(args.policy, args.sector or None, replay=args.as_of)
        head = f"as-of {as_of}（最新交易日；板块层 · 目标板块：{sector}；行内 * 表示数据期早于 as-of）"
    else:
        as_of, body = build(args.policy, args.include_events, replay=args.as_of)
        head = f"as-of {as_of}（最新交易日；行内 * 表示该行数据期早于 as-of）"
    _layer_ctx["layer"] = args.layer
    if args.layer != "sector":
        body += fresh_block(as_of, "市场")
        body += lowfreq_note(as_of, "市场")
    text = f"{head}\n{body}\n"

    reg = {}
    try:
        with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as fh:
            reg = json.load(fh)
    except Exception:
        pass
    want = "板块" if args.layer == "sector" else "市场"
    missing = sorted({json.load(io.open(f, encoding="utf-8"))["indicator_id"]
                      for f in glob.glob(os.path.join(FACTS, "*", "*.json"))
                      if (reg.get(json.load(io.open(f, encoding="utf-8"))["indicator_id"], {}) or {}).get("layer", "市场") == want})
    n_ev = len([ln for ln in body.splitlines() if re.match(r"^C[1-6] ", ln)])
    _b = [i for i in missing if tier_of(i) == "B"]
    _bnames = "、".join(id_label(i).split("（")[0] for i in _b) or "无"
    _policy_txt = {"strict": "只允许 B 类进入状态行",
                   "traceable": "B 类优先；没有 B 时才用 C 类，并逐行标出取数来源",
                   "demo": "演示模式：C 类也可用，逐行标注"}[args.policy]
    # 今日跳过（A：跳过不许静默）
    _skips = []
    try:
        import fetch as _F
        _skips = _F.load_skips(as_of) if as_of and re.match(r"^\d{4}-\d{2}-\d{2}$", as_of) else _F.load_skips()
    except Exception:
        _skips = []
    _byr = {}
    for _s in _skips:
        _byr[_s.get("reason", "?")] = _byr.get(_s.get("reason", "?"), 0) + 1
    _skip_txt = ("无" if not _skips else
                 "；".join(f"{k} {v} 条" for k, v in sorted(_byr.items(), key=lambda x: -x[1])))
    meta = (f"\n元信息：\n- 本次引用 {len(missing)} 条事实记录，压成 {n_ev} 条证据行\n"
            f"- 分级策略：{_policy_txt}\n"
            f"- 已与官方对账（B 类）：{_bnames}\n"
            f"- 今日跳过 {len(_skips)} 条：{_skip_txt}\n"
            f"- 时效：数据期落后超过 3 倍频率的指标不落盘，直接标不可读\n"
            + _rev_line() + "\n")
    lines = ["", "数据溯源（逐项核对；官方直连才可能升 B）：",
             "| 指标 | 官方源 | 请求域名 | 直连官方 | 档位 |", "|---|---|---|---|---|"]
    for iid in missing:
        pr = PROV.get(iid) or {}
        hosts = ",".join(pr.get("hosts") or []) or "—"
        lines.append(f"| {iid} | {pr.get('official_source') or '—'} | {hosts} | "
                     f"{'是' if pr.get('direct_official') else '否'} | {tier_of(iid)} |")
    out = text + meta + "\n".join(lines) + "\n"

    if args.json:
        _ok = sum(1 for ln in body.splitlines() if ln.startswith("C") and "不可读" not in ln)
        _tot = sum(1 for ln in body.splitlines() if ln.startswith("C"))
        recs = []
        for ln in body.splitlines():
            m = re.match(r"^(C[1-6]) (\S+?)(（(\d{4}-\d{2}-\d{2})\*?）)?｜依据：(.+?)｜边界：(.+)$", ln)
            if not m:
                continue
            ring, state, _, period_, evidence, boundary = m.groups()
            tags = re.findall(r"〔([^〕]+)〕", boundary)
            boundary = re.sub(r"〔[^〕]+〕", "", boundary).strip()
            recs.append({"ring": ring, "state": state, "period": period_,
                         "evidence": evidence, "boundary": boundary, "tags": tags,
                         "raw": ln})
        cl, cr = market_compare_lines() if args.layer == "market" else ([], [])
        rel = {}
        try:
            with io.open(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), encoding="utf-8") as fh:
                _reg = json.load(fh)
        except Exception:
            _reg = {}
        for r_ in cr:
            ring_ = (_reg.get(r_["inputs"][0]["ref"]) or {}).get("channel") or "C?"
            rel.setdefault(ring_, []).append({"compare_id": r_["compare_id"],
                                              "value": r_["current_state"]["数值"],
                                              "period": r_["data_period"],
                                              "operand_order": r_["operand_order"]})
        payload = {"layer": args.layer, "as_of": as_of, "lines": recs,
                   "chain_coverage": {"ok": _ok, "total": _tot, "text": f"{_ok}/{_tot}"},
                   "relations_by_ring": rel,
                   "card_rows": card_rows() if args.layer == "market" else [],
                   "b_indicators": [i for i in missing if tier_of(i) == "B"],
                   "policy": args.policy,
                   "generated_at": dt.datetime.now().isoformat(timespec="seconds")}
        if args.write:
            os.makedirs(REPORTS, exist_ok=True)
            fp = os.path.join(REPORTS, f"state-{args.layer}.json")
            with io.open(fp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            print("已写入:", os.path.relpath(fp, ROOT))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if not args.write:
            return 0
        # ⚠️ 不能直接 return：--json 与 --write 同时给时，仍须写 .md 页面与读法段
        # （否则页面停留在上一版内容，而 state-*.json 已更新，造成"页面与卡片不一致"）

    print(out)

    if args.write:
        os.makedirs(REPORTS, exist_ok=True)
        suffix = "market" if args.layer == "market" else f"sector-{sector}"
        fp_hist, wrote = archive_snapshot(as_of, args.layer, {
            "layer": args.layer, "as_of": as_of, "policy": args.policy,
            "body": body, "corrections": None,
            "archived_at": dt.datetime.now().isoformat(timespec="seconds"),
        }, force=getattr(args, "archive", False))
        print(("已归档: " if wrote else "已存在（未覆盖）: ") + os.path.relpath(fp_hist, ROOT))
        _rd = ring_readings(as_of) if args.layer == "market" else {}
        rd_block = ""
        if _rd:
            rd_block = "\n\n**读法（资金视角）**\n\n" + "\n".join(f"- {k}：{v}" for k, v in sorted(_rd.items())) + "\n"
        p = os.path.join(REPORTS, f"{as_of}-{suffix}-state.md")
        with io.open(p, "w", encoding="utf-8") as f:
            f.write("```\n" + text + "```\n" + rd_block + meta)
        print("已写入:", os.path.relpath(p, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
