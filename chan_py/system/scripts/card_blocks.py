#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把两张卡转成 render_ui 的 html 块参数 —— **唯一交付通道**。

为什么必须有这个脚本（2026-12-09 事故）：
    用户："为何卡片显示的是源代码？"、"还是代码啊，为啥不能直接显示？"
    根因：本 GUI 的 Markdown 管道把 HTML **转义成纯文本**。所以
      · 卡片原文套 ```html 围栏 → 显示源码（第一次踩）
      · 卡片原文不套围栏直接贴 → 仍然显示源码（第二次踩）
    两次都不是卡片内容的问题，是**通道选错了**：卡片必须走 render_ui 的 html 块
    （沙箱 iframe，且注入了 --dsw-alias-* 主题变量，正是卡片 CSS 用的那套）。
    SKILL 里写了几轮的"原样粘贴 reports/card-*.html"在本 GUI 下**必然变成源码**。

本脚本负责把"贴出去"这件事也变成机械动作（人不再手拼 wrapper、不再估高度）：
    · 画框参数（height / zoom / wrapper）只从 data/card_frame.json 取；
    · 卡片原文逐字取自 reports/card-*.html，只做前后包裹，不改一个字符；
    · 校验：块可生成、长度 ≤ render_ui 上限、height 在 [120,800]、zoom ∈ (0,1]、
      wrapper 含 overflow:auto（结构性防裁切）、内层与卡片文件逐字相同。

用法：
    python scripts/card_blocks.py --check            # 只校验（selftest / 回归调用）
    python scripts/card_blocks.py --print            # 打印两块的外层壳与元信息（体积小，供粘贴）
    python scripts/card_blocks.py --emit market      # 打印整块 JSON（单块整体交付时用）
    python scripts/card_blocks.py --write            # 落盘 reports/blocks/*.block.json
    python scripts/card_blocks.py --check --quiet    # 只返回退出码
"""
import argparse
import glob
import hashlib
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRAME_FP = os.path.join(ROOT, "data", "card_frame.json")
CARDS = {
    "market": os.path.join(ROOT, "reports", "card-market.html"),
    "events": os.path.join(ROOT, "reports", "card-events.html"),
}
OUT_DIR = os.path.join(ROOT, "reports", "blocks")


def load_frame():
    with io.open(FRAME_FP, encoding="utf-8-sig") as f:
        return json.load(f)


def read_card(key):
    """返回 (原文, 原始字节)。

    必须按**原始字节**算 sha256：selftest.py 记录的 reports/card-hashes.json
    就是 `hashlib.sha256(open(...,'rb').read())`。若这里用文本模式读（会把 CRLF
    归一成 LF）就会算出第二个哈希，同一张卡两条路径 —— 台账第 3 类问题。
    """
    with io.open(CARDS[key], "rb") as f:
        raw = f.read()
    return raw.decode("utf-8"), raw


def _market_meta(inner):
    """as-of 与覆盖度取自落盘 JSON（不推断；取不到就留空）。"""
    meta = {"as_of": "", "coverage": "—"}
    fp = os.path.join(ROOT, "reports", "state-market.json")
    try:
        with io.open(fp, encoding="utf-8-sig") as f:
            j = json.load(f)
        meta["as_of"] = j.get("as_of") or ""
        meta["coverage"] = ((j.get("chain_coverage") or {}).get("text") or "—")
    except Exception:
        pass
    return meta


def _events_meta(inner):
    """月份/未来项数/显示项数从卡片自身的文案里读（卡片是权威产物）。"""
    month = ""
    m = re.search(r"<caption>\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*</caption>", inner)
    if m:
        month = "%s 年 %s 月" % (m.group(1), int(m.group(2)))
    future, shown = "", ""
    m = re.search(r"未来共\s*(\d+)\s*项，显示\s*(\d+)\s*项", inner)
    if m:
        future, shown = m.group(1), m.group(2)
    return {"month": month, "future": future, "shown": shown}


def build(key, cfg=None):
    """产出一块 render_ui 参数（dict）。纯拼接，不改卡片内容。"""
    cfg = cfg or load_frame()
    fr = (cfg.get("frames") or {}).get(key)
    if not fr:
        raise KeyError(f"card_frame.json 缺少 frames.{key}")
    inner, raw = read_card(key)
    wr = cfg.get("wrapper") or {}
    prefix = (wr.get("prefix") or "").format(zoom=fr["zoom"])
    suffix = wr.get("suffix") or ""
    html = prefix + inner + suffix
    sha = hashlib.sha256(raw).hexdigest()[:16]

    if key == "market":
        m = _market_meta(inner)
        title = (fr.get("title") or "").format(as_of=m["as_of"] or "—")
        subtitle = (fr.get("subtitle") or "").format(
            sha256=sha, chars=len(inner), coverage=m["coverage"])
    else:
        m = _events_meta(inner)
        title = (fr.get("title") or "").format(month=m["month"] or "—")
        subtitle = (fr.get("subtitle") or "").format(
            sha256=sha, chars=len(inner), future=m["future"] or "—", shown=m["shown"] or "—")

    return {
        "key": key,
        "block": {"type": "html", "height": fr["height"], "html": html},
        "title": title,
        "subtitle": subtitle,
        "icon": fr.get("icon") or "info",
        "meta": {
            "card_sha256": sha,
            "card_chars": len(inner),
            "html_chars": len(html),
            "height": fr["height"],
            "zoom": fr["zoom"],
            "prefix": prefix,
            "suffix": suffix,
            "inner": inner,
        },
    }


def validate(key, res, cfg=None):
    """返回问题清单；空列表 = 通过。每条都是可机械判定的事实。"""
    cfg = cfg or load_frame()
    lim = cfg.get("limits") or {}
    fr = (cfg.get("frames") or {}).get(key) or {}
    blk = res["block"]
    html = blk.get("html") or ""
    inner = res["meta"]["inner"]
    issues = []

    maxc = lim.get("max_html_chars", 20000)
    if len(html) > maxc:
        issues.append(f"{key}: html 长度 {len(html)} 超 render_ui 上限 {maxc}")
    h = blk.get("height")
    if not isinstance(h, int) or not (lim.get("min_height", 120) <= h <= lim.get("max_height", 800)):
        issues.append(f"{key}: height {h} 不在 [{lim.get('min_height',120)},{lim.get('max_height',800)}]")
    z = fr.get("zoom")
    if not isinstance(z, (int, float)) or not (0 < z <= 1):
        issues.append(f"{key}: zoom {z} 必须 ∈ (0,1]")
    pre, suf = res["meta"]["prefix"], res["meta"]["suffix"]
    if not html.startswith(pre):
        issues.append(f"{key}: 缺少规定的 wrapper 前缀")
    if not html.endswith(suf):
        issues.append(f"{key}: 缺少规定的 wrapper 后缀")
    if "overflow:auto" not in pre:
        # 结构性防裁切：zoom 估小了只会出现滚动条，不会丢内容
        issues.append(f"{key}: wrapper 必须含 overflow:auto（防裁切成源码级事故）")
    if html.startswith(pre) and html.endswith(suf) and suf:
        if html[len(pre):len(html) - len(suf)] != inner:
            issues.append(f"{key}: 内层与卡片文件不逐字相同（被改写/裁剪了）")
    if not res.get("title") or not res.get("subtitle"):
        issues.append(f"{key}: 缺 title/subtitle")
    if blk.get("type") != "html":
        issues.append(f"{key}: block type 必须是 html")
    return issues


def _print_blocks(cfg):
    total = 0
    for key in ("market", "events"):
        if not os.path.exists(CARDS[key]):
            print(f"<!-- {key}: 缺 {CARDS[key]}，先跑 scripts/card.py -->")
            total += 1
            continue
        res = build(key, cfg)
        m = res["meta"]
        issues = validate(key, res, cfg)
        print(f"=== {key} ===")
        print(f"  render_ui 调用参数：icon={res['icon']} place=answer")
        print(f"  title    = {res['title']}")
        print(f"  subtitle = {res['subtitle']}")
        print(f"  block    = type=html  height={m['height']}  zoom={m['zoom']}")
        print(f"  卡片原文 = {m['card_chars']} 字符  sha256={m['card_sha256']}  （逐字照抄，不许改）")
        print(f"  块总长   = {m['html_chars']} 字符（上限 {(cfg.get('limits') or {}).get('max_html_chars',20000)}）")
        print(f"  前缀     = {m['prefix']}")
        print(f"  后缀     = {m['suffix']}")
        print(f"  校验     = {'通过' if not issues else '失败：' + '；'.join(issues)}")
        print()
        total += len(issues)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验")
    ap.add_argument("--print", action="store_true", help="打印两块的外层壳与元信息")
    ap.add_argument("--emit", default="", help="打印某一块的整块 JSON（market/events）")
    ap.add_argument("--write", action="store_true", help="落盘 reports/blocks/*.block.json")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    try:
        cfg = load_frame()
    except Exception as e:
        print(f"✗ 读不到 data/card_frame.json：{type(e).__name__}: {e}")
        return 1

    keys = ("market", "events")
    missing = [k for k in keys if not os.path.exists(CARDS[k])]
    if missing:
        print(f"✗ 缺卡片文件：{missing}（先跑 python scripts/card.py）")
        return 1

    if a.emit:
        k = a.emit.strip()
        if k not in CARDS:
            print(f"✗ --emit 只接受 {'/'.join(keys)}")
            return 1
        res = build(k, cfg)
        issues = validate(k, res, cfg)
        if issues:
            print("✗ " + "；".join(issues))
            return 1
        print(json.dumps({
            "title": res["title"], "subtitle": res["subtitle"],
            "icon": res["icon"], "place": "answer",
            "blocks": [res["block"]],
        }, ensure_ascii=False))
        return 0

    bad = 0
    for k in keys:
        res = build(k, cfg)
        issues = validate(k, res, cfg)
        if issues:
            bad += 1
            print(f"  ✗ {k}: " + "；".join(issues))
        elif a.check and not a.quiet:
            m = res["meta"]
            print(f"  ✓ {k}: height={m['height']} zoom={m['zoom']} "
                  f"块 {m['html_chars']} 字符 · 卡片 sha256={m['card_sha256']}")

    if a.write and not bad:
        os.makedirs(OUT_DIR, exist_ok=True)
        for k in keys:
            res = build(k, cfg)
            fp = os.path.join(OUT_DIR, f"card-{k}.block.json")
            with io.open(fp, "w", encoding="utf-8") as f:
                json.dump({"title": res["title"], "subtitle": res["subtitle"],
                           "icon": res["icon"], "place": "answer",
                           "blocks": [res["block"]]}, f, ensure_ascii=False)
            if not a.quiet:
                print(f"  写入 {os.path.relpath(fp, ROOT)}")
        idx = {k: build(k, cfg)["meta"]["card_sha256"] for k in keys}
        with io.open(os.path.join(OUT_DIR, "index.json"), "w", encoding="utf-8") as f:
            json.dump({"frame_version": cfg.get("version"), "cards": idx}, f,
                      ensure_ascii=False, indent=2)

    if a.print or (not a.check and not a.write and not a.quiet):
        bad += _print_blocks(cfg)

    if bad:
        print(f"\n✗ 交付块校验失败 {bad} 处")
        return 1
    if not a.quiet:
        print("\n✓ 两块均可交付（走 render_ui 的 html 块，不要贴原文）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
