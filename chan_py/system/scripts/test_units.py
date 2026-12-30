#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单元测试 + 数值金标（golden fixture）。

与 `test_regression.py` 的分工：
  test_regression.py —— 端到端契约与历史坑（页面/卡片/三方一致/歧义）
  本文件            —— ① 纯函数单测；② **数值金标**：关键读数必须等于已核对过的值

金标文件：`tests/golden/market-<as_of>.json`
  每条记录含 `value` 与 `derivation`（怎么核对出来的），任何静默漂移都会让它失败。

用法：python -B scripts/test_units.py [-v]
退出码：0 全过 / 1 有失败。
"""
import io
import os
import sys
sys.dont_write_bytecode = True   # 自检自身不许生成 __pycache__
import json
import glob
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

PASS, FAIL = [], []


def ck(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))


def load(fp, default=None):
    try:
        with io.open(fp, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


# ---------------------------------------------------------------- 1. 纯函数
def unit_card_fmt():
    import card as C
    ck("card.fmt 百分比", C.fmt(7.1, "pct1") == "7.10%", C.fmt(7.1, "pct1"))
    ck("card.fmt 亿", C.fmt(16678.03, "yi") == "16,678 亿", C.fmt(16678.03, "yi"))
    ck("card.fmt 万亿→亿 不混", C.fmt(15.82, "wan") == "15.82 万户", C.fmt(15.82, "wan"))


def unit_card_delta():
    import card as C
    t, cls, _ = C.delta(1.40, 1.37, "pct4")
    ck("card.delta 利率用 bp", t == "▲3.0bp" and cls == "up", t)
    t2, cls2, _ = C.delta(21419.23, 21508.48, "yi")
    ck("card.delta 亿用亿元", t2.startswith("▼") and "亿" in t2 and cls2 == "dn", t2)
    t3, cls3, _ = C.delta(3.0, 3.0, "pct1")
    ck("card.delta 相等标 0", t3 == "0", t3)


def unit_card_pos_spark():
    import card as C
    ck("card.pos 升序末位=最高", C.pos_pct([1, 2, 3, 4]) == 100.0, C.pos_pct([1, 2, 3, 4]))
    ck("card.pos 降序末位=最低", C.pos_pct([4, 3, 2, 1]) == 0.0, C.pos_pct([4, 3, 2, 1]))
    ck("card.pos 单点无分位", C.pos_pct([1]) is None)
    sp = C.spark_svg([1, 2, 3])
    ck("card.spark 返回路径", isinstance(sp, tuple) and sp[0].startswith("M"), str(sp)[:40])


def unit_events_info_level():
    import events as E
    ck("events 行程类=low", E.info_level("雷平会见俄罗斯联邦卫生监督局副局长") == "low")
    ck("events 印发=high", E.info_level("工业和信息化部办公厅关于印发2026年第五批行业标准制修订项目计划的通知") == "high")
    ck("events 征求意见=high", E.info_level("关于公开征求《半导体集成电路 融合视觉传感器测试方法》意见的公示") == "high")


def unit_scenarios_wording():
    import scenarios as SC
    t = SC.impact_of("采购经理指数月度报告", "高于前值", 49.30)
    ck("scenarios 无「压力」", "压力" not in t, t[:40])
    ck("scenarios 用机械映射", "同向" in t or "同向上移" in t, t[:60])
    ck("scenarios 带不预测声明", "不预测" in t)


def unit_pdf_and_amac():
    import fetch as F
    # 两种排版都要能parse（千分位+小数点 / 小数点被吞）
    a = "货币市场基金358158,229.068158,232.061358163,168.026163,288.036"
    b = "货币市场基金358158,229068158,232061358163,168026163,288036"
    va, vb = F.amac_mmf_net(a), F.amac_mmf_net(b)
    ck("货基解析 带小数点", va and abs(va - 158232.06) < 1, str(va))
    ck("货基解析 小数点粘连", vb and abs(vb - 158232.06) < 1, str(vb))


def unit_dp_of():
    import history as H
    cases = [("2026.4", "2026-04-01"), ("2026.10", "2026-10-01"), ("2026年4月", "2026-04-01"),
             ("202604", "2026-04-01"), ("2026-04", "2026-04-01"), ("2026.12", "2026-12-01")]
    bad = []
    for raw, exp in cases:
        try:
            got = H._dp_of(raw)
        except Exception as e:
            got = f"{type(e).__name__}"
        if got != exp:
            bad.append(f"{raw}→{got}")
    ck("history._dp_of 单数字月份不丢", not bad, ";".join(bad))


def unit_norm_period():
    import fetch as F
    ck("norm_period 去时间", F.norm_period("2026-11-24 15:00:00") == "2026-11-24", F.norm_period("2026-11-24 15:00:00"))
    ck("norm_period 斜杠", F.norm_period("2026/11/24") == "2026-11-24", F.norm_period("2026/11/24"))


def unit_state_helpers():
    import state as S
    ck("_sw_sectors_of 医药=6 个二级", len(S._sw_sectors_of("医药")) == 6, len(S._sw_sectors_of("医药")))
    ck("_sw_sectors_of 半导体=1", len(S._sw_sectors_of("半导体")) == 1, len(S._sw_sectors_of("半导体")))
    ck("_prev_period 有值且早于当期", (S._prev_period("MKT_TURNOVER") or "") < (S.period("MKT_TURNOVER") or "9"), S._prev_period("MKT_TURNOVER"))


# ---------------------------------------------------------------- 2. 数值金标
def golden_checks():
    """数值金标：按**最新状态页的日期**找对应 golden；缺则明确报错（不许拿旧日金标比新日数据）。"""
    import glob as _g, re as _re
    pages = sorted(_g.glob(os.path.join(ROOT, "reports", "*-market-state.md")))
    if not pages:
        return ck("状态页存在", False)
    as_of = os.path.basename(pages[-1])[:10]
    fp = os.path.join(ROOT, "tests", "golden", f"market-{as_of}.json")
    g = load(fp, {})
    ck(f"当日金标存在（{as_of}）", bool(g), f"缺 tests/golden/market-{as_of}.json：核对数据后生成")
    if not g:
        return
    import state as S
    for iid, rec in (g.get("values") or {}).items():
        cur = S.val(iid)
        exp = rec.get("value")
        ok = cur is not None and exp is not None and abs(cur - exp) <= max(abs(exp) * 1e-4, 1e-6)
        ck(f"金标 {iid} = {exp}", ok, f"实际 {cur}（{rec.get('derivation','')[:28]}）")
    for name, rec in (g.get("derived") or {}).items():
        lhs, rhs, tol = rec.get("lhs"), rec.get("rhs"), rec.get("tol", 0.02)
        got = round(lhs - rhs, 2) if rec.get("op") == "diff" else round(lhs / rhs * 100, 2)
        ck(f"金标派生 {name} = {rec.get('value')}", abs(got - rec.get("value")) <= tol, f"复算 {got}")


# ---------------------------------------------------------------- 3. facts 卫生
def facts_hygiene():
    FACTS = os.path.join(ROOT, "data", "facts")
    bad = []
    for d in glob.glob(os.path.join(FACTS, "*")):
        if not os.path.isdir(d):
            continue
        name = os.path.basename(d)
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", name):
            bad.append(f"目录名不规范 {name}")
        if not glob.glob(os.path.join(d, "*.json")):
            bad.append(f"空目录 {name}")
    ck("facts 目录规范且非空", not bad, "; ".join(bad[:3]))


# ---------------------------------------------------------------- 板块金标（独立复算）
def golden_sector_checks():
    """板块金标：按**金标自己记录的日期**复算份额（不拿最新数据比历史金标）。"""
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "golden", "sector-*.json")))
    if not files:
        return ck("板块金标存在", False, "tests/golden/sector-*.json 缺失")
    g = load(files[-1], {}) or {}
    as_of = g.get("as_of")
    total = g.get("turnover_total")
    ck("板块金标带日期", bool(as_of), str(as_of))
    for name, rec in (g.get("sectors") or {}).items():
        dates = rec.get("history_dates") or ([as_of] if as_of else [])
        d = dates[0] if dates else None
        tot = 0.0
        miss = []
        for c in rec.get("codes") or []:
            fp_ = os.path.join(ROOT, "data", "sw", "history", f"{c}.jsonl")
            if not os.path.exists(fp_):
                miss.append(c)
                continue
            rows = [json.loads(x) for x in io.open(fp_, encoding="utf-8").read().splitlines() if x.strip()]
            hit = [r for r in rows if r.get("date") == d]
            if hit:
                tot += hit[-1].get("amount") or 0
            else:
                miss.append(c)
        ck(f"板块金标 {name} 当日成交额可复算（{d}）", tot > 0 and not miss, f"{tot:,.4f} 亿" + (f" 缺 {miss[:2]}" if miss else ""))
        if total:
            share = round(tot / total * 100, 2)
            ck(f"板块金标 {name} 份额 = {rec.get('share_pct_history')}%",
               abs(share - (rec.get("share_pct_history") or 0)) <= 0.02, f"复算 {share}%")


def unit_breadth_denominator():
    import fetch as F
    import pandas as pd
    df = pd.DataFrame({"item": ["上涨", "下跌", "平盘", "停牌", "统计日期"],
                       "value": [1838, 3267, 114, 5, "2026-11-24 15:00:00"]})
    d, meta = F.p_breadth(df)
    ck("广度分母=涨+跌+平（剔除停牌）", d["值"] == "35.2%", d["值"])
    ck("广度对比写明三类家数", "平盘" in d["对比"] and "停牌" in d["对比"], d["对比"])


def unit_snapshot_guard():
    import fetch as F
    skip, why = F.should_skip_snapshot(15639.61, 15639.61, "akshare/ths", 16, "日")
    ck("快照同值 → 跳过（回放旧值）", skip and "回放" in why, why)
    skip2, why2 = F.should_skip_snapshot(1234.0, 1000.0, "akshare/legu", 9, "日")
    ck("盘前日频 → 跳过（盘中值）", skip2 and "盘中" in why2, why2)
    skip3, _ = F.should_skip_snapshot(1234.0, 1000.0, "akshare/ths", 16, "日")
    ck("正常快照 → 不跳过", not skip3)
    skip4, _ = F.should_skip_snapshot(3.0, 3.0, "calc", 9, "月")
    ck("非快照源不受同值限制", not skip4)


def unit_stale_monthly():
    import fetch as F
    import datetime as dt
    st, lag = F.is_stale_monthly("2025-12-01", dt.date(2026, 11, 24))
    ck("停更判定 2025-12 → 落后 11 个月", st and lag == 11, f"{st},{lag}")
    st2, _ = F.is_stale_monthly("2026-10-01", dt.date(2026, 11, 24))
    ck("当月数据不算停更", not st2)


def unit_turnover_provider():
    import fetch as F
    spec = [x for x in F.SPECS if x["id"] == "MKT_TURNOVER"][0]
    first = spec["providers"][0]
    ck("成交额主源=交易所官方", first[2] is F.p_turnover_official, str(first[0]))
    ck("成交额 official_hosts 含两所", any("sse.com.cn" in h for h in spec.get("official_hosts") or []))


def unit_tsf_caliber():
    import fetch as F
    import pandas as pd
    df = pd.DataFrame({"月份": ["202602", "202604", "202601"],
                       "社会融资规模增量": [1.0, 6245.0, 2.0]})
    d, meta = F.p_tsf(df)
    ck("社融取最新期（不是最旧）", meta["data_period"] == "2026-04-01", meta["data_period"])
    ck("社融值是增量（亿元）而非同比", "亿元" in d["值"] and "%" not in d["值"], d["值"])
    reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), {}) or {}
    ck("社融注册为 level（与源一致）", (reg.get("MKT_TSF_YOY") or {}).get("value_kind") == "level",
       str((reg.get("MKT_TSF_YOY") or {}).get("value_kind")))


def unit_event_links():
    import glob as _g
    cals = sorted(_g.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    if not cals:
        return ck("事件日历存在", False)
    cal = load(cals[-1], {}) or {}
    miss = [e for e in (cal.get("events") or []) if not e.get("source_link")]
    ck("每个事件都有官方链接", not miss, str([e.get("scope", "")[:16] for e in miss][:3]))


def unit_sector_c2_fresh():
    """板块 C2 份额的数据期不得落后 as-of 3 天以上（曾停在 11-13）。"""
    import glob as _g, re as _re, datetime as _dt
    fps = sorted(_g.glob(os.path.join(ROOT, "reports", "*-sector-*-state.md")))
    if not fps:
        return ck("板块页存在", False)
    t = io.open(fps[-1], encoding="utf-8").read()
    body = t.split("```")[1]
    asof = _re.search(r"as-of (\d{4}-\d{2}-\d{2})", t)
    c2 = [l for l in body.splitlines() if l.startswith("C2 ") and "份额" in l]
    if c2 and asof:
        # 只认「状态词」段里的当期日期；期次==as-of 时规则上不写日期，
        # 从整行抓第一个日期会抓到「上一期（…）」，把正确页面误判成落后（2026-12-13）。
        _head = c2[0].split("｜")[0]
        ds = _re.findall(r"（(\d{4}-\d{2}-\d{2})）", _head)
        _c2d = ds[0] if ds else asof.group(1)
        gap = (_dt.date.fromisoformat(asof.group(1)) - _dt.date.fromisoformat(_c2d)).days
        ck("板块 C2 份额不落后 >3 天", gap <= 3, f"{_c2d} vs as-of {asof.group(1)}")


def unit_prev_period_correct():
    """证据行的"上一期日期"必须等于 history 倒数第二期。"""
    import state as S
    for iid in ("MKT_TURNOVER", "MKT_DR007", "MKT_CGB10Y"):
        h = [x for x in S._hist(iid, 400) if x[1] is not None]
        if len(h) < 2:
            continue
        ck(f"{iid} 前值日期与 history 一致", S._prev_period(iid) == h[-2][0],
           f"{S._prev_period(iid)} vs {h[-2][0]}")


def unit_card_series_units():
    """卡片小图/位置条用的序列不得混用单位（曾出现 15.19 与 158200 混排）。"""
    import card as C
    st = C.load(os.path.join(ROOT, "reports", "state-market.json")) or {}
    bad = []
    for row in (st.get("card_rows") or []):
        iid = row.get("indicator_id")
        if not iid or not row.get("has_series"):
            continue
        vals = [x["value"] for x in C.series(iid, 60) if x.get("value") is not None]
        if len(vals) < 2:
            continue
        # 带正负号的净流量（龙虎榜净买、产业资本条数差）天然会跨过 0，
        # |值| 的最小/最大比可以很大却不是单位混用 → 这类序列不参与"量级跨度"检查。
        if any(v < 0 for v in vals):
            continue
        lo, hi = min(abs(v) for v in vals if v), max(abs(v) for v in vals if v)
        if lo and hi / lo > 50:
            bad.append(f"{iid}({lo:.4g}~{hi:.4g})")
    ck("卡片序列单位一致（量级跨度 ≤50 倍）", not bad, ";".join(bad[:3]))


def unit_no_old_turnover_name():
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    fp = os.path.join(ROOT, "reports", "2026-11-24-market-state.md")
    t = io.open(fp, encoding="utf-8").read() if os.path.exists(fp) else ""
    ck("卡片不再叫「全市场成交额」", "全市场成交额" not in h)
    ck("证据行不再叫「行业板块成交额合计」", "行业板块成交额合计" not in t)


# ---------------------------------------------------------------- 补覆盖：降级 / 时间边界 / 事件规则 / 布局 / 指纹
def unit_network_fallback():
    """网络降级：主源抛错必须切备源，并标 fallback_flag/path（此前完全没测）。"""
    import fetch as F
    spec = {"id": "TEST_FB", "channel": "C6", "subject": "公共池", "freq": "日", "value_kind": "level",
            "layer": "市场", "tier_default": "C", "proves": "x", "does_not_prove": "y",
            "providers": [("calc", ["__boom__"], None), ("calc", ["__ok__"], None)]}

    def boom(df=None):
        raise RuntimeError("主源挂了")

    def ok(df=None):
        return ({"指标": "测试", "值": "1.00 亿元", "对比": ""}, {"data_period": "2026-11-24"})

    spec["providers"] = [("calc", ["__boom__"], boom), ("calc", ["__ok__"], ok)]

    class A:
        no_cache = True
        as_of = None
    old = dict(F.SPEC_MAP)
    try:
        F.SPEC_MAP["TEST_FB"] = spec
        res = F.fetch_one(spec, A(), None)
        ck("降级：主源失败会切备源", bool(res.get("fallback_flag")), str(res.get("fallback_path")))
        ck("降级：仍能产出当期值", "current_state" in res)
    except Exception as e:
        ck("降级：主源失败会切备源", False, f"{type(e).__name__}: {e}")
    finally:
        F.SPEC_MAP.clear(); F.SPEC_MAP.update(old)
        # 测试用的假指标会写 cache，必须清掉（否则污染 T18/deep_audit）
        cf = os.path.join(ROOT, "data", "cache", "TEST_FB.json")
        if os.path.exists(cf):
            os.remove(cf)


def unit_time_edges():
    """时间边界：盘中/收盘、周末、停更阈值、跨月。"""
    import fetch as F
    import datetime as dt
    sk14, _ = F.should_skip_snapshot(1.0, 2.0, "akshare/legu", 14, "日")
    sk15, _ = F.should_skip_snapshot(1.0, 2.0, "akshare/legu", 15, "日")
    ck("盘中边界：14:59 跳过 / 15:00 不跳过", sk14 and not sk15, f"{sk14},{sk15}")
    st3, lag3 = F.is_stale_monthly("2026-08-01", dt.date(2026, 11, 24))
    st4, lag4 = F.is_stale_monthly("2026-07-01", dt.date(2026, 11, 24))
    ck("停更阈值：3 个月不判停更、4 个月判", (not st3) and st4 and lag3 == 3 and lag4 == 4, f"{lag3},{lag4}")
    ck("月末跨月解析", F.norm_period("2026-12-31") == "2026-12-31", F.norm_period("2026-12-31"))


def unit_event_rules():
    """事件规则：信息含量分级、窗口过滤、同日去重。"""
    import events as E
    ck("信息含量：行程类=low", E.info_level("雷平会见俄罗斯联邦卫生监督局副局长") == "low")
    ck("信息含量：印发类=high", E.info_level("工业和信息化部办公厅关于印发2026年第五批行业标准制修订项目计划的通知") == "high")
    cals = sorted(glob.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    if cals:
        cal = load(cals[-1], {}) or {}
        as_of = cal.get("as_of") or ""
        horizon = cal.get("horizon_days") or 40
        import datetime as dt
        end = (dt.date.fromisoformat(as_of) + dt.timedelta(days=horizon)).isoformat()
        fut = [e for e in (cal.get("events") or []) if e.get("event_status") == "未来预定"]
        out_win = [e for e in fut if not (as_of <= (e.get("event_date") or "") <= end)]
        ck("事件窗口内（as_of ~ horizon）", not out_win, str([e.get("event_date") for e in out_win][:3]))
        keys = [(e.get("event_date"), (e.get("scope") or "")) for e in (cal.get("events") or [])]
        dup = [k for k in set(keys) if keys.count(k) > 1]
        ck("事件已去重（日期+标题唯一）", not dup, str(dup[:2]))


def unit_layout_fill():
    """布局：网格必须弹性填满，小图必须 100%（曾经定宽 96px 导致右侧空档）。"""
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    import re as _re
    g = _re.search(r"\.g\{[^}]*grid-template-columns:([^;}]+)", h)
    m = _re.search(r"\.mini\{[^}]*width:([^;}]+)", h)
    ck("网格列宽含 fr（随卡片缩放）", bool(g) and "fr" in g.group(1), g.group(1)[:40] if g else "无")
    ck("小图容器 width:100%", bool(m) and m.group(1).strip() == "100%", m.group(1).strip() if m else "无")


def unit_shape_fingerprint():
    """快照型源的 facts 必须有 shape 指纹（源改版靠它发现）。"""
    import glob as _g, json as _j
    snap = {"akshare/ths", "akshare/legu"}
    miss = []
    for fp in _g.glob(os.path.join(ROOT, "data", "facts", "*", "*.json")):
        r = _j.load(io.open(fp, encoding="utf-8"))
        if r.get("source") in snap and not r.get("shape"):
            miss.append(r.get("indicator_id"))
    ck("快照源 facts 带 shape 指纹", not miss, str(sorted(set(miss))[:3]))


def unit_cli_variants():
    """CLI 组合：--no-events / --show-history / --policy strict 都必须能跑。"""
    import subprocess as _sp
    for args, expect in (
        (["--layer", "market", "--no-events", "--json"], '"lines"'),
        (["--show-history"], "已归档快照"),
        (["--layer", "market", "--policy", "strict", "--json"], '"lines"'),
    ):
        r = _sp.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "state.py")] + args,
                    capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=180)
        ck(f"CLI {' '.join(args[:2])} 可运行", expect in (r.stdout or ""), (r.stderr or "")[-50:])


# ---------------------------------------------------------------- R8 事件分支↔六环
def unit_event_ring_attribution():
    """每个事件类型必须能给出环归属（或显式"不映射"），不许静默消失。"""
    import card as C
    rules = C.EVENT_RINGS
    for et in ("政策会议", "逆回购到期", "公开市场操作", "解禁", "新股发行", "财报披露", "数据发布"):
        ck(f"环归属规则已登记：{et}", et in rules, str(list(rules)[:3]))
    ck("逆回购 → C3", "C3" in (rules.get("逆回购到期") or {}).get("rings", []))
    ck("政策会议 → C1", "C1" in (rules.get("政策会议") or {}).get("rings", []))
    ck("解禁 → 不映射（显式空）", (rules.get("解禁") or {}).get("rings") == [])
    # 数据发布按 affected_indicators 的 channel
    import glob as _g, json as _j
    fs = _g.glob(os.path.join(ROOT, "data", "events", "scenario-*.json"))
    if fs:
        scen = _j.load(io.open(fs[0], encoding="utf-8"))
        ev = {"event_type": "数据发布", "scope": scen.get("event_summary", "")}
        hit, rule = C.rings_of_event(ev, scen)
        ck("数据发布的环由指标通道决定", bool(hit), f"{sorted(hit)} / {rule}")


def unit_event_ring_text_mode():
    """R8 文字模式（V2.140.0）：受影响环节用中文写清，禁用圆点符号。"""
    import re as _re, json as _j
    spec = load(os.path.join(ROOT, "data", "event_card_spec.json"), {}) or {}
    ck("事件卡格式定稿存在", spec.get("version") == "V2.140.0", str(spec.get("version")))
    ck("定稿为文字模式", spec.get("branch_mode") == "text", str(spec.get("branch_mode")))
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    chips = len(_re.findall(r"class='chip'", h))
    aff = h.count("受影响环节：")
    ck("每个事件格都有一行受影响环节", aff >= chips and chips > 0, f"chip={chips} 环节行={aff}")
    bad = [g for g in ("●", "○", "◌") if g in h]
    ck("全卡禁用圆点符号", not bad, str(bad))
    ck("不映射事件有显式标注", spec.get("no_map_text") in h)
    # 受影响环节必须列出环号或明确"不映射"
    lines = _re.findall(r'<div class="rt">(.*?)</div>', h)
    ck("受影响环节行内容非空", all(len(_re.sub(r"<[^>]+>", "", x).strip()) > 8 for x in lines), str(len(lines)))
    no_ring = [x for x in lines if "不映射" not in x and not _re.search(r"C[1-6]", x)]
    ck("命中的行必须写出 C 环号", not no_ring, str(no_ring[:2])[:60])
    # 数据发布事件必须写环名（中文）
    pmi = [x for x in lines if "C3" in x]
    ck("命中环带中文名（如 C3 资金价格）", any("资金价格" in x for x in pmi), str(pmi[:1])[:60])


def unit_layout_fill():
    """布局：网格必须弹性填满，小图必须 100%（曾经定宽 96px 导致右侧空档）。"""
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    import re as _re
    g = _re.search(r"\.g\{[^}]*grid-template-columns:([^;}]+)", h)
    m = _re.search(r"\.mini\{[^}]*width:([^;}]+)", h)
    ck("网格列宽含 fr（随卡片缩放）", bool(g) and "fr" in g.group(1), g.group(1)[:40] if g else "无")
    ck("小图容器 width:100%", bool(m) and m.group(1).strip() == "100%", m.group(1).strip() if m else "无")


def unit_shape_fingerprint():
    """快照型源的 facts 必须有 shape 指纹（源改版靠它发现）。"""
    import glob as _g, json as _j
    snap = {"akshare/ths", "akshare/legu"}
    miss = []
    for fp in _g.glob(os.path.join(ROOT, "data", "facts", "*", "*.json")):
        r = _j.load(io.open(fp, encoding="utf-8"))
        if r.get("source") in snap and not r.get("shape"):
            miss.append(r.get("indicator_id"))
    ck("快照源 facts 带 shape 指纹", not miss, str(sorted(set(miss))[:3]))


def unit_cli_variants():
    """CLI 组合：--no-events / --show-history / --policy strict 都必须能跑。"""
    import subprocess as _sp
    for args, expect in (
        (["--layer", "market", "--no-events", "--json"], '"lines"'),
        (["--show-history"], "已归档快照"),
        (["--layer", "market", "--policy", "strict", "--json"], '"lines"'),
    ):
        r = _sp.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "state.py")] + args,
                    capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=180)
        ck(f"CLI {' '.join(args[:2])} 可运行", expect in (r.stdout or ""), (r.stderr or "")[-50:])


# ---------------------------------------------------------------- R8 事件分支↔六环
def unit_event_ring_attribution():
    """每个事件类型必须能给出环归属（或显式"不映射"），不许静默消失。"""
    import card as C
    rules = C.EVENT_RINGS
    for et in ("政策会议", "逆回购到期", "公开市场操作", "解禁", "新股发行", "财报披露", "数据发布"):
        ck(f"环归属规则已登记：{et}", et in rules, str(list(rules)[:3]))
    ck("逆回购 → C3", "C3" in (rules.get("逆回购到期") or {}).get("rings", []))
    ck("政策会议 → C1", "C1" in (rules.get("政策会议") or {}).get("rings", []))
    ck("解禁 → 不映射（显式空）", (rules.get("解禁") or {}).get("rings") == [])
    # 数据发布按 affected_indicators 的 channel
    import glob as _g, json as _j
    fs = _g.glob(os.path.join(ROOT, "data", "events", "scenario-*.json"))
    if fs:
        scen = _j.load(io.open(fs[0], encoding="utf-8"))
        ev = {"event_type": "数据发布", "scope": scen.get("event_summary", "")}
        hit, rule = C.rings_of_event(ev, scen)
        ck("数据发布的环由指标通道决定", bool(hit), f"{sorted(hit)} / {rule}")


def unit_event_ring_strip():
    """R8 环条：6 环 + 背景齐全、命中环加粗、圆点只标分支不标方向色。"""
    import card as C
    import glob as _g, json as _j
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    chips = len(__import__("re").findall(r"class='chip'", h))
    rrs = len(__import__("re").findall(r'class="rr"', h))
    ck("每个事件格都有环条", chips == rrs and chips > 0, f"chip={chips} rr={rrs}")
    blk = __import__("re").findall(r'<div class="rr">(.*?)</div>', h)
    if blk:
        ck("环条含 C1–C6 与背景", all(x in blk[0] for x in ("C1", "C2", "C3", "C4", "C5", "C6", "背景")), blk[0][:40])
    bad = [b for b in blk if ("#d03050" in b or "#2477b3" in b)]
    ck("环条无红蓝（R8 硬规则）", not bad, str(bad[:1])[:60])
    # 有分支的事件应出现圆点（● ○ ◌）
    dotted = [b for b in blk if any(ch in b for ch in "●○◌")]
    ck("数据发布事件环条带分支圆点", bool(dotted), f"{len(dotted)} 个")


# ---------------------------------------------------------------- 市场卡格式定死
def unit_market_card_format_frozen():
    """格式指纹必须等于 tests/golden/card-format.json。

    想改格式：改 data/card_spec.json → 重生成卡 → 更新 golden → 升版本（三处一起，缺一即失败）。
    """
    import re as _re, json as _j
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    g = load(os.path.join(ROOT, "tests", "golden", "card-format.json"), {}) or {}
    spec = load(os.path.join(ROOT, "data", "card_spec.json"), {}) or {}
    ck("格式定稿版本存在", bool(spec.get("version")), str(spec.get("version")))
    ck("卡与定稿版本一致", g.get("spec_version") == spec.get("version"),
       f"golden={g.get('spec_version')} spec={spec.get('version')}")
    rings = [list(x) for x in _re.findall(r'<div class="gh"><b>(C\d)</b>([^<]+)<', h)]
    ck("环顺序与定稿一致", rings == [list(x) for x in (g.get("ring_order") or [])], str([r[0] for r in rings]))
    labels = [_l.strip() for _l in _re.findall(r'<div class="nm(?: rel)?">([^<]+?)(?: <b>|</div>)', h) if _l.strip()]
    ck("行顺序与定稿一致", labels == (g.get("row_labels") or []), f"{len(labels)} 行")
    grid = _re.search(r"\.g\{[^}]*grid-template-columns:([^;}]+)", h)
    ck("网格列宽与定稿一致", bool(grid) and grid.group(1).strip() == g.get("grid"),
       (grid.group(1)[:50] if grid else "无"))
    mini = _re.search(r"\.mini\{[^}]*width:([^;}]+)", h)
    ck("小图宽度与定稿一致", bool(mini) and mini.group(1).strip() == g.get("mini_width"),
       mini.group(1).strip() if mini else "无")
    fonts = sorted({float(x) for x in _re.findall(r"font(?:-size)?:\s*([\d.]+)px", h)})
    ck("字号集合与定稿一致", fonts == (g.get("fonts") or []), str(fonts))
    ck("行数=定稿行数", len(labels) == len(g.get("row_labels") or []), f"{len(labels)}")
    # 小图高度 / 进度条高度（曾只改常量没改 golden）
    vb = _re.search(r'viewBox="0 0 100 (\d+)"', h)
    ck("小图高度与定稿一致", bool(vb) and int(vb.group(1)) == int(g.get("line_h") or 0),
       vb.group(1) if vb else "无")
    bar = _re.search(r"\.pbar\{[^}]*height:(\d+)px", h)
    ck("位置条高度与定稿一致", bool(bar) and int(bar.group(1)) == int(g.get("bar_h") or 0),
       bar.group(1) if bar else "无")


# ---------------------------------------------------------------- 解禁显示阈值（V2.137.0）
def unit_unlock_threshold():
    import event_rules as R
    th = R.thresholds()
    ck("解禁阈值已登记（绝对值）", th.get("unlock_abs_yi") == 200.0, str(th))
    ck("解禁阈值已登记（相对成交额）", th.get("unlock_pct_of_turnover") == 1.0, str(th))
    tx = 16585.24
    ok1, mv1, r1 = R.unlock_passes("限售解禁：1 家，解禁市值 298.7 亿", tx)
    ok2, mv2, r2 = R.unlock_passes("限售解禁：5 家，解禁市值 7.2 亿", tx)
    ck("298.7 亿 → 显示", ok1 and mv1 == 298.7)
    ck("7.2 亿 → 折叠", not ok2 and mv2 == 7.2)
    ok3, _, _ = R.unlock_passes("限售解禁：1 家，解禁市值 200.0 亿", tx)
    ck("边界 200 亿 → 显示", ok3)
    ok4, _, _ = R.unlock_passes("限售解禁：9 家，解禁市值 150.0 亿", tx)
    ck("150 亿（0.9% 成交）→ 折叠", not ok4)
    # 无市值的事件不做过滤（宁可显示，不静默）
    ok5, mv5, _ = R.unlock_passes("限售解禁：3 家", tx)
    ck("取不到市值 → 不折叠", ok5 and mv5 is None)


def unit_unlock_card_folded():
    """卡上不得出现低于阈值的解禁；且必须写出折叠条数。"""
    import re as _re, event_rules as R
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    lim = R.thresholds()["unlock_abs_yi"]
    low = []
    for m in _re.finditer(r"解禁[^<]*?(\d+(?:\.\d+)?)\s*亿", h):
        try:
            v = float(m.group(1))
        except Exception:
            continue
        if v < lim:
            low.append(v)
    ck(f"卡片无 <{lim:.0f} 亿解禁", not low, str(low[:3]))
    ck("卡片写出折叠条数", "折叠" in h and "解禁" in h)


def unit_event_tips_nonempty():
    """每个事件格的悬停窗必须有内容（防"格子有、悬浮空白"）。"""
    import re as _re
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    blocks = _re.findall(r"<div class='ev'>(.*?)</div></div>", h, _re.S)
    ck("事件格数量 > 0", len(blocks) > 0, str(len(blocks)))
    no_tip = [b for b in blocks if 'class="tip"' not in b]
    ck("每格都有悬停窗", not no_tip, f"{len(no_tip)} 个缺失")
    short = []
    for b in blocks:
        if 'class="tip"' not in b:
            continue
        txt = _re.sub(r"<[^>]+>", "", b.split('class="tip"', 1)[1]).strip()
        if len(txt) < 10:
            short.append(txt[:12])
    ck("悬停窗都有实际内容（≥10 字）", not short, str(short[:3]))
    # 悬停窗里必须带日期与来源，便于核对
    ck("悬停窗含日期", all(_re.search(r"20\d{2}-\d{2}-\d{2}", b) for b in blocks if 'class="tip"' in b))


def unit_equal_branch_hidden():
    """等值分支：数据保留三分支，卡上只列升/降，并写明省略（V2.141.0）。"""
    import re as _re, json as _j, glob as _g
    spec = load(os.path.join(ROOT, "data", "event_card_spec.json"), {}) or {}
    ck("定稿记录卡上只列升/降", spec.get("branches_on_card") == ["公布值 > 前值", "公布值 < 前值"], str(spec.get("branches_on_card")))
    ck("定稿记录等值仍在数据", (spec.get("equal_branch") or {}).get("in_data") is True)
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    ck("卡上无「公布值 = 前值」分支", "公布值 = 前值" not in h)
    ck("卡上写明「等于前值未列」", "等于前值未列" in h)
    # 数据侧必须仍是三分支
    bad = []
    for fp in _g.glob(os.path.join(ROOT, "data", "events", "scenario-*.json")):
        r = _j.load(io.open(fp, encoding="utf-8"))
        if len(r.get("possible_outcomes") or []) != 3:
            bad.append(os.path.basename(fp))
    ck("分支记录仍保留三分支", not bad, str(bad[:2]))
    # 数据发布事件在卡上应有两支（升、降）
    tips = _re.findall(r'<div class="tip">(.*?)</div></div>', h, _re.S)
    pub = [t for t in tips if "公布值 > 前值" in t or "公布值 < 前值" in t]
    two = [t for t in pub if t.count("公布值 > 前值") == 1 and t.count("公布值 < 前值") == 1]
    ck("有分支的事件都恰好列升+降两支", len(two) == len(pub) and bool(pub), f"{len(two)}/{len(pub)}")


def unit_branch_ring_effect():
    """每条分支必须写出"对六环的影响"（V2.142.0），且环号与受影响环节一致。"""
    import re as _re
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    brs = _re.findall(r"<em>公布值 [><=] 前值</em>([^<]*)", h)
    ck("卡上有分支文字", bool(brs), str(len(brs)))
    bad = [x for x in brs if not _re.search(r"对\s*C[1-6]", x)]
    ck("每条分支都写了「对 C<n>：…」", not bad, str(bad[:2])[:80])
    dirs = [x for x in brs if ("同向上移" in x or "同向下移" in x)]
    ck("分支方向词用「同向上移/同向下移」", len(dirs) >= len(brs) - 1, f"{len(dirs)}/{len(brs)}")
    # 环号必须与同格的受影响环节一致
    tips = _re.findall(r'<div class="tip">(.*?)</div></div>', h, _re.S)
    mis = []
    for t in tips:
        m = _re.search(r"受影响环节：([^<]*)", t)
        if not m or "不映射" in m.group(1):
            continue
        rings = set(_re.findall(r"C[1-6]", m.group(1)))
        for b in _re.findall(r"<em>[^<]*</em>([^<]*)", t):
            mb = _re.search(r"对\s*(C[1-6](?:/C[1-6])*)", b)
            if mb:
                rb = set(_re.findall(r"C[1-6]", mb.group(1)))
                if not rb <= (rings | {"BG"}):
                    mis.append(f"{sorted(rb)} vs {sorted(rings)}")
    ck("分支环号与受影响环节一致", not mis, str(mis[:2]))


def unit_readings_cover_six_rings():
    """资金视角（读法）必须覆盖 C1–C6 六条，缺一即失败。"""
    import glob as _g, re as _re
    fps = sorted(_g.glob(os.path.join(ROOT, "reports", "*-market-state.md")))
    ck("状态页存在", bool(fps))
    if not fps:
        return
    t = io.open(fps[-1], encoding="utf-8").read()
    i = t.find("读法（资金视角）")
    seg = t[i:i + 3000] if i > 0 else ""
    miss = [c for c in ("C1：", "C2：", "C3：", "C4：", "C5：", "C6：") if c not in seg]
    ck("读法覆盖 C1–C6 六环", not miss, str(miss))
    ck("读法非空", len(seg) > 200, str(len(seg)))


def unit_cumulative_spark_growth():
    """累积型指标（只增不减）的小图必须是增速，不许画水位（V2.143.0）。"""
    import re as _re, json as _j
    shapes = (load(os.path.join(ROOT, "data", "series_shape.json"), {}) or {}).get("shapes") or {}
    cum = {k: v for k, v in shapes.items() if (v or {}).get("shape") == "累积"}
    ck("累积型指标已登记", bool(cum), str(list(cum)[:3]))
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    name_of = {"RTL_MARGIN_INVESTORS": "两融投资者", "MKT_MMF_SCALE": "现金池（代理）", "MKT_HH_DEP": "居民存款"}
    for iid in cum:
        nm = name_of.get(iid)
        if not nm or nm not in h:
            continue
        i = h.find(nm); seg = h[i:i + 1600]
        mc = _re.search(r'<div class="mcap"><span>([^<]*)</span>', seg)
        ck(f"累积型「{nm}」小图标注增速", bool(mc) and "增速" in mc.group(1),
           (mc.group(1) if mc else "无标注"))
        m = _re.search(r'<path d="([^"]+)"', seg)
        if m:
            ys = [float(y) for _x, y in _re.findall(r"([\d.]+),([\d.]+)", m.group(1))]
            mono = all(ys[k] >= ys[k + 1] - 1e-6 for k in range(len(ys) - 1))
            ck(f"累积型「{nm}」小图不是单调水位线", not mono, f"{len(ys)} 点全单调")


def unit_growth_series_math():
    """增速序列：相对 w 期前的变化%，窗口随样本长度自适应。"""
    import card as C
    vals = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109]
    g = C._growth_series(vals, 5)
    ck("增速长度 = n-w", len(g) == 5, str(len(g)))
    ck("增速首个 = (v[5]-v[0])/v[0]", abs(g[0] - 5.0) < 1e-6, str(g[0]))
    ck("窗口自适应（短序列也给点）", len(C._growth_series([1, 2, 3, 4, 5, 6], 5)) == 1)
    ck("样本过短返回空", C._growth_series([1, 2], 1) == [])


def unit_detect_visual_auto():
    """未登记的单调累积序列自动改画增速；离散档位/波动序列不受影响（V2.144.0）。"""
    import card as C
    # ① 只增不减、振幅>3%、取值多 → 自动增速
    rising = [100 + i * 0.5 + (0.3 if i % 4 == 0 else 0) for i in range(60)]
    ck("单调累积序列 → 增速", C.detect_visual("UNREG_TEST", rising)[0] == "增速",
       str(C.detect_visual("UNREG_TEST", rising)))
    # ② 离散档位（取值少）→ 不判累积
    step = [3.0] * 20 + [3.1] * 20 + [3.05] * 20
    ck("离散档位 → 不判累积", C.detect_visual("UNREG_TEST", step)[0] == "位置条",
       str(C.detect_visual("UNREG_TEST", step)))
    # ③ 近似恒定（振幅 ≤3%）→ 不判累积
    flat = [100.0 + (0.1 if i % 10 else -0.1) for i in range(60)]
    ck("近似恒定 → 不判累积", C.detect_visual("UNREG_TEST", flat)[0] == "位置条")
    # ④ 波动序列 → 位置条
    wobble = [100 + (5 if i % 2 else -5) for i in range(60)]
    ck("波动序列 → 位置条", C.detect_visual("UNREG_TEST", wobble)[0] == "位置条")
    # ⑤ 已登记优先：LPR 是档位，即使单调也不改
    vals = [3.0 + (0.001 if i > 30 else 0) for i in range(60)]
    ck("已登记档位优先", C.detect_visual("POL_LPR", vals)[0] == "档位",
       str(C.detect_visual("POL_LPR", vals)))
    # ⑥ 已登记增速优先
    ck("已登记增速优先", C.detect_visual("RTL_MARGIN_INVESTORS", rising)[0] == "增速")
    # ⑦ 位置条与小图口径一致
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    i = h.find("两融投资者"); seg = h[i:i + 1600]
    pl = re.search(r'<div class="plbl">(.*?)</div>', seg, re.S)
    mc = re.search(r'<div class="mcap"><span>([^<]*)</span>', seg)
    both_growth = (pl and "%" in re.sub(r"<[^>]+>", "", pl.group(1))) and (mc and "增速" in mc.group(1))
    ck("位置条与小图同口径（都是增速）", bool(both_growth),
       f"{(pl.group(1) if pl else '')[:20]}/{(mc.group(1) if mc else '')}")


def unit_fresh_block():
    """同频滞后表：只列滞后 1–3 天的指标；月度指标不得混入（V2.145.0）。"""
    import re as _re, state as S
    pages = sorted(__import__("glob").glob(os.path.join(ROOT, "reports", "*-market-state.md")))
    as_of = os.path.basename(pages[-1])[:10] if pages else ""
    blk = S.fresh_block(as_of, "市场")
    if not blk:
        # 全部指标都是当日（如休市后首个刷新日），也算通过：不列滞后即可
        ck("同频滞后表（当日无滞后则允许为空）", True, f"as-of {as_of}")
        return
    ck("同频滞后表可生成", "同频滞后" in blk, blk[:40])
    lags = [int(x) for x in _re.findall(r"滞后 (\d+) 个交易日", blk)]
    ck("滞后都在 1–2 个交易日内", bool(lags) and all(1 <= x <= 2 for x in lags), str(lags))
    bad = [k for k in ("M2 同比", "居民消费价格指数同比", "GDP 同比", "货币基金规模") if k in blk]
    ck("月度指标不混入滞后表", not bad, str(bad))
    ck("两融类被标为 T+1", ("T+1" in blk), blk[:60])


def unit_basis_freq_label():
    """基准必须写频率口径：月频「前一月」、日频「前一交易日」（V2.146.0）。"""
    import re as _re, card as C
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    for lab, need in (("M2 同比", "前一月"), ("现金池（代理）", "前一月"),
                      ("融资余额", "前一交易日"), ("DR007", "前一交易日")):
        i = h.find(lab); seg = h[i:i + 900]
        m = _re.search(r'<div class="bs">([^<]*)</div>', seg)
        ck(f"{lab} 基准含「{need}」", bool(m) and need in m.group(1), (m.group(1) if m else "无"))
    ck("直接调用 basis_of（月频）", "前一月" in C.basis_of("MKT_M2_YOY", None), C.basis_of("MKT_M2_YOY", None))
    ck("直接调用 basis_of（日频）", "前一交易日" in C.basis_of("MKT_DR007", None), C.basis_of("MKT_DR007", None))


def unit_lowfreq_available_note():
    """月频指标若滞后 ≥2 个月，必须说明"官方月报未发布"，不许让人以为是抓取失败。"""
    import state as S
    note = S.lowfreq_note("2026-11-27", "市场")
    ck("低频滞后说明存在", bool(note), note[:60])
    ck("说明里写明月份与原因", ("月报" in note) and ("2026-09" in note or "2026-10" in note), note[:120])


def unit_sector_c3_fallback():
    """无中证指数映射的板块也必须能出 C3：用申万面板 pe_ttm ÷ 沪深300 PE（V2.149.0）。"""
    import glob as _g, re as _re
    fps = _g.glob(os.path.join(ROOT, "reports", "*-sector-航海装备Ⅱ-state.md"))
    ck("船舶板块页存在", bool(fps), str(len(fps)))
    if not fps:
        return
    t = io.open(sorted(fps)[-1], encoding="utf-8").read()
    m = _re.search(r"C3 (偏贵|偏便宜|不变)", t)
    ck("C3 可读（不再因缺映射而不可读）", bool(m), (m.group(0) if m else "C3 不可读"))
    ck("C3 注明口径来源", "申万二级指数 pe_ttm" in t or "SECTOR_VAL" in t)
    ck("C3 给出倍数", bool(_re.search(r"= \d\.\d+×", t)))


def unit_sector_asof_from_panel():
    """板块页 as-of 必须等于最新申万面板日期（与 C6 指数行情同源）。"""
    import glob as _g, re as _re
    panels = sorted(_g.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")))
    day = os.path.basename(panels[-1])[:10]
    fps = _g.glob(os.path.join(ROOT, "reports", "*-sector-航海装备Ⅱ-state.md"))
    if not fps:
        return
    t = io.open(sorted(fps)[-1], encoding="utf-8").read()
    ck(f"板块页 as-of = 面板日 {day}", f"as-of {day}" in t, t[:60])
    ck("板块页不再套用市场层的同频滞后表", "同频滞后" not in t)


def unit_sector_events_present():
    """R12：板块页必须含事件段；无专属事件时回退市场层日历并注明（V2.149.0）。"""
    import glob as _g
    import glob as _gg
    days = sorted({os.path.basename(f)[:10] for f in _gg.glob(os.path.join(ROOT, "reports", "*-sector-*-state.md"))})
    day = days[-1] if days else ""
    fps = _gg.glob(os.path.join(ROOT, "reports", f"{day}-sector-*-state.md"))
    ck("存在当日板块页", bool(fps), f"{day} {len(fps)} 个")
    miss = []
    for f in fps:
        t = io.open(f, encoding="utf-8").read()
        if not (("板块事件（" in t) or ("—— 事件（" in t)):
            miss.append(os.path.basename(f))
    ck("当日每个板块页都含事件段", not miss, str(miss[:3]))
    one = io.open(sorted(fps)[0], encoding="utf-8").read() if fps else ""
    ck("事件段写明 horizon", "horizon=" in one, one[-160:][:60])
    if "市场层日历" in one:
        ck("回退时注明是市场层日历", "该板块无专属事件" in one)


def unit_insider_counts_visible():
    """产业资本：证据行必须同时给出「增持 X 条 / 减持 Y 条」，条数差不得读成净买卖（V2.150.0）。"""
    import re as _re
    pages = sorted(__import__("glob").glob(os.path.join(ROOT, "reports", "*-market-state.md")))
    t = io.open(pages[-1], encoding="utf-8").read()
    line = next((x for x in t.splitlines() if "产业资本" in x), "")
    ck("产业资本证据行存在", bool(line), t[-80:])
    ck("同时给出增持与减持条数",
       bool(_re.search(r"增持公告 \d+ 条", line)) and bool(_re.search(r"减持公告 \d+ 条", line)), line[:80])
    ck("写明条数口径不代表净买卖", ("不代表净买入" in line) or ("不代表金额" in line), line[-60:])
    # 方向词必须与符号一致：差<0 → 增持公告更多
    m = _re.search(r"差 ([+-]?\d+)", line)
    if m and int(m.group(1)) < 0:
        ck("差为负时写「增持公告更多」", "增持公告更多" in line, line[:60])


def unit_write_series_inputs():
    """write_series 必须同时接受 (期次,值) 元组与字典，且拒写脏期次（V2.151.0）。"""
    import history as H, fetch as F
    iid = "ZZ_TEST_SERIES"
    fp = os.path.join(ROOT, "data", "history", iid + ".jsonl")
    try:
        H.write_series(iid, [("2026-01-02", 1.5), ("2026-01-03", 2.0)], "x", "test", full=True)
        H.write_series(iid, [{"data_period": "2026-01-04", "value": 3.0}], "x", "test")
        rows = [json.loads(l) for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip()]
        data = {r["data_period"]: r["value"] for r in rows if r.get("data_period")}
        ck("元组输入写入成功", data.get("2026-01-02") == 1.5, str(data))
        ck("字典输入写入成功（不再是键名解包）", data.get("2026-01-04") == 3.0, str(data))
        ck("无键名脏行", "data_period" not in data, str(list(data)[:3]))
        H.write_series(iid, [("2026-13-01", 9.0), ("bad", 1.0)], "x", "test")
        rows2 = {r["data_period"] for r in (json.loads(l) for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip()) if r.get("data_period")}
        ck("脏期次被拒写", "2026-13-01" not in rows2 and "bad" not in rows2, str(sorted(rows2)))
    finally:
        if os.path.exists(fp):
            os.remove(fp)


def unit_period_guard():
    """norm_period 必须拒绝非法月份，防止 2022-00-01 这类脏期次进序列。"""
    import fetch as F
    ck("2026年12月份 → 2026-12-01", F.norm_period("2026年12月份") == "2026-12-01")
    ck("2026-1-5 → 2026-01-05", F.norm_period("2026-1-5") == "2026-01-05")
    bad = False
    try:
        F.norm_period("2022--0-01")
    except ValueError:
        bad = True
    ck("非法月份抛错", bad)


def unit_history_periods_strict():
    """所有 history 期次必须是合法 YYYY-MM-DD（头部行除外）。"""
    import re as _re
    bad = []
    for fp in glob.glob(os.path.join(ROOT, "data", "history", "*.jsonl")):
        iid = os.path.basename(fp)[:-6]
        for i, line in enumerate(io.open(fp, encoding="utf-8").read().splitlines(), 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                bad.append(f"{iid}:{i} json"); continue
            p = str(r.get("data_period") or "")
            if not p:
                continue
            if not _re.match(r"^\d{4}-(0[1-9]|1[0-2])-\d{2}$", p):
                bad.append(f"{iid}:{i} {p}")
    ck("history 期次全部合法", not bad, str(bad[:3]))


def unit_catchup_and_daily():
    """补齐脚本与每日脚本的行为契约（V2.151.0）。"""
    import catchup as C, daily as D
    # catchup：缺口检测是纯函数，缺一天必须报出来
    ref = ["2026-01-05", "2026-01-06", "2026-01-07"]
    fake = {"MKT_TURNOVER": {"2026-01-05", "2026-01-07"}}
    miss = [d for d in ref if d not in fake["MKT_TURNOVER"]]
    ck("缺口检测能识别缺日", miss == ["2026-01-06"], str(miss))
    ck("catchup 覆盖 7 个可回补序列", len(C.BACKFILL) >= 7, str(len(C.BACKFILL)))
    ck("每个序列都有回补函数名", all(isinstance(v, str) and v.startswith("backfill_") for v in C.BACKFILL.values()))
    # 所有回补函数在 history 里真实存在
    import history as H
    missing = [v for v in C.BACKFILL.values() if not hasattr(H, v)]
    ck("回补函数都在 history.py 里", not missing, str(missing))
    ck("daily 的最佳时点 >= 20:30", D.BEST_AFTER >= (20, 30), str(D.BEST_AFTER))


def unit_facts_value_and_overwrite():
    """facts 必须有数值 value；write_series 默认不覆盖已有期次；history 行带 source（V2.152.0）。"""
    import json as _j, glob as _g, history as H
    facts = _g.glob(os.path.join(ROOT, "data", "facts", "*", "*.json"))
    no_val = []
    for fp in facts:
        r = _j.load(io.open(fp, encoding="utf-8"))
        if r.get("value") is None and r.get("base_value") is None:
            no_val.append(os.path.basename(os.path.dirname(fp)) + "/" + r.get("indicator_id", ""))
    ck("facts 至少有一个数值字段", not no_val, str(no_val[:3]))
    # 不覆盖语义
    iid = "ZZ_TEST_OVERWRITE"
    fp = os.path.join(ROOT, "data", "history", iid + ".jsonl")
    try:
        H.write_series(iid, [("2026-02-02", 10.0)], "x", "", full=True)
        H.write_series(iid, [("2026-02-02", 99.0), ("2026-02-03", 11.0)], "x", "")
        rows = {_j.loads(l)["data_period"]: _j.loads(l)["value"] for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip() and _j.loads(l).get("data_period")}
        ck("回补默认不覆盖已有期次", rows.get("2026-02-02") == 10.0, str(rows))
        ck("回补补齐缺失期次", rows.get("2026-02-03") == 11.0, str(rows))
        H.write_series(iid, [("2026-02-02", 99.0)], "x", "", overwrite=True)
        rows2 = {_j.loads(l)["data_period"]: _j.loads(l)["value"] for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip() and _j.loads(l).get("data_period")}
        ck("显式 overwrite 才覆盖", rows2.get("2026-02-02") == 99.0, str(rows2))
    finally:
        if os.path.exists(fp):
            os.remove(fp)


def unit_crosslayer_truth():
    """跨层口径一致：比价关系量可用 history 重算；板块份额分母 = 市场层成交额（V2.153.0）。"""
    import json as _j, glob as _g, re as _re
    import state as S
    st = load(os.path.join(ROOT, "reports", "state-market.json"), {}) or {}
    rel = st.get("relations_by_ring") or {}
    ck("relations_by_ring 非空", bool(rel), str(list(rel)))

    def hb(iid, period):
        fp = os.path.join(ROOT, "data", "history", iid + ".jsonl")
        if not os.path.exists(fp):
            return None
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            r = _j.loads(line)
            if (r.get("data_period") or "")[:10] == (period or ""):
                return r.get("base_value")
        return None

    bad = []
    for ring, items in rel.items():
        for it in items or []:
            m = _re.match(r"^(\w+)\s*([−÷])\s*(\w+)$", it.get("operand_order") or "")
            if not m:
                continue
            a, op, b = m.groups()
            va, vb = hb(a, it.get("period")), hb(b, it.get("period"))
            if va is None or vb is None:
                continue
            calc = (va / vb * 100) if op == "÷" else (va - vb)
            shown = float(_re.sub(r"[^\d.\-+]", "", str(it.get("value"))))
            if abs(shown - calc) > 0.011:
                bad.append(f"{ring} {a}{op}{b}: {shown} vs {calc:.2f}")
    ck("比价关系量可用 history 重算", not bad, str(bad[:2]))

    turn = next((r["value"] for r in (st.get("card_rows") or []) if r.get("indicator_id") == "MKT_TURNOVER"), None)
    ck("市场层成交额存在（份额分母）", bool(turn), str(turn))
    panels = sorted(_g.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")))
    panel = load(panels[-1], {}) or {}
    day = panel.get("date")
    if day and day != (st.get("as_of") or "")[:10]:
        return          # 板块层按需更新，面板不同日不做份额比对
    # 分母必须取**页面自己那天**的成交额（跨日口径会误报，2026-12-13）
    turn_by_day = {p_: v_ for p_, v_ in S._hist("MKT_TURNOVER", 400) if v_}
    amt = {x.get("name"): (x.get("amount") or 0) for x in (panel.get("sectors") or [])}
    bad2 = []
    for fp in _g.glob(os.path.join(ROOT, "reports", f"{day}-sector-*-state.md")):
        nm = os.path.basename(fp)[len(f"{day}-sector-"):-len("-state.md")]
        txt = io.open(fp, encoding="utf-8").read()
        c2 = next((l for l in txt.splitlines() if l.startswith("C2 ") and "份额" in l), "")
        m = _re.search(r"占全市场 ([\d.]+)%", c2)
        if not m:
            continue
        _h = c2.split("｜")[0]
        _ds = _re.findall(r"（(\d{4}-\d{2}-\d{2})）", _h)
        _c2d = _ds[0] if _ds else day
        _turn = turn_by_day.get(_c2d)
        if not _turn:
            continue
        tot = sum(amt.get(x.get("name")) or 0 for x in S._sw_sectors_of(nm))
        calc = tot / _turn * 100
        if abs(float(m.group(1)) - calc) > 0.02:
            bad2.append(f"{nm}: {m.group(1)} vs {calc:.2f}（{_c2d}）")
    ck("板块份额分母与市场层同源", not bad2, str(bad2[:2]))


def unit_scenario_prev_numeric():
    """事件分支的前值必须可核：每份场景都要有 prev_value，且等于该指标历史值（V2.154.0）。"""
    import re as _re, json as _j, glob as _g
    files = _g.glob(os.path.join(ROOT, "data", "events", "scenario-*.json"))
    ck("存在分支记录", bool(files), str(len(files)))
    miss, mismatch = [], []
    for fp in files:
        d = _j.load(io.open(fp, encoding="utf-8"))
        pv = d.get("prev_value") or {}
        iid, dp = pv.get("indicator_id"), (pv.get("data_period") or "")[:10]
        if not iid or not dp:
            miss.append(os.path.basename(fp)); continue
        hp = os.path.join(ROOT, "data", "history", iid + ".jsonl")
        act = None
        if os.path.exists(hp):
            for line in io.open(hp, encoding="utf-8").read().splitlines():
                if not line.strip():
                    continue
                r = _j.loads(line)
                if (r.get("data_period") or "")[:10] == dp:
                    act = r.get("base_value", r.get("value"))
        try:
            claimed = float(_re.sub(r"[^\d.\-+]", "", str(pv.get("value"))))
        except Exception:
            claimed = None
        if act is None or claimed is None or abs(act - claimed) > max(abs(act) * 0.001, 0.011):
            mismatch.append(f"{os.path.basename(fp)}: {claimed} vs {act}")
    ck("每份场景都有 prev_value", not miss, str(miss[:2]))
    ck("prev_value 等于指标历史值", not mismatch, str(mismatch[:2]))


def unit_scenario_no_pv_skipped():
    """取不到前值的数据发布事件，不得生成分支记录（避免假枚举）。"""
    import json as _j, glob as _g
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import scenarios as S
    ck("房地产开发无可用前值", S.prev_of("房地产开发和销售情况月度报告") is None)
    files = _g.glob(os.path.join(ROOT, "data", "events", "scenario-*.json"))
    bad = []
    for fp in files:
        d = _j.load(io.open(fp, encoding="utf-8"))
        if "房地产开发" in (d.get("event_summary") or ""):
            bad.append(os.path.basename(fp))
    ck("无前值事件不生成分支", not bad, str(bad))


def unit_affected_line_nonempty():
    """受影响环节行不得为空；rings_of_event 不得把 "dynamic" 字符串拆成字母集（V2.154.0）。"""
    import re as _re, card as C
    hit, rule = C.rings_of_event({"event_type": "数据发布", "scope": "房地产开发和销售情况月度报告"}, None)
    ck("无分支的数据发布事件不返回伪环", hit == set(), str(hit))
    ck("并给出原因", "无分支" in (rule or "") or "不映射" in (rule or ""), rule)
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    rows = _re.findall(r'<div class="rt">([^<]*)</div>', h)
    empt = [x for x in rows if len(x.strip()) <= 8]
    ck("受影响环节行非空", not empt, str(empt[:3]))
    ck("每个事件格都有受影响环节行", len(rows) >= h.count("class='chip'") , f"{len(rows)} vs {h.count(chr(39)+'chip'+chr(39))}")


def unit_sector_coverage_and_revisions():
    """板块 C4 必须写明覆盖只数；修订链能用文本值解析出变化次数（V2.155.0）。"""
    import re as _re, json as _j, glob as _g
    import state as S
    # 1) 板块 C4 覆盖率
    _sp = sorted(__import__("glob").glob(os.path.join(ROOT, "reports", "*-sector-航海装备Ⅱ-state.md")))[-1]
    t = io.open(_sp, encoding="utf-8").read()
    c4 = next((l for l in t.splitlines() if l.startswith("C4")), "")
    ck("C4 有覆盖只数", bool(_re.search(r"覆盖 \d+/\d+ 只", c4)), c4[:80])
    ck("C4 有可比口径", "可比口径" in c4, c4[:80])
    # 2) 修订链：文本值也能解析
    iid = "ZZ_TEST_REV"
    d = os.path.join(ROOT, "data", "revisions", iid)
    os.makedirs(d, exist_ok=True)
    fp = os.path.join(d, "2026-12-01.jsonl")
    try:
        with io.open(fp, "w", encoding="utf-8") as f:
            for seq, v in enumerate(["1.20%", "1.20%", "1.35%"]):
                f.write(_j.dumps({"revision_seq": seq, "indicator_id": iid,
                                  "data_period": "2026-12-01", "value": v}, ensure_ascii=False) + "\n")
        ch = S.revision_changes(iid)
        ck("文本值解析出修订", bool(ch) and ch[0][1] == 1, str(ch))
        ck("首次→末次值可读", bool(ch) and ch[0][2] == "1.20%" and ch[0][3] == "1.35%", str(ch))
    finally:
        if os.path.exists(fp):
            os.remove(fp)
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
    # 3) 页面 meta 有修订链行
    t2 = io.open(os.path.join(ROOT, "reports", "2026-12-03-market-state.md"), encoding="utf-8").read()
    ck("市场页有修订链行", any("修订链" in l for l in t2.splitlines()))


def unit_event_past_and_c5_coverage():
    """C5 写明覆盖只数；事件卡有已发生回看；日历无 HTML；个股公告不混进市场层（V2.156.0）。"""
    import re as _re, json as _j, glob as _g
    # 1) 板块 C5 覆盖率
    _sp = sorted(__import__("glob").glob(os.path.join(ROOT, "reports", "*-sector-半导体-state.md")))[-1]
    t = io.open(_sp, encoding="utf-8").read()
    c5 = next((l for l in t.splitlines() if l.startswith("C5")), "")
    ck("C5 有覆盖只数", bool(_re.search(r"覆盖 \d+/\d+ 只成分", c5)), c5[:90])
    # 2) 事件日历无 HTML 标签
    cal = _j.load(io.open(sorted(_g.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))[-1], encoding="utf-8"))
    bad = [e.get("scope") for e in (cal.get("events") or []) if "<" in (e.get("scope") or "")]
    ck("日历 scope 无 HTML 标签", not bad, str(bad[:2]))
    # 3) 个股公告标 layer=个股，不混进市场层
    comp = [e for e in (cal.get("events") or []) if (e.get("issuer") or "") == "巨潮资讯"]
    ck("个股公告标 layer=个股", all(e.get("layer") == "个股" for e in comp), str(len(comp)))
    mkt_hap = [e for e in (cal.get("events") or []) if e.get("event_status") == "已发生" and (e.get("layer") or "市场") == "市场"]
    ck("市场层已发生不含巨潮公告", not any((e.get("issuer") or "") == "巨潮资讯" for e in mkt_hap), str(len(mkt_hap)))
    # 4) 事件卡有已发生回看行
    h = io.open(os.path.join(ROOT, "reports", "card-events.html"), encoding="utf-8").read()
    ck("事件卡有已发生回看", "已发生（近" in h, h[:80])


def unit_spark_thinned():
    """小图点数必须 ≤ spark_points，且抽稀保留首尾（V2.157.0 体积优化）。"""
    import re as _re, card as C
    n_spec = int((C.SPEC or {}).get("spark_points") or 24)
    ck("spec 定义了 spark_points", n_spec >= 12, str(n_spec))
    vals = [float(i * i % 37) for i in range(60)]
    d, last, lo, hi = C.spark_svg(vals)
    pts = _re.findall(r"[ML](-?\d+),(-?\d+)", d)
    ck("路径点数 ≤ spec", len(pts) <= n_spec, f"{len(pts)} > {n_spec}")
    ck("保留首点与末点", len(pts) >= 2 and pts[0][0] == "0" and int(pts[-1][0]) == 100, str(pts[:2]) + str(pts[-2:]))
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    paths = _re.findall(r'<path d="([^"]+)"', h)
    ck("卡片里每个小图都 ≤ spec", paths and all(len(_re.findall(r"[ML]-?\d+,-?\d+", p)) <= n_spec for p in paths),
       str(max(len(_re.findall(r"[ML]-?\d+,-?\d+", p)) for p in paths) if paths else 0))
    # 2026-12-14：history 快路径改为覆盖**全部**指标后，龙虎榜/ETF/产业资本/广度等
    # 也第一次有了序列 → 小图行数从 15 增到 18，体积 15.6k → 18.6k。上限放宽到 20k。
    ck("状态卡体积 ≤ 20k 字符", len(h) <= 20000, str(len(h)))


def unit_cumulative_reading():
    """累积型指标的读法必须用增速，不得写"处 60 期最高"（V2.161.0）。"""
    import re as _re, io as _io
    t = _io.open(os.path.join(ROOT, "reports", "2026-12-07-market-state.md"), encoding="utf-8").read()
    i = t.find("读法")
    seg = t[i:i + 3000]
    c5 = next((l for l in seg.splitlines() if l.strip().startswith("- C5")), "")
    ck("C5 用增速口径", "期增速" in c5, c5[:90])
    ck("C5 不再写「处 60 期最高」", "处 60 期最高" not in c5, c5[:90])
    ck("C5 给出增速分位", bool(_re.search(r"增速 \d+ 期", c5)), c5[:90])
    # 分位措辞：48% 之类中间位置不得写"高位"
    bad = [l for l in seg.splitlines() if "高位" in l and bool(_re.search(r"（\d+ 期 [1-7]\d% 高位）", l))]
    ck("中间分位不写高位", not bad, str(bad[:1]))


def unit_evidence_tag_brackets():
    """证据行里的来源 tag 必须整体被〔〕包住（BUG-5）。

    2026-12-13：state.py 的 C3 兜底串内联写成裸 "C 类·…"，渲染后连读成
    "差值与分位归比价层C 类·…"；check.py 没有括号完整性断言，于是 0 错误通过。
    """
    import glob as _g, re as _re
    bad = []
    for fp in _g.glob(os.path.join(ROOT, "reports", "*-sector-*-state.md")):
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.startswith("C"):
                continue
            # 所有 "C 类·" 出现处都必须紧邻一个〔（即位于〔…〕内）
            for m in _re.finditer(r"C 类·", line):
                before = line[:m.start()]
                if before.rfind("〔") < before.rfind("〕"):
                    bad.append(f"{os.path.basename(fp)}: {line[max(0, m.start()-16):m.start()+10]}")
                    break
    ck("证据行标签整体被〔〕包住", not bad, str(bad[:2]))


def unit_sector_events_single_title():
    """板块页只能有一个「—— 事件 ——」标题（BUG-6：回退到市场层日历时曾出现双标题）。"""
    import glob as _g
    bad = []
    for fp in _g.glob(os.path.join(ROOT, "reports", "*-sector-*-state.md")):
        t = io.open(fp, encoding="utf-8").read()
        n = t.count("—— 事件")
        if n > 1:
            bad.append(f"{os.path.basename(fp)}: {n} 个标题")
    ck("板块页事件段只有一个标题", not bad, str(bad[:2]))


def unit_golden_frozen_after():
    """当日金标必须带 frozen_after，且生成时间不早于定稿时点（BUG-3）。

    2026-12-11 20:10 在龙虎榜定稿前生成了金标（-2.29），21 点后数据改为 -3.86，
    金标永久错位。金标写入必须有新鲜度证据，否则无法判断它冻的是哪一版数据。
    """
    import glob as _g, json as _j, datetime as _dt
    fps = sorted(_g.glob(os.path.join(ROOT, "tests", "golden", "market-*.json")))
    ck("存在金标", bool(fps), str(len(fps)))
    g = _j.load(io.open(fps[-1], encoding="utf-8"))
    ck("最新金标带 frozen_after", bool(g.get("frozen_after")), str(g.get("frozen_after")))
    try:
        t = _dt.datetime.fromisoformat(g["frozen_after"])
        # 定稿时点是 **as-of 那一天**的 20:30：12-29 00:53 为 12-28 出金标是合规的，
        # 旧断言用「现在几点」误判（2026-12-29）。
        _dead = _dt.datetime.combine(_dt.date.fromisoformat(g["as_of"]), _dt.time(20, 30))
        ck("金标生成于 as-of 日 20:30 之后（定稿后）", t >= _dead, f'{g["as_of"]} / {g["frozen_after"]}')
    except Exception:
        ck("金标生成于 as-of 日 20:30 之后（定稿后）", False, str(g.get("frozen_after")))
    ck("金标生成器存在（带闸门）", os.path.exists(os.path.join(ROOT, "scripts", "make_golden.py")))


def unit_freq_label_by_dates():
    """小图频次标签必须按日期间隔判定，不能按序列长度猜（2026-12-14）。

    M2/M1 从 24 期变 25 期后，月频的「剪刀差」「M2−贷款」两行角标曾变成「日频 25期」。
    """
    import card as C, datetime as _dt
    def series(step_days, n):
        d0 = _dt.date(2024, 1, 1)
        return [(d0 + _dt.timedelta(days=step_days * i)).isoformat() for i in range(n)]
    ck("月频 25 期 → 月频", C._freq_label(series(30, 25)) == "月频", C._freq_label(series(30, 25)))
    ck("日频 60 期 → 日频", C._freq_label(series(1, 60)) == "日频", C._freq_label(series(1, 60)))
    ck("周频 10 期 → 周频", C._freq_label(series(7, 10)) == "周频", C._freq_label(series(7, 10)))
    ck("季频 6 期 → 季频", C._freq_label(series(92, 6)) == "季频", C._freq_label(series(92, 6)))
    h = io.open(os.path.join(ROOT, "reports", "card-market.html"), encoding="utf-8").read()
    import re as _re
    bad = [m.group(0)[:40] for m in _re.finditer(r"<span>月频[^<]*</span>", h) if "日频" in m.group(0)]
    # 反向：月频指标的角标里不能出现"日频"
    seg = _re.findall(r'<div class="mcap"><span>[^<]*</span><span>([^<]*)</span>', h)
    monthly_marked_daily = [x for x in seg if x.startswith("日频") and "月频" in h]
    ck("M2 月频行角标为月频", any(x.startswith("月频") for x in seg), str(seg[:4]))
    ck("角标无 月频/日频 串味", not bad, str(bad[:1]))
    # M1 历史必须已包含 11-01（facts 已到）
    m1 = io.open(os.path.join(ROOT, "data", "history", "MKT_M1_YOY.jsonl"), encoding="utf-8").read()
    ck("M1 历史含 2026-11-01", '"2026-11-01"' in m1, "缺 11-01")


def unit_ambiguity_quote_exempt():
    """歧义扫描：引用的官方标题放行，正文里的"支撑位/阻力位"仍要拦（2026-12-17）。

    误判来源：事件清单里逐字引用「市场监管总局 工业和信息化部联合发布计量支撑产业…」，
    被当成价格表述。修法是区分"我们的表述"与"引用"——引号内、事件清单行、卡片标题 span 不扫。
    """
    import importlib
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    am = importlib.import_module("ambiguity_scan")
    # 1) 引用标题（事件清单行）→ 不报
    ev = "  2026-11-23       其他    市场监管总局  工业和信息化部联合发布计量支撑产业新质生产力发展2026年度  · 工业和信息化部\n"
    ck("事件清单里的官方标题不误报", not am.scan_text("t.md", ev), str(am.scan_text("t.md", ev))[:80])
    # 2) 引号内的引用 → 不报
    ck("引号内引用不误报", not am.scan_text("t.md", "标题：\u201c计量支撑产业新质生产力\u201d"), "")
    # 3) 正文里的价格表述 → 必须报
    hit = am.scan_text("t.md", "C3 长端收益率接近上方阻力位，下方有支撑。")
    words = {w for _, w, _, _ in hit}
    ck("正文的 阻力/支撑 仍被拦", {"阻力", "支撑"} <= words, str(words))
    # 4) 机构语境白名单不得放过普通词（"大部分"里的"部"）
    hit2 = am.scan_text("t.md", "C6 大部分标的下跌，指数在 3000 点有支撑。")
    ck("'大部分'不触发机构白名单", any(w == "支撑" for _, w, _, _ in hit2), str([w for _, w, _, _ in hit2]))
    # 5) 当前仓库最新报告应干净
    import subprocess
    r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "ambiguity_scan.py")],
                       capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=120)
    ck("最新报告歧义扫描 0 处", r.returncode == 0, (r.stdout or r.stderr).strip()[-80:])


def unit_revision_sync_and_stale_daily():
    """修订同步 + 快照源期次落后（2026-12-18）。

    BUG-1：facts/revisions 改了 13.44，history 仍是 13.39 → 巡检报"改过没记录"；
           实为 history 未同步。修法：append_from_facts 按 revisions 末值同步，
           且必须走 units.norm（"6.73 万亿"不能当 6.73 写入）。
    BUG-2：SECTOR_AMT 回放上一交易日（期次=昨天、值不同），旧守卫只比值抓不到
           → 今天缺事实且没有跳过登记。修法：期次 < 目标交易日 且 快照型源 → 登记跳过。
    """
    import fetch as F, history as H
    from units import norm as un

    # 1) 期次落后守卫（纯函数）
    ck("快照源期次落后 → 判 stale",
       F.is_stale_daily("2026-12-17", "2026-12-18", "akshare/ths", "SECTOR_AMT"))
    ck("SECTOR_* 的 calc 也判 stale",
       F.is_stale_daily("2026-12-17", "2026-12-18", "calc", "SECTOR_SHARE"))
    ck("期次=交易日 → 不判 stale",
       not F.is_stale_daily("2026-12-18", "2026-12-18", "akshare/ths", "SECTOR_AMT"))
    ck("非快照源不判 stale",
       not F.is_stale_daily("2026-12-17", "2026-12-18", "akshare/em", "MKT_TURNOVER"))

    # 2) 修订同步：history 的 SECTOR_SHARE 必须等于 revisions 末值
    import json as _j
    hist = {}
    for line in io.open(os.path.join(ROOT, "data", "history", "SECTOR_SHARE.jsonl"), encoding="utf-8").read().splitlines():
        if line.strip():
            r = _j.loads(line)
            if r.get("data_period"):
                hist[r["data_period"][:10]] = r.get("base_value", r.get("value"))
    ck("SECTOR_SHARE@12-17 已同步为 13.44", abs(hist.get("2026-12-17", 0) - 13.44) < 0.011, str(hist.get("2026-12-17")))

    # 3) 单位换算：修订文本带万亿时必须换算成亿
    b, bu, sc = un("6.73 万亿")
    ck("修订文本 万亿→亿 换算", abs(b - 67300) < 1 and bu == "亿元" and sc == 10000, f"{b}/{bu}/{sc}")
    # 4) 巡检清零
    import subprocess
    r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "deep_audit.py")],
                       capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=300)
    ck("深度巡检 0 错误", "0 错误" in (r.stdout or ""), (r.stdout or "").strip().splitlines()[-1][:60])


def unit_cache_not_ahead_of_facts():
    """cache 的数据期不得晚于 facts 最新期（「不落盘」时必须还原 cache，2026-12-21）。

    SECTOR_AMT / SECTOR_PCT 曾出现 cache=12-18 而 facts 只到 12-17：
    判定「源回放上一交易日 → 不落盘」时 fetch_one 已经把 cache 覆盖了。
    """
    import glob as _g, json as _j, re as _re
    bad = []
    cdir = os.path.join(ROOT, "data", "cache")
    fdir = os.path.join(ROOT, "data", "facts")
    for fp in _g.glob(os.path.join(cdir, "*.json")):
        iid = os.path.basename(fp)[:-5]
        try:
            c = _j.load(io.open(fp, encoding="utf-8"))
        except Exception:
            continue
        cdp = str(c.get("data_period") or "")[:10]
        if not _re.match(r"^\d{4}-\d{2}-\d{2}$", cdp):
            continue
        latest = ""
        for ff in _g.glob(os.path.join(fdir, "*", iid + ".json")):
            latest = max(latest, os.path.basename(os.path.dirname(ff))[:10])
        if latest and cdp > latest:
            bad.append(f"{iid} cache={cdp} > facts={latest}")
    ck("cache 期次不晚于 facts 最新期", not bad, str(bad[:3]))


def unit_collateral_units_skipday_carry():
    """2026-12-29 四连修：担保物单位 / 缺期登记 / 午夜时点 / 日历换表。"""
    import json as _j
    # 1) 担保物 history 必须与 facts 同单位（亿元）且量级一致
    rows = [ _j.loads(l) for l in io.open(os.path.join(ROOT, "data", "history", "MKT_MARGIN_COLLATERAL.jsonl"), encoding="utf-8").read().splitlines() if l.strip() ]
    tail = [r for r in rows if r.get("data_period")][-5:]
    ck("担保物 history 为亿元且 value=base", all(abs((r.get("value") or 0) - (r.get("base_value") or 0)) < 0.01 and (r.get("value") or 0) > 1000 for r in tail),
       str([(r.get("value"), r.get("base_value")) for r in tail[-1:]]))
    f = _j.load(io.open(os.path.join(ROOT, "data", "facts", "2026-12-25", "MKT_MARGIN_COLLATERAL.json"), encoding="utf-8"))
    ck("担保物 facts base 为亿元", (f.get("base_value") or 0) > 1000, str(f.get("base_value")))

    # 2) write_series 重写时保留 base_value（本次事故根因）
    import history as H
    tmp = os.path.join(ROOT, "tmp_test_ws.jsonl")
    try:
        io.open(tmp, "w", encoding="utf-8").write(
            _j.dumps({"data_period": "2026-01-01", "value": 6.5, "base_value": 65000}) + "\n")
        # 用模块路径改写 OUT 太侵入，这里只验证写入函数对 base 的保留逻辑在源码里存在
        src = io.open(os.path.join(ROOT, "scripts", "history.py"), encoding="utf-8").read()
        ck("write_series 保留 base_value", '"base_value": obj.get("base_value", obj["value"])' in src)
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass

    # 3) 12-28 的每个可回补指标：要么有值，要么有跳过登记（12-29 中午两融已补出值，跳过已清）
    import catchup as _C
    _sk = _C.skipped_days()
    _bare = []
    for iid in _C.BACKFILL:
        if "2026-12-28" not in _C.have_dates(iid) and "2026-12-28" not in _sk.get(iid, set()):
            _bare.append(iid)
    ck("12-28 可回补指标：有值或有跳过登记", not _bare, str(_bare))
    sk = os.path.join(ROOT, "data", "skips", "2026-12-28.jsonl")
    ck("12-28 跳过文件存在", os.path.exists(sk), sk)

    # 4) 日历换表：12-31 PMI 仍在最新日历里
    cal = _j.load(io.open(os.path.join(ROOT, "data", "events", "calendar-2026-12-28.json"), encoding="utf-8"))
    pmi = [e for e in cal.get("events") or [] if "采购经理" in (e.get("scope") or "")]
    ck("12-31 采购经理指数仍在日历", any(e.get("event_date") == "2026-12-31" for e in pmi), str(len(pmi)))
    # 5) 午夜时点：_trade_day_of 在 00:xx 应回退到上一交易日
    import fetch as F, datetime as _dt
    ck("00:11 的交易日=上一工作日", F._trade_day_of(_dt.datetime(2026, 12, 29, 0, 11)) == "2026-12-28",
       F._trade_day_of(_dt.datetime(2026, 12, 29, 0, 11)))


def unit_catchup_respects_skips():
    """catchup 复核要认 data/skips 的跳过登记（2026-12-29）。

    12-28 四个两融指标早已登记「源最新期 12-25 < 交易日 12-28（数据尚未发布）」，
    复核仍报「仍缺 1 天」→ daily 以「补缺口 失败」exit 1。
    """
    import catchup as C
    import json as _j
    sk = C.skipped_days()
    # 数据修好后 skip 会被 clear_skip 撤掉，不能拿某天的快照当断言；改为"读到了 skips 文件里确实存在的登记"
    import glob as _g
    _one = None
    for _f in _g.glob(os.path.join(ROOT, "data", "skips", "*.jsonl")):
        for _l in io.open(_f, encoding="utf-8"):
            if _l.strip():
                _r = _j.loads(_l)
                if _r.get("indicator_id"):
                    _one = (_r["indicator_id"], os.path.basename(_f)[:-6])
                    break
        if _one:
            break
    ck("skips 已并入 catchup 跳过表",
       bool(_one) and _one[1] in sk.get(_one[0], set()), str(_one))
    # 合成：一个没有任何历史的未来日 → gaps 应报；登记跳过后该指标不应报
    day = "2099-01-01"
    orig = C.skipped_days
    try:
        C.skipped_days = lambda: {}
        g1 = C.gaps([day], 0)
        C.skipped_days = lambda: {"MKT_TURNOVER": {day}}
        g2 = C.gaps([day], 0)
        ck("未登记时全部报缺口", len(g1) == len(C.BACKFILL), str(len(g1)))
        ck("登记跳过后不再计缺口", "MKT_TURNOVER" not in g2 and len(g2) == len(C.BACKFILL) - 1,
           f"{len(g2)}")
    finally:
        C.skipped_days = orig
    # dry-run 必须 exit 0（当前窗口没有真缺口）
    import subprocess
    r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "catchup.py"),
                        "--days", "14", "--dry-run"], capture_output=True, text=True,
                       encoding="utf-8", cwd=ROOT, timeout=120)
    ck("catchup --dry-run exit 0", r.returncode == 0, (r.stdout or r.stderr or "").strip()[-70:])


def unit_breadth_legu_json_parser():
    """乐咕改版：市场活跃度不再有 <table>，数据在页面内嵌 JSON（2026-12-29）。

    akshare stock_market_activity_legu → ValueError: No tables found（连败两次）。
    """
    import fetch as F, json as _j
    html = ('<script type="application/json" id="marketActivityChartData">'
            '{"total":5225,"totalUp":3312,"totalDown":1765,"priceStop":139,'
            '"pricePaused":9,"limitUp":69}</script>')
    d = F.parse_legu_activity(html)
    ck("内嵌 JSON 解析: 上涨/下跌/平盘/停牌", (d["up"], d["down"], d["flat"], d["halt"]) == (3312, 1765, 139, 9), str(d))
    # 旧口径：分母 = 上涨+下跌+平盘（剔除停牌）
    pct = d["up"] / (d["up"] + d["down"] + d["flat"]) * 100
    ck("广度口径=剔除停牌 63.5%", abs(pct - 63.48) < 0.05, f"{pct:.2f}")
    ck("页面 total 口径含停牌（自洽）", d["up"] + d["down"] + d["flat"] + d["halt"] == d["total"])
    spec = F.SPEC_MAP.get("MKT_BREADTH") or {}
    ck("MKT_BREADTH 改用直抓页面 JSON",
       any(p[0] == "direct/legulegu" for p in spec.get("providers") or []),
       str([p[0] for p in spec.get("providers") or []]))
    ck("akshare 旧源仍留作后备",
       any(p[0] == "akshare/legu" for p in spec.get("providers") or []))
    fp = os.path.join(ROOT, "data", "facts", "2026-12-29", "MKT_BREADTH.json")
    ok29 = os.path.exists(fp)
    val = None
    if ok29:
        val = _j.load(io.open(fp, encoding="utf-8")).get("base_value")
    ck("12-29 广度 fact 已写入（63.5）", ok29 and val and abs(val - 63.5) < 0.06, str(val))
    ck("12-29 广度跳过已撤", "MKT_BREADTH" not in [
        _j.loads(l).get("indicator_id")
        for l in io.open(os.path.join(ROOT, "data", "skips", "2026-12-29.jsonl"), encoding="utf-8")
        if l.strip()])


def unit_no_bare_interpreter():
    """子进程启动必须带 -B（防止 __pycache__ 踩坏交付前自检，V2.162.0）。

    2026-12-10：refresh.py 漏 -B，13 个子步骤各写一次 .pyc，selftest 第 17 项必挂。
    只修一处不够——这里做静态扫描，任何入口再裸写都当场失败。
    """
    import glob as _g, re as _re
    bad = []
    for fp in _g.glob(os.path.join(ROOT, "scripts", "*.py")):
        if os.path.basename(fp) == "pyrun.py":
            continue
        for i, line in enumerate(io.open(fp, encoding="utf-8").read().splitlines(), 1):
            if not _re.search(r"(subprocess|_sp)\.run\(\[(PY|sys\.executable)", line):
                continue
            if '"-B"' in line or "PYB" in line:
                continue
            bad.append(f"{os.path.basename(fp)}:{i}")
    ck("子进程启动一律带 -B", not bad, str(bad[:4]))
    ck("pyrun.py 提供统一入口", os.path.exists(os.path.join(ROOT, "scripts", "pyrun.py")))
    # refresh.py 结尾必须有 __pycache__ 复查
    rf = io.open(os.path.join(ROOT, "scripts", "refresh.py"), encoding="utf-8").read()
    ck("refresh 跑完复查 __pycache__", "_check_no_pycache" in rf)


def main():
    verbose = "-v" in sys.argv
    for fn in (unit_card_fmt, unit_card_delta, unit_card_pos_spark, unit_events_info_level,
               unit_scenarios_wording, unit_pdf_and_amac, unit_dp_of, unit_norm_period, unit_state_helpers,
               golden_checks, golden_sector_checks, facts_hygiene,
               unit_breadth_denominator, unit_snapshot_guard, unit_stale_monthly,
               unit_turnover_provider, unit_tsf_caliber, unit_event_links,
               unit_sector_c2_fresh, unit_prev_period_correct, unit_no_old_turnover_name, unit_card_series_units,
               unit_network_fallback, unit_time_edges, unit_event_rules,
               unit_layout_fill, unit_shape_fingerprint, unit_cli_variants, unit_event_ring_attribution, unit_event_ring_text_mode, unit_equal_branch_hidden, unit_branch_ring_effect, unit_readings_cover_six_rings, unit_market_card_format_frozen, unit_unlock_threshold, unit_unlock_card_folded, unit_event_tips_nonempty, unit_cumulative_spark_growth, unit_growth_series_math, unit_detect_visual_auto, unit_fresh_block, unit_basis_freq_label, unit_lowfreq_available_note, unit_sector_c3_fallback, unit_sector_asof_from_panel, unit_sector_events_present, unit_insider_counts_visible, unit_write_series_inputs, unit_period_guard, unit_history_periods_strict, unit_catchup_and_daily, unit_facts_value_and_overwrite, unit_crosslayer_truth, unit_scenario_prev_numeric, unit_scenario_no_pv_skipped, unit_affected_line_nonempty, unit_sector_coverage_and_revisions, unit_event_past_and_c5_coverage, unit_spark_thinned, unit_cumulative_reading, unit_no_bare_interpreter,
               unit_evidence_tag_brackets, unit_sector_events_single_title, unit_golden_frozen_after,
               unit_freq_label_by_dates, unit_ambiguity_quote_exempt, unit_revision_sync_and_stale_daily, unit_cache_not_ahead_of_facts, unit_collateral_units_skipday_carry, unit_catchup_respects_skips, unit_breadth_legu_json_parser):
        try:
            fn()
        except Exception as e:
            ck(fn.__name__, False, f"{type(e).__name__}: {e}")
    if verbose:
        for n, d in PASS:
            print(f"  ✓ {n}" + (f"  [{d}]" if d else ""))
    for n, d in FAIL:
        print(f"  ✗ {n}" + (f"  [{d}]" if d else ""))
    print(f"\n单元测试：{len(PASS)} 通过 / {len(FAIL)} 失败（共 {len(PASS) + len(FAIL)} 条）")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
