#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""深度巡检：三角一致性 + 全序列回放 + 单位 + 数据期 + 板块独立复算。

与 selftest.py 的分工：
  selftest.py —— 已知规则的机械校验（契约、回归、歧义）
  本文件     —— **主动找新 bug**：拿原始数据把 output 重算一遍，比对所有落盘层。

用法：python -B scripts/deep_audit.py [-v]
退出码：0 未发现异常 / 1 有异常
"""
import io
import os
import sys
sys.dont_write_bytecode = True   # 自检自身不许生成 __pycache__
import json
import glob
import re
import datetime as dt
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FINDINGS = []
C_INDEX = {}


def add(level, area, msg, detail=""):
    FINDINGS.append({"level": level, "area": area, "msg": msg, "detail": detail})


def load(fp, default=None):
    try:
        with io.open(fp, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def num(t):
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(t or ""))
    return float(m.group(0).replace(",", "")) if m else None


def facts_index():
    """{iid: [record...]} 按 data_period 升序。"""
    idx = {}
    for fp in glob.glob(os.path.join(ROOT, "data", "facts", "*", "*.json")):
        r = load(fp)
        if not r or not r.get("indicator_id"):
            continue
        d = os.path.basename(os.path.dirname(fp))
        if r.get("data_period") != d:
            add("ERROR", "facts", f"{r['indicator_id']} 的 data_period={r.get('data_period')} 与目录 {d} 不符")
        idx.setdefault(r["indicator_id"], []).append(r)
    for k in idx:
        idx[k].sort(key=lambda r: r.get("data_period") or "")
    return idx


def hist_index():
    idx = {}
    for fp in glob.glob(os.path.join(ROOT, "data", "history", "*.jsonl")):
        iid = os.path.basename(fp)[:-6]
        rows = []
        for x in io.open(fp, encoding="utf-8").read().splitlines():
            if not x.strip():
                continue
            try:
                r = json.loads(x)
            except Exception:
                add("ERROR", "history", f"{iid} 有无法解析的行")
                continue
            if r.get("data_period") and r.get("value") is not None:
                rows.append(r)
        rows.sort(key=lambda r: r["data_period"])
        idx[iid] = rows
    return idx


def cache_index():
    idx = {}
    for fp in glob.glob(os.path.join(ROOT, "data", "cache", "*.json")):
        r = load(fp)
        if isinstance(r, dict) and r.get("indicator_id"):
            idx[r["indicator_id"]] = r
    return idx


def check_triangle(F, H, C):
    """facts / history / cache 三方同日同值（金额用 base_value）。"""
    for iid in sorted(set(F) & set(H)):
        f_last = F[iid][-1]
        h_last = H[iid][-1]
        if f_last.get("data_period") != h_last.get("data_period"):
            # facts 已追到新期、history 没跟上 = **丢数据**（M1 曾因此停在 10-01 十天没人管）。
            # 只有 facts 落后于 history 才是正常的（history 有回补、facts 是当日快照）。
            _fp = str(f_last.get("data_period") or "")
            _hp = str(h_last.get("data_period") or "")
            _lvl = "ERROR" if _fp > _hp else "WARN"
            add(_lvl, "三角", f"{iid} 最新期不同：facts {_fp} vs history {_hp}"
                              + ("（history 缺期，需跑 history.py）" if _fp > _hp else ""))
            continue
        fv = f_last.get("base_value")
        hv = h_last.get("base_value", h_last.get("value"))
        if fv is None or hv in (None, 0):
            continue
        rel = abs(fv - hv) / abs(hv)
        if rel > 0.005:
            add("ERROR", "三角", f"{iid} facts={fv} vs history={hv} 差 {rel*100:.2f}%")
    # cache vs facts
    for iid, c in C.items():
        if iid not in F:
            add("WARN", "三角", f"{iid} 有 cache 但 facts 里没有")
            continue
        f_last = F[iid][-1]
        if c.get("data_period") != f_last.get("data_period"):
            add("WARN", "三角", f"{iid} cache 期 {c.get('data_period')} ≠ facts 期 {f_last.get('data_period')}")
            continue
        cv = num((c.get("current_state") or {}).get("数值"))
        fv_show = num((f_last.get("current_state") or {}).get("数值"))
        if cv is not None and fv_show is not None and abs(cv - fv_show) > max(abs(fv_show) * 1e-6, 1e-9):
            add("ERROR", "三角", f"{iid} cache={cv} vs facts 展示值={fv_show}")


def check_units(F, H):
    for iid, rows in F.items():
        r = rows[-1]
        if r.get("base_value") is None:
            add("ERROR", "单位", f"{iid} 缺 base_value")
        # history 与 facts 基础单位应一致
        if iid in H and H[iid]:
            hr = H[iid][-1]
            if "base_value" not in hr:
                add("WARN", "单位", f"{iid} history 缺 base_value")
            else:
                fv, hv = r.get("base_value"), hr["base_value"]
                if fv and hv and abs(fv - hv) / abs(hv) > 0.01:
                    add("WARN", "单位", f"{iid} facts/history base 差 {abs(fv-hv)/abs(hv)*100:.2f}%")


def check_periods(F, today=None):
    today = today or dt.date.today().isoformat()
    for iid, rows in F.items():
        for r in rows:
            dp = r.get("data_period") or ""
            if dp > today:
                add("ERROR", "数据期", f"{iid} 数据期 {dp} 在未来")
            if r.get("release_date") and r["release_date"] < dp:
                add("WARN", "数据期", f"{iid} release_date {r['release_date']} 早于数据期 {dp}")


SNAPSHOT_IIDS = {"MKT_TURNOVER", "MKT_BREADTH", "SECTOR_AMT_CONC", "MKT_MARGIN_BAL",
                 "MKT_MARGIN_COLLATERAL", "MKT_DR007", "MKT_CGB10Y", "MKT_MARGIN_BAL_SZ"}


def check_duplicate_values(H):
    """快照型日频序列连续两期完全相同 = 源可能在回放上日值。

    政策/月度指标（LPR、房价同比等）重复是常态，不报。
    """
    for iid in SNAPSHOT_IIDS & set(H):
        rows = H[iid]
        if len(rows) < 2:
            continue
        a, b = rows[-2], rows[-1]
        if a["value"] and b["value"] and abs(a["value"] - b["value"]) < 1e-12:
            # 只有「两期在同一天被抓到」才像回放；若两期各自在各自交易日被抓到，
            # 值相同是真的持平（DR007 连续 1.33 就是这种，2026-12-21 复核）。
            _obs = []
            for _r in (a, b):
                _fp = os.path.join(ROOT, "data", "facts", str(_r.get("data_period"))[:10], f"{iid}.json")
                try:
                    _obs.append(str(json.load(io.open(_fp, encoding="utf-8")).get("observation_time") or "")[:10])
                except Exception:
                    _obs.append("")
            if _obs[0] and _obs[1] and _obs[0] != _obs[1]:
                continue
            add("WARN", "序列", f"{iid} 最近两期完全相同（{a['data_period']} / {b['data_period']} = {a['value']}）")


def check_cache_age(F):
    """cache 的数据期不得落后超过 3 倍频率（否则就是"拿停更值冒充当前值"）。"""
    FREQ_M = {"日": 0.2, "月": 3, "季": 9}
    reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), {}) or {}
    import datetime as _dt
    for iid, c in C_INDEX.items():
        dp = c.get("data_period") or ""
        if not dp:
            continue
        freq = (reg.get(iid) or {}).get("frequency") or ""
        limit = FREQ_M.get(freq)
        if not limit:
            continue
        try:
            d0 = _dt.date.fromisoformat(dp)
        except Exception:
            continue
        months = (_dt.date.today().year - d0.year) * 12 + (_dt.date.today().month - d0.month)
        if months > limit and freq == "月":
            add("ERROR", "cache", f"{iid} cache 数据期 {dp} 落后 {months} 个月（>3），却仍留在 cache")
        if freq == "日":
            days = (_dt.date.today() - d0).days
            if days > 10:
                add("ERROR", "cache", f"{iid} cache 数据期 {dp} 落后 {days} 天（日频）")


def check_kind_unit(F):
    """value_kind 与实际值单位必须相容（ratio 却给亿元 = 口径错位）。"""
    reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), {}) or {}
    for iid, rows in F.items():
        r = rows[-1]
        kind = (reg.get(iid) or {}).get("value_kind") or ""
        txt = str((r.get("current_state") or {}).get("数值") or "")
        if kind == "ratio" and ("亿元" in txt or "万亿" in txt):
            add("ERROR", "口径", f"{iid} 标 ratio，但值是金额：{txt}")
        unit = (reg.get(iid) or {}).get("unit") or ""
        if kind == "level" and "%" in txt and unit not in ("U2", "U7"):
            add("WARN", "口径", f"{iid} 标 level（unit={unit}），但值是百分比：{txt}")


def check_state_pages():
    for fp in sorted(glob.glob(os.path.join(ROOT, "reports", "*-market-state.md")))[-3:]:
        t = io.open(fp, encoding="utf-8").read()
        if "```" not in t:
            add("ERROR", "页面", f"{os.path.basename(fp)} 没有代码块")
            continue
        body = t.split("```")[1]
        lines = [l for l in body.splitlines() if re.match(r"^C[1-6] ", l)]
        m = re.search(r"本次 (\d+) 条证据", body)
        if m and int(m.group(1)) != len(lines):
            add("ERROR", "页面", f"{os.path.basename(fp)} 声明 {m.group(1)} 条，实际 {len(lines)} 条")
        for l in lines:
            if "｜依据：" not in l or "｜边界：" not in l:
                add("ERROR", "页面", f"{os.path.basename(fp)} 证据行结构不全：{l[:60]}")
        # 数据期不得晚于页面 as-of
        asof = re.search(r"as-of (\d{4}-\d{2}-\d{2})", t)
        if asof:
            for l in lines:
                for d in re.findall(r"（(\d{4}-\d{2}-\d{2})\*?）", l):
                    if d > asof.group(1):
                        add("ERROR", "页面", f"{os.path.basename(fp)} 引用未来日期 {d}")


def check_cards():
    for name in ("card-market.html", "card-events.html"):
        fp = os.path.join(ROOT, "reports", name)
        if not os.path.exists(fp):
            add("WARN", "卡片", f"{name} 不存在")
            continue
        h = io.open(fp, encoding="utf-8").read()
        if re.search(r"\bMKT_[A-Z0-9_]{3,}", h):
            add("ERROR", "卡片", f"{name} 露出裸指标 id")
        if re.search(r"(NaN|None|nan|Infinity)", h):
            add("ERROR", "卡片", f"{name} 出现 NaN/None")
        if name != "card-market.html":
            continue
        st = load(os.path.join(ROOT, "reports", "state-market.json"), {}) or {}
        for r in (st.get("card_rows") or []):
            v = r.get("value")
            if v is None:
                continue
            cands = {f"{v}", f"{v:.2f}", f"{v:.0f}", f"{v:,.2f}", f"{v:,.0f}", f"{abs(v):,.0f}"}
            if not any(c in h for c in cands):
                add("WARN", "卡片", f"{name} 未出现 {r['label']} 的值 {v}")


def check_sectors():
    import state as S
    for name in ("半导体", "医药", "银行"):
        try:
            as_of, body, sec = S.build_sector("traceable", name)
        except Exception as e:
            add("ERROR", "板块", f"{name} 板块层构建失败：{type(e).__name__}: {e}")
            continue
        lines = [l for l in body.splitlines() if re.match(r"^C[1-6] ", l)]
        add("INFO", "板块", f"{name} 产出 {len(lines)} 条（as-of {as_of}）")
        # C2 份额必须用最新日期的成交额
        c2 = [l for l in lines if l.startswith("C2 ")]
        if c2 and "份额" in c2[0]:
            # 只在「状态词」段找当期日期：期次==as-of 时按规则不写日期，
            # 从整行抓第一个日期会抓到「上一期（…）」，把正确页面误判成落后。
            _head2 = c2[0].split("｜")[0]
            ds = re.findall(r"（(\d{4}-\d{2}-\d{2})）", _head2)
            _c2_day = ds[0] if ds else as_of
            if _c2_day < as_of:
                gap = (dt.date.fromisoformat(as_of) - dt.date.fromisoformat(_c2_day)).days
                if gap >= 3:
                    add("ERROR", "板块", f"{name} C2 份额用 {_c2_day} 的数据，落后 as-of {gap} 天")


def _check_compare_recompute():
    """比价层独立复算：relations_by_ring 的每条都必须能用 history 实数重算出来。

    意义：状态行与比价行若来自不同分母/不同精度，会出现"一边说收缩、一边说变紧"的
    自相矛盾结论（2026-12-03 实测融资÷担保物差 0.02pp：facts 文本取整 vs history 实数）。
    """
    st = load(os.path.join(ROOT, "reports", "state-market.json"), {}) or {}
    rel = st.get("relations_by_ring") or {}
    if not rel:
        add("WARN", "比价", "state-market.json 无 relations_by_ring")
        return
    def hb(iid, period):
        fp = os.path.join(ROOT, "data", "history", f"{iid}.jsonl")
        if not os.path.exists(fp):
            return None
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if (r.get("data_period") or "")[:10] == (period or ""):
                v = r.get("base_value")
                return v if isinstance(v, (int, float)) else None
        return None
    n = 0
    for ring, items in rel.items():
        for it in items or []:
            order = it.get("operand_order") or ""
            shown = str(it.get("value") or "")
            per = it.get("period") or ""
            m = re.match(r"^(\w+)\s*([−÷-])\s*(\w+)$", order)
            if not m:
                continue
            a, op, b = m.group(1), m.group(2), m.group(3)
            va, vb = hb(a, per), hb(b, per)
            if va is None or vb is None:
                continue
            n += 1
            if op == "÷":
                calc, unit = va / vb * 100, "%"
            else:
                calc, unit = va - vb, "pp"
            try:
                got = float(re.sub(r"[^\d.\-+]", "", shown))
            except Exception:
                continue
            if abs(got - calc) > 0.011:
                add("ERROR", "比价", f"{ring} {a}{op}{b} 落盘 {shown} vs 复算 {calc:.2f}{unit}（{per}）")
    add("INFO", "比价", f"独立复算 {n} 条关系量")


def _check_sector_share():
    """板块 C2 份额：**按页面自己的日期**复算，并把"落后"与"算错"分开报。

    2026-12-13 教训（BUG-2）：原先拿 as-of 当日的成交额去复算 data_period=12-07 的落盘值，
    跨日口径错配，同一根因被计成 11 条"数值不符"。现在：
      · 页面 C2 的日期 < 面板日 → 记 1 条「落后」，归因到"历史序列未回补"，不再复算数值；
      · 日期 == 面板日 → 用**该日**成交额复算，超出容差才报「数值不符」。
    """
    import state as S
    panels = sorted(glob.glob(os.path.join(ROOT, "data", "sw", "daily", "*.json")))
    if not panels:
        return
    panel = load(panels[-1], {}) or {}
    day = panel.get("date") or os.path.basename(panels[-1])[:10]
    amt = {x.get("name"): (x.get("amount") or 0) for x in (panel.get("sectors") or [])}
    # 市场层成交额按日期取（历史序列），否则跨日必然错
    turn_by_day = {p: v for p, v in S._hist("MKT_TURNOVER", 400) if v}
    stale, mismatch, mism_detail, checked = [], [], [], 0
    for fp in glob.glob(os.path.join(ROOT, "reports", "*-sector-*-state.md")):
        nm = os.path.basename(fp)
        m_day = re.match(r"^(\d{4}-\d{2}-\d{2})-sector-(.+)-state\.md$", nm)
        if not m_day:
            continue
        page_day, sector = m_day.group(1), m_day.group(2)
        if page_day < day:
            continue                      # 旧页（已被归档机制淘汰的）不参与
        t = io.open(fp, encoding="utf-8").read()
        c2 = next((l for l in t.splitlines() if l.startswith("C2 ")), "")
        m = re.search(r"占全市场 ([\d.]+)%", c2)
        if not m:
            continue
        page = float(m.group(1))
        # C2 行的**当期**日期只在「状态词」后面，且「期次==as-of 时不写日期」是既定规则；
        # 不能从整行抓第一个日期——那会抓到「上一期（2026-12-07）」，把正确页面误判成落后。
        _head = c2.split("｜")[0]
        m_o = re.search(r"（(\d{4}-\d{2}-\d{2})）", _head)
        c2_day = m_o.group(1) if m_o else page_day
        if c2_day < day:
            stale.append(f"{sector}({c2_day})")
            continue
        turn = turn_by_day.get(c2_day)
        if not turn:
            continue
        members = [x.get("name") for x in S._sw_sectors_of(sector)]
        total_amt = sum(amt.get(k) or 0 for k in members)
        calc = total_amt / turn * 100
        checked += 1
        if abs(page - calc) > 0.02:
            mismatch.append(f"{sector} {page}/{calc:.2f}")
            mism_detail.append(f"{sector} 落盘 {page}% vs 复算 {calc:.2f}%（{c2_day}，分母 {turn:.0f} 亿）")
    if stale:
        add("ERROR", "板块", f"C2 份额停在 {stale[0].split('(')[-1][:-1]}，落后面板日 {day}："
                             f"{len(stale)} 个板块（历史序列未回补完）→ 归因 BUG-1，数值不复算")
    for d in mism_detail:
        add("ERROR", "板块", "C2 " + d)
    add("INFO", "板块", f"份额同日复算 {day}：可比 {checked} 个，数值不符 {len(mismatch)} 个，落后 {len(stale)} 个")


def _check_scenario_semantics():
    """事件分支的数值语义：分支里引用的"前值"必须等于该指标真实最新值。

    意义：文本里写"制造业 PMI 从 49.40 上行"，如果 49.40 与最新公布值不符，
    读者会基于错的前提理解整条分支——格式校验抓不到这种错（2026-12-03 新增）。
    """
    def hist_series(iid):
        fp = os.path.join(ROOT, "data", "history", f"{iid}.jsonl")
        out = {}
        if not os.path.exists(fp):
            return out
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            dp = (r.get("data_period") or "")[:10]
            v = r.get("base_value", r.get("value"))
            if dp and isinstance(v, (int, float)):
                out[dp] = v
        return out

    files = glob.glob(os.path.join(ROOT, "data", "events", "scenario-*.json"))
    n = 0
    for fp in files:
        try:
            d = json.load(io.open(fp, encoding="utf-8"))
        except Exception:
            continue
        name = os.path.basename(fp)
        pv = d.get("prev_value") or {}
        iid, dp = pv.get("indicator_id"), (pv.get("data_period") or "")[:10]
        if not iid or not dp:
            add("ERROR", "事件", f"{name} 缺 prev_value（分支没有可核前值）")
            continue
        h = hist_series(iid)
        actual = h.get(dp)
        try:
            claimed = float(re.sub(r"[^\d.\-+]", "", str(pv.get("value"))))
        except Exception:
            claimed = None
        n += 1
        if actual is None:
            add("ERROR", "事件", f"{name} 前值期 {dp} 在 {iid} 历史中不存在")
        elif claimed is not None and abs(actual - claimed) > max(abs(actual) * 0.001, 0.011):
            add("ERROR", "事件", f"{name} 前值与历史不符：{iid}@{dp} 分支写 {claimed} / 历史 {actual}")
        day = (d.get("event_summary") or "")[:10]
        if day and dp >= day:
            add("ERROR", "事件", f"{name} 前值期 {dp} 不早于事件日 {day}")
        for o in d.get("possible_outcomes") or []:
            note = o.get("impact_note") or ""
            m = re.search(r"从\s*([-\d.]+)%?\s*(?:上行|下行|维持)", note) or \
                re.search(r"维持\s*([-\d.]+)%?", note)
            if m and claimed is not None:
                t = float(m.group(1))
                if abs(t - claimed) > max(abs(claimed) * 0.001, 0.011):
                    add("ERROR", "事件", f"{name} 分支文本数字 {t} ≠ 前值 {claimed}（{o.get('observable_flag')}）")
            if not (o.get("affected_indicators") or []):
                add("ERROR", "事件", f"{name} 分支缺受影响指标")
    add("INFO", "事件", f"分支前值可核 {n}/{len(files)} 份")


def _check_revision_chain():
    """history 的变更必须留下修订记录：末次修订值 ≠ history 值 → ERROR。

    意义：V2.152.0 修过"回补覆盖权威值"，但如果只修写入而不查结果，
    下一次仍可能悄悄改掉某个数。这条把"改过必须有记录"变成硬约束。
    """
    import re as _re
    n = 0
    for d in sorted(glob.glob(os.path.join(ROOT, "data", "revisions", "*"))):
        iid = os.path.basename(d)
        hp = os.path.join(ROOT, "data", "history", f"{iid}.jsonl")
        if not os.path.exists(hp):
            continue
        h = {}
        for line in io.open(hp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            dp = (r.get("data_period") or "")[:10]
            v = r.get("base_value", r.get("value"))
            if dp and isinstance(v, (int, float)):
                h[dp] = v
        for fp in glob.glob(os.path.join(d, "*.jsonl")):
            per = os.path.basename(fp)[:-6]
            if per not in h:
                continue
            last = None
            for line in io.open(fp, encoding="utf-8").read().splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                txt = str(r.get("value")).replace(",", "")
                m = _re.search(r"[-+]?\d+(?:\.\d+)?", txt)
                if not m:
                    continue
                _v = float(m.group(0))
                # 修订记录里存的是原单位文本（"6.83 万亿"），history 存的是亿元基数：
                # 含"万亿"要 ×10000 才能比（否则 6.83 vs 68340 全被误判为"改过没记录"）
                if "万亿" in txt:
                    _v *= 10000.0
                last = _v
            if last is None:
                continue
            n += 1
            if abs(last - h[per]) > max(abs(h[per]) * 0.002, 0.02):
                # 措辞要分清两种：修订记录在、只是 history 没同步（本次 SECTOR_SHARE）；
                # 还是根本没有修订记录（那才是"改过没记录"）。
                _has_rev = bool([l for l in io.open(fp, encoding="utf-8").read().splitlines() if l.strip()])
                add("ERROR", "修订",
                    f"{iid}@{per} history={h[per]} ≠ revisions 末值 {last}"
                    + ("（revisions 已记，history 未同步 → 跑 history.py）" if _has_rev
                       else "（改过但没记录）"))
    add("INFO", "修订", f"修订链核对 {n} 个期次")


def check_events():
    cals = sorted(glob.glob(os.path.join(ROOT, "data", "events", "calendar-*.json")))
    if not cals:
        add("WARN", "事件", "没有日历文件")
        return
    cal = load(cals[-1], {}) or {}
    evs = cal.get("events") or []
    fut = [e for e in evs if e.get("event_status") == "未来预定"]
    hap = [e for e in evs if e.get("event_status") == "已发生"]
    add("INFO", "事件", f"日历 {os.path.basename(cals[-1])}：未来 {len(fut)} · 已发生 {len(hap)}")
    for e in fut:
        if (e.get("event_date") or "") < (cal.get("as_of") or ""):
            add("ERROR", "事件", f"未来事件日期 {e.get('event_date')} 早于 as-of {cal.get('as_of')}")
    for e in evs:
        if not e.get("source_link"):
            add("WARN", "事件", f"{e.get('event_date')} {e.get('scope','')[:20]} 无官方链接")
    # 央行到期：未来 5 天内应至少有一条
    soon = [e for e in fut if "逆回购" in (e.get("scope") or "")]
    add("INFO", "事件", f"逆回购到期事件 {len(soon)} 条")


def check_docs():
    sk = io.open(os.path.join(ROOT, "dist", "market-state", "SKILL.md"), encoding="utf-8").read()
    reg = load(os.path.join(ROOT, "dist", "market-state", "references", "registry.json"), {}) or {}
    ledger = io.open(os.path.join(ROOT, "docs", "12_数据源台账.md"), encoding="utf-8").read()
    m = re.search(r"(\d+) 个指标", ledger)
    if m and int(m.group(1)) != len(reg):
        add("ERROR", "文档", f"台账写 {m.group(1)} 个指标，注册表 {len(reg)} 个")
    for pat, label in ((r"(\d+) 条历史坑断言", "回归条数"), (r"(\d+) 条", "条数")):
        mm = re.search(pat, sk)
        if mm:
            add("INFO", "文档", f"SKILL 提到{label}：{mm.group(1)}")
            break
    if "124 个" in sk and "131 个" not in sk:
        add("WARN", "文档", "SKILL 仍只写 124 个板块（实际 131 个）")


def replay_days(n=3):
    days = sorted({os.path.basename(fp)[:10] for fp in glob.glob(os.path.join(ROOT, "reports", "state-history", "*.json"))})[-n:]
    for d in days:
        r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "state.py"),
                            "--layer", "market", "--as-of", d, "--json"],
                           capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=180)
        try:
            j = json.loads(r.stdout)
        except Exception:
            add("ERROR", "回放", f"{d} 回放失败：{(r.stderr or '')[-60:]}")
            continue
        cov = (j.get("chain_coverage") or {}).get("text")
        add("INFO", "回放", f"{d} 覆盖 {cov}")
        for l in j.get("lines") or []:
            if (l.get("period") or "") > d:
                add("ERROR", "回放", f"{d} 引用了未来期 {l.get('period')}")


def _auto_cumulative():
    """未登记但序列单调 → 会被自动按增速画；提示补登记，保证口径可追溯。"""
    import sys as _s
    _s.path.insert(0, os.path.join(ROOT, "scripts"))
    import card as C
    out = []
    for fp in sorted(os.listdir(os.path.join(ROOT, "data", "history"))):
        if not fp.endswith(".jsonl"):
            continue
        iid = fp[:-6]
        if C._registered(iid):
            continue
        vals = [x["value"] for x in (C.series(iid, 60) or []) if x.get("value") is not None]
        if C.detect_visual(iid, vals)[0] == "增速":
            out.append(iid)
    return out


def _facts_history_divergence():
    """facts vs history 同日数值不一致（相对差 >0.5%）。

    意义：history 是展示与分位的来源，facts 是审计台账；两者同日不同值说明
    某一方被覆盖或口径不同（2026-12-03：DR007 被 FDR007 覆盖；成交额 facts 残留旧口径）。
    单位换算取整（如 15.82 万亿 → 158200）不算问题，故用 0.5% 容差并忽略 |diff|<1。
    """
    out = []
    for fp in glob.glob(os.path.join(ROOT, "data", "facts", "*", "*.json")):
        try:
            r = json.load(io.open(fp, encoding="utf-8"))
        except Exception:
            continue
        iid, dp = r.get("indicator_id"), (r.get("data_period") or "")[:10]
        fv = r.get("base_value") if r.get("base_value") is not None else r.get("value")
        if fv is None or not re.match(r"^\d{4}-\d{2}-\d{2}$", dp):
            continue
        hp = os.path.join(ROOT, "data", "history", f"{iid}.jsonl")
        if not os.path.exists(hp):
            continue
        for line in io.open(hp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            try:
                h = json.loads(line)
            except Exception:
                continue
            if (h.get("data_period") or "")[:10] != dp:
                continue
            hv = h.get("base_value") if h.get("base_value") is not None else h.get("value")
            if hv is None:
                break
            try:
                d = abs(float(hv) - float(fv))
            except Exception:
                break
            if d > 1 and d / max(abs(float(fv)), 1e-9) > 0.005:
                out.append((iid, dp, float(hv), float(fv)))
            break
    return out


AUDIT_FROM = "2026-12-03"


def _untraceable_history(days=90):
    """history 里最近 N 天的行，必须能在 facts 或 revisions 找到来源（可追溯性）。

    2026-12-03 事故：MKT_ELEC_YOY 的 2026-10-01 行既无 facts 也无 revisions，
    来路不明（疑为早期回补误写），却参与了分位计算。
    """
    import datetime as _dt
    cutoff = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
    out = []
    for fp in glob.glob(os.path.join(ROOT, "data", "history", "*.jsonl")):
        iid = os.path.basename(fp)[:-6]
        for line in io.open(fp, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            dp = (r.get("data_period") or "")[:10]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", dp) or dp < cutoff:
                continue
            if os.path.exists(os.path.join(ROOT, "data", "facts", dp, f"{iid}.json")):
                continue
            if os.path.exists(os.path.join(ROOT, "data", "revisions", iid, f"{dp}.jsonl")):
                continue
            if r.get("source"):
                continue           # 回补行带来源标记（legacy 行已显式声明来源未记录）
            if dp < AUDIT_FROM:
                continue           # 审计起点之前的历史行不追溯
            out.append((iid, dp, r.get("value")))
    return out


def main():
    verbose = "-v" in sys.argv
    F, H, C = facts_index(), hist_index(), cache_index()
    global C_INDEX
    C_INDEX = C
    check_triangle(F, H, C)
    check_units(F, H)
    check_periods(F)
    check_cache_age(F)
    check_kind_unit(F)
    check_duplicate_values(H)
    check_state_pages()
    check_cards()
    try:
        check_sectors()
    except Exception as e:
        add("ERROR", "板块", f"板块巡检异常：{type(e).__name__}: {e}")
    check_events()
    check_docs()
    for iid, dp, v in _untraceable_history():
        add("WARN", "溯源", f"history 行无审计溯源 {iid} {dp}={v}（既无 facts 也无 revisions）")
    _check_revision_chain()
    _check_scenario_semantics()
    _check_compare_recompute()
    _check_sector_share()
    _div = _facts_history_divergence()
    for iid, dp, hv, fv in _div:
        add("ERROR", "三角", f"facts 与 history 同日不一致 {iid} {dp}：history {hv} vs facts {fv}")
    replay_days(3)

    errs = [f for f in FINDINGS if f["level"] == "ERROR"]
    warns = [f for f in FINDINGS if f["level"] == "WARN"]
    infos = [f for f in FINDINGS if f["level"] == "INFO"]
    if verbose:
        for f in infos:
            print(f"  · {f['area']}: {f['msg']}")
    for f in errs:
        print(f"  ✗ [{f['area']}] {f['msg']}" + (f"  ({f['detail']})" if f["detail"] else ""))
    for f in warns:
        print(f"  ! [{f['area']}] {f['msg']}" + (f"  ({f['detail']})" if f["detail"] else ""))
    print(f"\n深度巡检：{len(errs)} 错误 / {len(warns)} 警告 / {len(infos)} 信息")
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main())
