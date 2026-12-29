import os
import time
import json
import re
import requests
from typing import List, Tuple, Optional
import datetime
from bs4 import BeautifulSoup
from openai import OpenAI
from zai import ZhipuAiClient
import baostock as bs

# -------------------- 环境变量 --------------------
DASHSCOPE_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "").strip()
ZHIPU_API_KEY = os.environ.get("ZHIPU_API_KEY", "").strip()
CONFIG_FILE = "ai_filter_config.json"
URL_FIX_TIMEOUT = 20  # 秒，URL 维护类调用上限（短 prompt，快速失败）

if not DASHSCOPE_API_KEY:
    raise ValueError("请设置环境变量 DASHSCOPE_API_KEY")
if not ZHIPU_API_KEY:
    raise ValueError("请设置环境变量 ZHIPU_API_KEY")

# -------------------- 加载外部配置（缺失即系统问题，直接报错） --------------------
with open(CONFIG_FILE, "r", encoding="utf-8") as f:
    config = json.load(f)

try:
    LLM_CALL_TIMEOUT = int(config.get("llm_call_timeout_seconds", 60))
    if LLM_CALL_TIMEOUT <= 0:
        raise ValueError
except (TypeError, ValueError):
    LLM_CALL_TIMEOUT = 60  # 秒，单次模型调用上限（客户端级，同时禁用 SDK 自动重试）
    print(f"[WARN] llm_call_timeout_seconds 非法，回退默认 {LLM_CALL_TIMEOUT}s")

# 千问模型名单（配置驱动，顺序=从强到弱降级链）；名单为空 → 直接走智谱兜底
QWEN_MODEL_LIST = [str(m) for m in config.get("qwen_model_list", [])]
ZHIPU_MODEL = str(config["zhipu_model"]).strip()  # 智谱兜底模型（配置驱动，缺 key 直接报错）

zhipu_client = ZhipuAiClient(api_key=ZHIPU_API_KEY,
                             timeout=LLM_CALL_TIMEOUT, max_retries=0)

# 阿里百炼 OpenAI 兼容端点（旧版 Generation 端点未路由新版 qwen 模型）
dashscope_client = OpenAI(api_key=DASHSCOPE_API_KEY,
                          base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                          timeout=LLM_CALL_TIMEOUT, max_retries=0)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}
SSE_HEADERS = {
    **HEADERS,
    "Referer": "https://www.sse.com.cn/"
}

# 高风险关键词（仅用于在前端提示中醒目显示，不作为过滤依据）
RISK_FLAGS = [
    "留置", "立案调查", "立案", "纪律审查", "监察调查",
    "责令改正", "监管警示", "出具警示函", "通报批评", "公开谴责",
    "无法表示意见", "否定意见", "财务造假", "ST", "*ST"
]

# 网络重试
MAX_RETRIES = 2
RETRY_BACKOFF = 1.5  # 秒

# -------------------- baostock 金融数据工具 --------------------
def _fs(value):
    try:
        return float(value) if value not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _query_annual_profit(code_bs, start_year, debug=False):
    """取最近一期「已披露」年报：返回 (year, net_profit, revenue, total_share)。

    不能在 1 月固定查 current_year-1 的 Q4：那时上一年的年报还没披露，
    baostock 返回空 → 规则③/⑫ 每年年初会整段失灵。这里向前找最多 3 年。
    """
    for year in range(start_year, start_year - 3, -1):
        try:
            rs = bs.query_profit_data(code=code_bs, year=year, quarter=4)
            row = None
            while (rs.error_code == '0') & rs.next():
                row = rs.get_row_data()
                break
            if row:
                return (year,
                        _fs(row[6]) if len(row) > 6 else None,
                        _fs(row[8]) if len(row) > 8 else None,
                        _fs(row[9]) if len(row) > 9 else None)
        except Exception as e:
            if debug:
                print(f"  [!] baostock {year} 年报利润表查询失败: {e}")
    return None, None, None, None


def _query_latest_total_share(code_bs, current_year, debug=False):
    """最新一期季报的 totalShare（年报的总股本可能已因回购/增发而过期）。"""
    today = datetime.date.today()
    cands = []
    for y in (current_year, current_year - 1):
        for q in (3, 2, 1):
            m = q * 3
            end = datetime.date(y, m + 1, 1) - datetime.timedelta(days=1) if m < 12 else datetime.date(y, 12, 31)
            if end <= today:          # 还没结束的季度不用去问（1月会空查 3 次）
                cands.append((y, q))
    cands = sorted(set(cands), reverse=True)
    for y, q in cands:
        try:
            rs = bs.query_profit_data(code=code_bs, year=y, quarter=q)
            row = None
            while (rs.error_code == '0') & rs.next():
                row = rs.get_row_data()
                break
            if row and len(row) > 9:
                share = _fs(row[9])
                if share:
                    return share
        except Exception as e:
            if debug:
                print(f"  [!] baostock {y}Q{q} 总股本查询失败: {e}")
    return None


_BSE_PREFIXES = ('43', '83', '87', '88', '92')  # 北交所；400/420 是老两网/老三板，不能算北交所


def _bs_code(raw_code: str) -> str:
    code = raw_code.split('.')[0]
    suffix = raw_code.split('.')[1].lower() if '.' in raw_code else ''
    if suffix in ('sh', 'sha', 'xshg'):
        prefix = 'sh'
    elif suffix in ('bj', 'bse'):
        prefix = 'bj'
    elif suffix in ('sz', 'szs', 'sze', 'xshe'):
        prefix = 'sz'
    elif code.startswith(_BSE_PREFIXES):
        prefix = 'bj'
    elif code.startswith('6'):
        prefix = 'sh'
    else:
        prefix = 'sz'
    return f"{prefix}.{code}"

def _get_board(raw_code: str) -> str:
    code = raw_code.split('.')[0]
    if code.startswith(('688', '689')):
        return '科创板'
    if code.startswith(('300', '301')):
        return '创业板'
    if code.startswith(_BSE_PREFIXES):
        return '北交所'
    return '主板'

# -------------------- 交易类退市「可能触发」阈值（2026-12-29 新增） --------------------
# 交易所规则：
#   面值：沪深连续 20 个交易日收盘价 <1 元、北交所 60 个交易日 → 终止上市；
#         首次收盘价 <1 元 / 连续 10 个交易日 <1 元 → 须披露「可能被终止上市」风险提示。
#   市值：主板 5 亿元、科创板/创业板 3 亿元（20 日）；北交所 3 亿元（60 日）。
# 本过滤器采用更严的「可能触发」口径：不等 20/60 日走完，只要最新收盘价 <1 元
# 或最新总市值 < 对应板块阈值，就直接剔除（不交给 LLM）。
DELISTING_FACE_VALUE_PRICE = 1.0
DELISTING_MARKET_CAP = {
    '主板': 5e8,
    '科创板': 3e8,
    '创业板': 3e8,
    '北交所': 3e8,
}
DELISTING_DAYS = {'主板': 20, '科创板': 20, '创业板': 20, '北交所': 60}
# 交易类退市：连续 120 个交易日（不含全天停牌日）累计成交量下限（股）
DELISTING_VOLUME_LIMITS = {'主板': 5_000_000, '科创板': 2_000_000,
                           '创业板': 2_000_000, '北交所': 1_000_000}

_bs_logged_in = False

def _bs_login():
    global _bs_logged_in
    if _bs_logged_in:
        return True
    lg = bs.login()
    _bs_logged_in = (lg.error_code == '0')
    if not _bs_logged_in:
        print(f"  [!] baostock 登录失败: {lg.error_msg}")
    return _bs_logged_in

def _bs_logout():
    global _bs_logged_in
    if _bs_logged_in:
        try:
            bs.logout()
        except:
            pass
        _bs_logged_in = False

def _check_financial_rules(code: str, raw_code: str, debug: bool = False) -> Tuple[List[dict], List[str]]:
    """
    用 baostock 确定性数据核验规则 ①③④⑫。
    返回 (violations, summary_lines)。
    violations 非空时 summary_lines 仅含违规描述。
    """
    code_bs = _bs_code(raw_code)
    board = _get_board(raw_code)
    violations = []
    summary = []
    current_year = datetime.datetime.now().year
    report_year = current_year - 1

    # ---- 日K线 ----
    end_date = datetime.datetime.now().strftime('%Y-%m-%d')
    # 260 个自然日 ≈ 178 个交易日，够算「连续120个交易日累计成交量」这一条
    start_date = (datetime.datetime.now() - datetime.timedelta(days=260)).strftime('%Y-%m-%d')
    daily_rows = []
    try:
        rs = bs.query_history_k_data_plus(code_bs, "date,close,isST,tradestatus,volume",
                                           start_date=start_date, end_date=end_date,
                                           frequency="d", adjustflag="3")
        while (rs.error_code == '0') & rs.next():
            daily_rows.append(rs.get_row_data())
    except Exception as e:
        if debug:
            print(f"  [!] baostock k线查询失败: {e}")

    # baostock 停牌日也会返回一行（close 沿用前收盘价、tradestatus=0），不能计入「连续交易日」
    trading_rows = [row for row in daily_rows if len(row) < 4 or row[3] != '0']

    def _row_close(row):
        try:
            return float(row[1]) if row[1] else None
        except (ValueError, TypeError):
            return None

    close = None
    is_st = None
    max_below_1 = 0
    cur_below_1 = 0
    last_row = trading_rows[-1] if trading_rows else (daily_rows[-1] if daily_rows else None)
    if last_row is not None:
        close = _row_close(last_row)
        is_st = last_row[2] if len(last_row) > 2 else None
    if trading_rows:
        below = 0
        for row in trading_rows:
            val = _row_close(row)
            if val is not None and val < DELISTING_FACE_VALUE_PRICE:
                below += 1
                max_below_1 = max(max_below_1, below)
            else:
                below = 0
        for row in reversed(trading_rows):
            val = _row_close(row)
            if val is not None and val < DELISTING_FACE_VALUE_PRICE:
                cur_below_1 += 1
            else:
                break

    # Rule ①：已触发（连续 N 日）或「可能触发」（最新收盘价 <1 元，不等 20/60 日走完）
    face_value_days = DELISTING_DAYS.get(board, 20)
    if max_below_1 >= face_value_days:
        violations.append({"rule": "1", "severity": "high",
                           "year": current_year,
                           "description": f"连续{max_below_1}日收盘价<1元（已触发面值退市）"})
    elif close is not None and close < DELISTING_FACE_VALUE_PRICE:
        violations.append({"rule": "1", "severity": "high",
                           "year": current_year,
                           "description": f"最新收盘价{close:.2f}元<1元（连续{cur_below_1}日，可能触发面值退市）"})
    elif close is not None:
        summary.append(f"- 最新收盘价: {close:.2f}元，连续<1元: {cur_below_1}日（规则①通过）")
    else:
        summary.append(f"- 收盘价数据获取失败，规则①无法核验")

    # Rule ①（交易类补充）：连续 120 个交易日累计成交量过低 → 终止上市
    vol_limit = DELISTING_VOLUME_LIMITS.get(board)
    if vol_limit and len(trading_rows) >= 120:
        vols = []
        for row in trading_rows[-120:]:
            vol = _fs(row[4]) if len(row) > 4 else None
            if vol is None:
                vols = None
                break
            vols.append(vol)
        if vols is not None:
            vol_sum = sum(vols)
            if vol_sum < vol_limit:
                violations.append({"rule": "1", "severity": "high", "year": current_year,
                                   "description": f"连续120个交易日累计成交量{vol_sum/1e4:.0f}万股<{vol_limit/1e4:.0f}万股（交易类退市）"})
            else:
                summary.append(f"- 120日累计成交量{vol_sum/1e4:.0f}万股≥{vol_limit/1e4:.0f}万股（规则①通过）")

    # Rule ④
    if is_st == '1':
        violations.append({"rule": "4", "severity": "high",
                           "year": current_year,
                           "description": "已被交易所实施ST/*ST"})
    elif is_st == '0':
        summary.append(f"- ST状态: 正常（规则④通过）")
    else:
        summary.append(f"- ST状态: 未获取，规则④无法核验")

    # ---- 最近一期「已披露」年报（1月年报未出时向前回退，避免 ③⑫ 年初整段失灵） ----
    report_year, net_profit, revenue, total_share = _query_annual_profit(
        code_bs, current_year - 1, debug=debug)

    # 年报的 totalShare 可能已因回购/增发过期；有最新季报就覆盖
    latest_share = _query_latest_total_share(code_bs, current_year, debug=debug)
    if latest_share is not None:
        total_share = latest_share

    if report_year is not None:
        if net_profit is not None:
            # baostock 的 netProfit 是合并净利润（含少数股东），不是归母净利润
            summary.append(f"- {report_year}年净利润(合并，含少数股东): {net_profit/1e8:.2f}亿元")
        if revenue is not None:
            summary.append(f"- {report_year}年营业收入(baostock MBRevenue=主营收入): {revenue/1e8:.2f}亿元")
    if total_share is not None:
        summary.append(f"- 总股本: {total_share/1e8:.2f}亿股")

    # Rule ③
    rev_threshold = {'科创板': 1e8, '创业板': 1e8, '北交所': 5e7}.get(board, 3e8)
    if net_profit is not None and revenue is not None:
        if net_profit < 0 and revenue < rev_threshold:
            violations.append({"rule": "3", "severity": "high", "year": report_year,
                               "description": f"净利润{net_profit/1e8:.2f}亿<0且营收{revenue/1e8:.2f}亿<{rev_threshold/1e8:.0f}亿"})
        else:
            profit_s = "负" if net_profit < 0 else "正"
            summary.append(f"- 净利润{profit_s}, 营收{'<=' if revenue < rev_threshold else '>'}阈值（{board} {rev_threshold/1e8:.0f}亿），规则③通过")
    else:
        summary.append(f"- 利润数据缺失，规则③无法核验")

    # Rule ⑫：分板块市值退市（已触发 + 可能触发）
    cap_threshold = DELISTING_MARKET_CAP.get(board, 5e8)
    cap_days = DELISTING_DAYS.get(board, 20)
    if close is not None and total_share is not None:
        market_cap = close * total_share
        summary.append(f"- 总市值: {market_cap/1e8:.2f}亿元（{board}阈值 {cap_threshold/1e8:.0f}亿）")
        if market_cap < cap_threshold:
            max_below_cap = 0
            mc_below = 0
            cur_below_cap = 0
            for row in trading_rows:
                val = _row_close(row)
                if val is not None and val * total_share < cap_threshold:
                    mc_below += 1
                    max_below_cap = max(max_below_cap, mc_below)
                else:
                    mc_below = 0
            for row in reversed(trading_rows):
                val = _row_close(row)
                if val is not None and val * total_share < cap_threshold:
                    cur_below_cap += 1
                else:
                    break
            if max_below_cap >= cap_days:
                violations.append({"rule": "12", "severity": "high", "year": current_year,
                                   "description": f"连续{max_below_cap}日总市值<{cap_threshold/1e8:.0f}亿（已触发市值退市）"})
            else:
                violations.append({"rule": "12", "severity": "high", "year": current_year,
                                   "description": f"最新总市值{market_cap/1e8:.2f}亿<{cap_threshold/1e8:.0f}亿（连续{cur_below_cap}日，可能触发市值退市）"})
        else:
            summary.append(f"- 总市值≥{cap_threshold/1e8:.0f}亿，规则⑫通过")
    else:
        summary.append(f"- 市值数据缺失，规则⑫无法核验")

    return violations, summary

# 各规则在 external_info 中需要的关键词证据（LLM 声称违规时用于交叉验证）
RULE_EVIDENCE_KEYWORDS = {
    "1": ["面值", "低于1元"],
    "2": ["留置", "立案", "监管", "处罚", "警示函", "责令改正", "通报批评", "公开谴责", "纪律审查", "监察调查"],
    "3": ["净利润", "营收", "亏损", "营业收入"],
    "4": ["ST", "*ST", "风险警示"],
    "5": ["否定意见", "无法表示意见", "内控审计"],
    "6": ["诉讼", "仲裁", "起诉", "涉案"],
    "7": ["会计差错更正"],
    "8": ["资金占用", "违规担保"],
    "9": ["分红", "利润分配"],
    "10": ["净资产", "资不抵债"],
    "11": ["财务造假"],
    "12": ["市值", "退市"],
}

# Debug log file (每次运行覆盖写入)
DEBUG_LOG = "debug_search.log"

# -------------------- 系统提示词（12条规则，按触发频率排序，国九条框架） --------------------
SYSTEM_PROMPT = """你是一名中国证券市场合规分析专家。请严格按照以下规则判断上市公司是否合规。

【黄金原则】  
- 只有获取到明确、可信的证据（财报、公告、监管通报）证明触犯以下某条标准，才能判定"不合规"。  
- 信息缺失、不确定或未找到违规证据，必须判"合规"。  
- 严禁将"不合规"作为默认答案或列出全部规则。

【判定细则】  
以下规则按触发频率从高到低排列，满足任意一条且证据确凿即为不合规（is_qualified = false），列出规则编号：

[直接条款] ① 交易类：面值退市  
  连续20个交易日（不含停牌日）收盘价均＜1元人民币（北交所连续60个交易日）。【系统预检的防御口径】只要最新收盘价＜1元即直接剔除（首次＜1元即进入「可能被终止上市」风险提示阶段）。

[关联信号] ② 监管处罚/立案  
  公司本身或其董事、监事、高级管理人员、实际控制人因涉嫌与上市公司**财务报告、信息披露、证券交易**等相关的违法违规行为，被**证监会及其派出机构、交易所、纪委监委、公安机关等有权机关**采取正式立案调查，或**任何已公开的、指向上市公司自身**的行政监管措施、纪律处分，且相关程序尚未结案或整改完成。  
  **豁免**：仅涉及分支机构且与财务报告/信息披露/证券交易无关的常规业务罚款（如贷款操作瑕疵、环保罚款），不触发本条。  
  **工作要求**：判定违反时，reason 必须引用具体公告编号或新闻来源、涉事人员姓名及职位；判定不违反时，reason 必须逐一排除经搜索确认的潜在风险点，严禁使用"经核查，未发现触发规则"等笼统表述。  
  **严重程度分级（本规则专用）**：判定违反后，须根据违规措施性质分级——  
  - **高（high）**：立案调查、行政处罚决定书、公开谴责、留置、纪律审查/监察调查  
  - **中（medium）**：通报批评、责令改正/责令整改（涉及财务报告或信息披露）  
  - **低（low）**：监管警示函、出具警示函、监管关注函（仅涉及信披程序性瑕疵，未衍生出实质性后果）  
  分级信息须填入 violation_details。你必须主动搜索相关监管信息，注意公告或新闻中出现的"责令改正""监管警示""出具警示函""通报批评""公开谴责""留置""立案调查"等词汇，但不限于这些。只要是监管机构正式发出的、与财务或信披相关的负面的、公开的措施，即应判定为违反本规则。

[直接条款] ③ 财务类：净利润负且营收低  
  最近一会计年度经审计的利润总额、归属于上市公司股东的净利润、扣除非经常性损益后归属于上市公司股东的净利润三者孰低为负值，且扣除与主营业务无关、不具备商业实质的收入后的营业收入低于3亿元（主板）/1亿元（科创、创业板）/5000万元（北交所）。

[结果指标] ④ ST/*ST 风险警示  
  已被交易所实施ST或*ST风险警示。

[直接条款] ⑤ 规范类：内控审计否定/无法表示意见  
  最近一会计年度内控审计报告被出具否定意见或无法表示意见；连续两年非标即面临*ST。

[关联信号] ⑥ 重大诉讼  
  存在尚未结案的诉讼/仲裁，涉案金额超过最近一期经审计净资产的10%。

[直接条款] ⑦ 规范类：会计差错更正  
  公司主动发布会计差错更正公告，更正对最近一已披露会计年度净利润影响金额超过原披露净利润的20%。

[直接条款] ⑧ 规范类：资金占用/违规担保  
  存在关联方非经营性资金占用或违规对外担保，且未在规定期限内完成整改。

[直接条款] ⑨ 财务类：分红不达标  
  最近一个会计年度净利润为正值且母公司报表年度末未分配利润为正值，同时最近三个会计年度累计现金分红总额低于最近三个会计年度年均净利润的30%，且累计现金分红金额低于5000万元（主板）/3000万元（科创板、创业板）；科创板、创业板最近三年累计研发投入占累计营业收入15%以上或累计研发投入3亿元以上可豁免；北交所暂不适用。该条实施其他风险警示(ST)，非直接退市。

[直接条款] ⑩ 财务类：净资产为负  
  最近一会计年度经审计归属于母公司股东的净资产为负值。

[直接条款] ⑪ 重大违法类：财务造假  
  经证监会行政处罚决定或生效司法裁判认定年度报告存在虚假记载，且达到下列之一：营业收入、利润总额或净利润任一年度虚假记载金额≥2亿元，且超过该年度披露的相应科目金额绝对值的30%；或资产负债表中的资产、负债科目任一年度虚假记载金额合计≥2亿元，且超过该年度期末净资产绝对值的30%；或上述科目连续2年虚假记载金额合计≥3亿元，且超过该2年披露的相应科目合计金额的20%；或年度报告财务指标（营业收入、利润总额、净利润、资产或负债科目）连续3年存在虚假记载；或2020–2024年度营业收入/净利润/利润总额连续2年虚假记载金额合计≥5亿元且超过该2年合计金额的50%；以及欺诈发行、重大信息披露违法或涉及国家安全/公共安全/生态安全/生产安全/公众健康安全等重大违法强制退市情形。

[直接条款] ⑫ 交易类：市值退市  
  连续20个交易日（不含停牌日）总市值均＜5亿元（主板）；科创板、创业板为3亿元（20个交易日），北交所为3亿元（60个交易日）。【系统预检的防御口径】最新总市值低于对应板块阈值即直接剔除（「可能触发退市」）。

【工作流程】  
规则已按触发频率从高到低排列。你必须按①→⑫顺序逐一检查，一旦确认任一违规立即停止（输出当前违规结果，不检查后续规则）。所有判断基于提供的金融数据核验结果和公告标题进行，无需联网搜索。

【输出格式】  
- 只输出一个JSON对象，无其他文字。  
- 格式：  
  {"code": "股票代码", "name": "股票简称", "is_qualified": true/false, "reason": "判断理由（须含违规年份）", "violated_rules": ["规则编号"], "violation_details": [{"rule": "规则编号", "severity": "high/medium/low", "year": 年份整数, "description": "简述（≤30字）"}]}
- **注意**：violation_details 在 is_qualified=false 时必须提供；is_qualified=true 时可为空数组 []。对规则②（监管处罚/立案）的每条违规必须包含 severity 和 year。

【关键判断原则】
- 在应用规则③、⑧、⑨、⑩、⑪时，应以"上市公司自身"（即上市公司合并报表主体）为判断基准。其下属子公司、分支机构或参股公司的独立情况（如：单独的财务亏损、经营不善、诉讼纠纷、被处罚等），一般不直接等同于上市公司主体的违规。
- 规则④中的"ST"指根据交易所上市规则，因财务状况、内控等原因被实施的风险警示，不包括因其他原因（如重大信息披露违法后被行政处罚）而被叠加实施的ST或*ST。请务必仔细甄别。
- 规则⑦中"会计差错更正"的范围，应是指上市公司自身在定期报告中出现的重大错报，不包括子公司或分支机构独立的、金额未达到重要性水平的调整。
- 对规则⑥"重大诉讼"的判断，应以公司整体经审计报表为准，并对"重大"作审慎判断。仅当其确实可能对公司经营产生重大影响时，方可认定为触发。
- 规则②中"董监高、实际控制人"指上市公司年报/公告中明确披露的人员。非上市公司的关联方高管（如控股股东董事长）其个人行为原则上不构成上市公司的规则②违规，除非该人员同时担任上市公司董监高。
"""

# -------------------- URL动态维护 --------------------
def _source_dates():
    """公告源查询用的滚动日期窗口（配置里不要再写死年份，跨年即失效）。"""
    today = datetime.date.today()
    try:
        lookback_days = int(config.get("source_lookback_days", 1825))
    except (TypeError, ValueError):
        lookback_days = 1825
    if lookback_days <= 0:
        lookback_days = 1825
    return {
        "sdate": (today - datetime.timedelta(days=lookback_days)).isoformat(),
        "edate": today.isoformat(),
    }


def _format_source_url(template: str, code: str, ann_type: str) -> str:
    return template.format(code=code, type=ann_type, **_source_dates())


def _source_page_url(url: str, source_key: str, page: int):
    """把公告 URL 的页码换成 page；不支持翻页的源返回 None。"""
    if source_key == 'cninfo':
        return re.sub(r'(pageNum=)\d+', lambda m: m.group(1) + str(page), url)
    if source_key == 'eastmoney':
        return re.sub(r'(page_index=)\d+', lambda m: m.group(1) + str(page), url)
    return None


def _source_total_pages(source_key: str, data: dict, page_size: int) -> int:
    try:
        if source_key == 'cninfo':
            return max(1, int(data.get('totalpages') or 1))
        if source_key == 'eastmoney':
            dd = data.get('data') or {}
            total = int(dd.get('total_hits') or 0)
            ps = int(dd.get('page_size') or page_size or 50)
            return max(1, (total + ps - 1) // ps) if total else 1
    except (TypeError, ValueError):
        pass
    return 1


def _check_url(url: str) -> bool:
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        # 状态 200 但内容为空（或只剩一个空页面）也算不可用；至少要有非空正文
        return r.status_code == 200 and bool((r.text or '').strip())
    except:
        return False

def _ai_search_url_qwen(model: str, source_name: str,
                        timeout: int = URL_FIX_TIMEOUT) -> Optional[str]:
    prompt = (
        f"请帮我查找“{source_name}”当前可用的**上市公司公告查询网页入口**。\n"
        "要求：可在浏览器中直接打开的公开页面，能输入股票代码查询公告列表。\n"
        "只返回一个JSON对象：{\"url\": \"完整URL\"}，URL中如需股票代码用{code}占位。"
    )
    try:
        resp = dashscope_client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            response_format={"type": "json_object"},
            extra_body={"enable_search": True},
            timeout=timeout,
        )
        content = resp.choices[0].message.content.strip()
        data = json.loads(content)
        url = data.get("url", "")
        if url and "{code}" not in url:
            url = url + ("&code={code}" if "?" in url else "?code={code}")
        return url if url else None
    except:
        return None

def _ai_search_url_zhipu(source_name: str,
                         timeout: int = URL_FIX_TIMEOUT) -> Optional[str]:
    prompt = (
        f"请帮我查找“{source_name}”当前可用的**上市公司公告查询网页入口**。\n"
        "要求：可在浏览器中直接打开的公开页面，能输入股票代码查询公告列表。\n"
        "只返回一个JSON对象：{\"url\": \"完整URL\"}，URL中如需股票代码用{code}占位。"
    )
    try:
        resp = zhipu_client.chat.completions.create(
            model=ZHIPU_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            tools=[{"type": "web_search", "web_search": {"enable": True, "search_result": True}}],
            tool_choice="auto",
            response_format={"type": "json_object"},
            timeout=timeout,
        )
        content = resp.choices[0].message.content.strip()
        data = json.loads(content)
        url = data.get("url", "")
        if url and "{code}" not in url:
            url = url + ("&code={code}" if "?" in url else "?code={code}")
        return url if url else None
    except:
        return None

def _url_fix_timeout(deadline) -> Optional[int]:
    """URL 修复单次尝试的超时：不越过 deadline，和 _call_with_fallback 同规则。"""
    if deadline is None:
        return URL_FIX_TIMEOUT
    remaining = (deadline - datetime.datetime.now()).total_seconds()
    if remaining <= 0:
        return None
    return max(1, min(URL_FIX_TIMEOUT, int(remaining)))


def _ai_search_url_fallback(source_name: str, debug: bool = False,
                            deadline=None) -> Optional[str]:
    for model in QWEN_MODEL_LIST:
        timeout = _url_fix_timeout(deadline)
        if timeout is None:
            return None
        if debug:
            print(f"    -> 尝试 {model}...")
        url = _ai_search_url_qwen(model, source_name, timeout=timeout)
        if url:
            return url
    if debug:
        print("    -> 千问均失败，尝试智谱...")
    timeout = _url_fix_timeout(deadline)
    if timeout is None:
        return None
    return _ai_search_url_zhipu(source_name, timeout=timeout)

def maintain_sources(debug: bool = False, deadline=None):
    global config
    updated = False
    for key, src in config["sources"].items():
        # SSE 用沪市代码检测，SZSE 用深市代码，其它通用源用 000001
        if key == "sse":
            test_code = "600000"
        elif key == "szse":
            test_code = "000001"
        else:
            test_code = "000001"
        test_url = _format_source_url(src["url"], test_code,
                                      "SHA" if test_code.startswith("6") else "SZA")
        if _check_url(test_url):
            if debug:
                print(f"  [健康] {src['name']} OK")
        else:
            if deadline is not None and datetime.datetime.now() >= deadline:
                if debug:
                    print(f"  [跳过] {src['name']} 修复：已到 AI 截止时间")
                continue
            if debug:
                print(f"  [警告] {src['name']} 失效，AI搜索新URL...")
            new_url = _ai_search_url_fallback(src["name"], debug, deadline=deadline)
            if new_url:
                test_new_url = _format_source_url(new_url, test_code,
                                                  "SHA" if test_code.startswith("6") else "SZA")
                if _check_url(test_new_url):
                    src["url"] = new_url
                    updated = True
                    if debug:
                        print(f"  [修复] {src['name']} -> {new_url}")
                else:
                    if debug:
                        print(f"  [放弃] 新URL不可用，保留原URL")
            else:
                if debug:
                    print(f"  [失败] {src['name']} 无法修复，保留原URL")
    if updated:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

# -------------------- 数据抓取（不变） --------------------
def _fetch_from_url(code: str, source_key: str, source_config: dict, debug: bool = False, log_file=None) -> str:
    name = source_config["name"]
    code_short = code.split('.')[0]
    suffix = code.split('.')[1].lower() if '.' in code else ''
    ann_type = "SHA" if suffix in ('sh', 'sha', 'xshg') else "SZA"
    url = _format_source_url(source_config["url"], code_short, ann_type)
    headers = SSE_HEADERS if source_key == "sse" else HEADERS
    def _diag(msg):
        if log_file:
            log_file.write(msg + "\n")
        elif debug:
            print(msg)

    def _items_from(data):
        if not isinstance(data, dict):
            return []
        if source_key == "cninfo":
            return data.get("announcements") or []
        if source_key == "sse":
            items = data.get("result") or []
            if not items:
                items = (data.get("pageHelp") or {}).get("data") or []
            return items
        if source_key == "eastmoney":
            return (data.get("data") or {}).get("list") or []
        if source_key == "szse":
            return data.get("data") or []
        return []

    for attempt in range(1 + MAX_RETRIES):
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            _diag(f"  [{name}] status={resp.status_code} ct={resp.headers.get('Content-Type','?')[:80]}")
            if resp.status_code == 200:
                try:
                    raw_text = resp.text.strip()
                    if source_key == "sse" and raw_text.endswith(")"):
                        idx = raw_text.find("(")
                        if idx > 0:
                            raw_text = raw_text[idx+1:-1]
                    data = json.loads(raw_text)
                    items = _items_from(data)
                    if items:
                        # 翻页：source_max_pages 默认 1；配成 3 可把 50 条/源扩到 150 条/源
                        all_items = list(items)
                        try:
                            max_pages = int(config.get("source_max_pages", 1))
                        except (TypeError, ValueError):
                            max_pages = 1
                        max_pages = max(1, min(max_pages, 5))
                        if source_key in ("cninfo", "eastmoney") and max_pages > 1:
                            total_pages = _source_total_pages(source_key, data, len(items))
                            for pg in range(2, min(total_pages, max_pages) + 1):
                                page_url = _source_page_url(url, source_key, pg)
                                if not page_url:
                                    break
                                try:
                                    rp = requests.get(page_url, headers=headers, timeout=10)
                                    if rp.status_code != 200:
                                        break
                                    more = _items_from(json.loads(rp.text.strip()))
                                    if not more:
                                        break
                                    all_items.extend(more)
                                except Exception:
                                    break
                        lines = [f"【{name}】"]
                        seen = set()
                        for it in all_items:
                            title = it.get("title") or it.get("announcementTitle") or it.get("TITLE", "")
                            date = str(it.get("notice_date") or it.get("publishDate") or it.get("announcementDate") or it.get("SSEDATE", ""))[:10]
                            key = (date, title)
                            if key in seen:
                                continue
                            seen.add(key)
                            if source_key == "eastmoney" and it.get("art_code"):
                                lines.append(f"  {date} {title} [art:{it.get('art_code')}]")
                            else:
                                lines.append(f"  {date} {title}")
                        return "\n".join(lines)
                    else:
                        keys = list(data.keys()) if isinstance(data, dict) else type(data).__name__
                        _diag(f"  [{name}] JSON OK but items=[] (keys={keys})")
                        return ""
                except Exception as e:
                    _diag(f"  [{name}] JSON error: {type(e).__name__} {e}")
                    if debug or log_file:
                        try:
                            _diag(f"  [{name}] resp[:500]={resp.text[:500]}")
                        except:
                            pass
                    pass
                soup = BeautifulSoup(resp.text, "html.parser")
                if source_key == "eastmoney":
                    items = soup.select(".news-item")[:10]
                    if not items:
                        _diag(f"  [{name}] .news-item=0 (HTML fallback)")
                    lines = [f"【{name}】"]
                    for item in items:
                        title_el = item.select_one("h3 a")
                        if title_el:
                            title = title_el.get_text(strip=True)
                            desc_el = item.select_one(".news-desc")
                            desc = " —— " + desc_el.get_text(strip=True) if desc_el else ""
                            lines.append(f"  {title}{desc}")
                    if len(lines) > 1:
                        return "\n".join(lines)
                if source_key == "szse":
                    text = soup.get_text()[:2000]
                    if "公告" in text:
                        return f"【{name}】\n（网页文本摘要）\n{text}"
                _diag(f"  [{name}] 返回空 (HTML无匹配)")
                return ""
            else:
                _diag(f"  [{name}] HTTP {resp.status_code}")
        except Exception as e:
            _diag(f"  [{name}] 请求异常: {type(e).__name__}: {e}")
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_BACKOFF * (attempt + 1))
    return ""

_EM_CONTENT_URL = ("https://np-cnotice-stock.eastmoney.com/api/content/ann"
                   "?art_code={art}&client_source=web&page_index=1")


def _em_notice_content(art_code: str, timeout: int = 10) -> str:
    """取东方财富公告正文（业绩预告里常把「可能被实施退市风险警示」写在正文）。"""
    try:
        r = requests.get(_EM_CONTENT_URL.format(art=art_code), headers=HEADERS, timeout=timeout)
        if r.status_code != 200:
            return ""
        return str((r.json().get("data") or {}).get("notice_content") or "").strip()
    except Exception:
        return ""


def _delist_mentions(text: str, limit: int = 3000) -> str:
    """只摘出与退市/营收扣除有关的句子，不把整份业绩预告塞进 prompt。"""
    if not text:
        return ""
    keys = ("退市风险警示", "终止上市", "扣除后营业收入",
            "扣除与主营业务无关", "不具备商业实质")
    hits = []
    seen = set()
    for seg in re.split(r"[\n。；;]", text):
        s = seg.strip()
        if not s or s in seen:
            continue
        if any(k in s for k in keys):
            seen.add(s)
            hits.append(s)
    return "\n".join(hits)[:limit]


def collect_external_info(code: str, debug: bool = False, log_file=None):
    code_short = code.split('.')[0]
    parts = []
    cninfo = _fetch_from_url(code, "cninfo", config["sources"]["cninfo"], debug, log_file)
    if cninfo:
        parts.append(cninfo)
        if debug:
            lines = cninfo.strip().split("\n")
            first = lines[1].strip()[:60] if len(lines) > 1 else "?"
            print(f"  [巨潮资讯网] OK: {len(lines) - 1} 条 | {first}")
    elif debug:
        print(f"  [巨潮资讯网] EMPTY")
    em = _fetch_from_url(code, "eastmoney", config["sources"]["eastmoney"], debug, log_file)
    if em:
        parts.append(em)
        if debug:
            lines = em.strip().split("\n")
            first = lines[1].strip()[:60] if len(lines) > 1 else "?"
            print(f"  [东方财富] OK: {len(lines) - 1} 条 | {first}")
        # 业绩预告/业绩快报常把「可能被实施退市风险警示」写在正文里 → 取正文摘录补扫
        body_hits = []
        for line in em.split("\n"):
            if "[art:" not in line or ("业绩预告" not in line and "业绩快报" not in line):
                continue
            m = re.search(r"\[art:([^\]]+)\]", line)
            if not m:
                continue
            content = _em_notice_content(m.group(1))
            snippet = _delist_mentions(content)
            if snippet:
                body_hits.append(
                    f"【东方财富·公告正文摘录】{line.strip()[:100]}\n{snippet}")
            if len(body_hits) >= 2:
                break
        if body_hits:
            parts.append("\n".join(body_hits))
            if debug:
                print(f"  [东方财富] 业绩预告正文摘录 {len(body_hits)} 条")
    elif debug:
        print(f"  [东方财富] EMPTY")
    suffix = code.split('.')[1].lower() if '.' in code else ''
    if suffix in ('sh', 'sha', 'xshg'):
        sse = _fetch_from_url(code, "sse", config["sources"]["sse"], debug, log_file)
        if sse:
            parts.append(sse)
            if debug:
                lines = sse.strip().split("\n")
                first = lines[1].strip()[:60] if len(lines) > 1 else "?"
                print(f"  [上交所] OK: {len(lines) - 1} 条 | {first}")
        elif debug:
            print(f"  [上交所] EMPTY")
    elif suffix in ('sz', 'szs', 'sze', 'xshe'):
        szse = _fetch_from_url(code, "szse", config["sources"]["szse"], debug, log_file)
        if szse:
            parts.append(szse)
            if debug:
                lines = szse.strip().split("\n")
                first = lines[1].strip()[:60] if len(lines) > 1 else "?"
                print(f"  [深交所] OK: {len(lines) - 1} 条 | {first}")
        elif debug:
            print(f"  [深交所] EMPTY")
    else:
        sse = _fetch_from_url(code, "sse", config["sources"]["sse"], debug, log_file)
        if sse:
            parts.append(sse)
            if debug:
                lines = sse.strip().split("\n")
                first = lines[1].strip()[:60] if len(lines) > 1 else "?"
                print(f"  [上交所] OK: {len(lines) - 1} 条 | {first}")
        elif debug:
            print(f"  [上交所] EMPTY")
        szse = _fetch_from_url(code, "szse", config["sources"]["szse"], debug, log_file)
        if szse:
            parts.append(szse)
            if debug:
                lines = szse.strip().split("\n")
                first = lines[1].strip()[:60] if len(lines) > 1 else "?"
                print(f"  [深交所] OK: {len(lines) - 1} 条 | {first}")
        elif debug:
            print(f"  [深交所] EMPTY")

    # 写入日志：原始源数据
    if log_file and parts:
        log_file.write("  ── 原始数据源 ──\n")
        for part in parts:
            for line in part.strip().split("\n"):
                log_file.write(f"  {line}\n")
        log_file.write("\n")

    if parts:
        # 提取含高风险关键词的公告行，提到最前面强制模型关注
        flagged_lines = []
        clean_parts = []
        for part in parts:
            lines = part.split("\n")
            header_line = lines[0]  # 【巨潮资讯网】等
            kept = [header_line]
            for line in lines[1:]:
                stripped = line.strip()
                if stripped and any(kw in line for kw in RISK_FLAGS):
                    flagged_lines.append(stripped)
                else:
                    kept.append(line)
            if len(kept) > 1:
                clean_parts.append("\n".join(kept))

        header = "以下为近期公开公告/新闻标题，请仔细审查，逐条判断是否可能触发规则1-10。"
        if flagged_lines:
            header += f"\n\n[!] 以下{len(flagged_lines)}条公告/新闻含高风险关键词，须逐一联网核实："
            header += "\n" + "\n".join(flagged_lines)
        if clean_parts:
            header += "\n\n以下为其他公告/新闻标题："
            header += "\n\n" + "\n\n".join(clean_parts)
        return header, flagged_lines
    return "", []

# -------------------- 模型回复解析 --------------------
def _parse_response(content: str) -> Tuple[bool, str, List[str], List[dict]]:
    if not content:
        return True, "模型返回空内容，按合规处理", [], []
    result = None
    try:
        result = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r'\{(?:[^{}]|\{[^{}]*\})*\}', content, re.DOTALL)
        if match:
            try:
                result = json.loads(match.group())
            except:
                pass
    if result is None:
        return True, "未找到有效JSON，按合规处理", [], []
    if not isinstance(result, dict):
        return True, "模型返回的JSON不是对象，按合规透传", [], []
    is_qualified = result.get("is_qualified", False)
    # 模型有时把布尔值写成字符串（"false"）——直接当 truthy 会把违规放行
    if isinstance(is_qualified, str) and is_qualified.strip().lower() in ("true", "false"):
        is_qualified = is_qualified.strip().lower() == "true"
    if not isinstance(is_qualified, bool):
        return True, f"模型 is_qualified 类型异常({type(is_qualified).__name__})，按合规透传", [], []
    reason = result.get("reason", "")
    if not isinstance(reason, str):
        reason = str(reason)
    violated = _normalize_rules(result.get("violated_rules", []))
    violation_details = result.get("violation_details", [])
    if not isinstance(violation_details, list):
        violation_details = []
    violation_details = [vd for vd in violation_details if isinstance(vd, dict)]
    for vd in violation_details:
        if isinstance(vd.get("rule"), str):
            vd["rule"] = vd["rule"].translate(_RULE_CIRCLED)
    if not is_qualified and len(violated) == 0:
        return True, reason + "（模型未提供具体规则，按合规处理）", [], []
    # 旧逻辑：模型列出>=5条规则就判「信息不足→合规」。这会把真的多规则违规放行。
    # 现在交给 _apply_tiered_filter 逐条做证据校验（无证据的规则会被剔除）。
    return is_qualified, reason, violated, violation_details

# -------------------- 模型调用 --------------------
def _call_qwen(model: str, code: str, external_info: str, debug: bool = False,
               timeout: int = LLM_CALL_TIMEOUT):
    user_prompt = (
        f"请判断股票{code}目前的合规状况。\n\n"
        f"{external_info}\n"
        "请基于以上提供的金融数据核验结果和公告标题进行判断。\n"
        "规则①③④⑫已由系统预检（若数据中标记\"通过\"则无需再判）。\n"
        "规则②⑤⑦⑪已由系统预检公告标题。\n"
        "仅需关注规则⑥（重大诉讼）、⑧（资金占用/违规担保）、⑨（分红不达标）、⑩（净资产为负）是否从公告标题中触发。\n"
        "若公告标题未明确提及相关违规信息，应判定合规（信息不足）。\n"
        "请注意：所有判断必须严格限定在上市公司主体层面。除非明确说明，子公司的财务数据、经营亏损、法律诉讼、被罚款/处罚、会计差错等，不应直接视为上市公司本体的违规。\n"
        "区分上市公司自身被ST与因其子公司、主要投资标的或参股公司出现问题带来的股价波动。\n"
        "本次审查结果将用于投资决策，宁可误判违规也不遗漏真实违规（优先减少假阴性）。\n"
        "输出JSON。"
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    start = time.perf_counter()
    try:
        resp = dashscope_client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            response_format={"type": "json_object"},
            timeout=timeout,
        )
        content = resp.choices[0].message.content.strip()
        if debug:
            elapsed = time.perf_counter() - start
            short = content[:100] + ('...' if len(content) > 100 else '')
            print(f"  [{model}] {elapsed:.1f}s {short}")
        return _parse_response(content)
    except Exception as e:
        if debug:
            elapsed = time.perf_counter() - start
            print(f"  [FAIL] {model} {elapsed:.1f}s 异常: {e}")
        return None, None, None, []

def _call_zhipu(code: str, external_info: str, debug: bool = False,
                timeout: int = LLM_CALL_TIMEOUT) -> Tuple[bool, str, List[str], List[dict]]:
    user_prompt = (
        f"请判断股票{code}目前的合规状况。\n\n"
        f"{external_info}\n"
        "请基于以上提供的金融数据核验结果和公告标题进行判断。\n"
        "规则①③④⑫已由系统预检（若数据中标记\"通过\"则无需再判）。\n"
        "规则②⑤⑦⑪已由系统预检公告标题。\n"
        "仅需关注规则⑥（重大诉讼）、⑧（资金占用/违规担保）、⑨（分红不达标）、⑩（净资产为负）是否从公告标题中触发。\n"
        "若公告标题未明确提及相关违规信息，应判定合规（信息不足）。\n"
        "请注意：所有判断必须严格限定在上市公司主体层面。除非明确说明，子公司的财务数据、经营亏损、法律诉讼、被罚款/处罚、会计差错等，不应直接视为上市公司本体的违规。\n"
        "区分上市公司自身被ST与因其子公司、主要投资标的或参股公司出现问题带来的股价波动。\n"
        "本次审查结果将用于投资决策，宁可误判违规也不遗漏真实违规（优先减少假阴性）。\n"
        "输出JSON。"
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    start = time.perf_counter()
    try:
        resp = zhipu_client.chat.completions.create(
            model=ZHIPU_MODEL,
            messages=messages,
            temperature=0,
            response_format={"type": "json_object"},
            timeout=timeout,
        )
        content = resp.choices[0].message.content.strip() if resp.choices[0].message.content else ""
        if debug:
            elapsed = time.perf_counter() - start
            short = content[:100] + ('...' if len(content) > 100 else '')
            print(f"  [智谱] {elapsed:.1f}s {short}")
        return _parse_response(content)
    except Exception as e:
        print(f"  [FAIL] 智谱调用失败 {time.perf_counter() - start:.1f}s: {e}")
        return None, None, None, []

# 注意：str.maketrans 的第二个参数是「逐字符」映射，写成等长的 "123456789012"
# 会把 ⑩⑪⑫ 错映射成 0/1/2（旧 bug）。这里显式把 ⑩→10、⑪→11、⑫→12。
_CIRCLED_RULES = {
    '①': '1', '②': '2', '③': '3', '④': '4', '⑤': '5', '⑥': '6',
    '⑦': '7', '⑧': '8', '⑨': '9', '⑩': '10', '⑪': '11', '⑫': '12',
}
_RULE_CIRCLED = str.maketrans(_CIRCLED_RULES)

def _normalize_rules(rules) -> List[str]:
    """把模型可能返回的圈号规则编号统一成 '1'..'12'（也容忍 str / int 单个值）。"""
    if isinstance(rules, (str, int)):
        rules = [rules]
    if not isinstance(rules, (list, tuple)):
        return []
    out = []
    for r in rules:
        s = str(r).strip()
        if s:
            out.append(s.translate(_RULE_CIRCLED))
    return out

# -------------------- 模型降级链健康状态（每次 filter_stocks 运行重置） --------------------
MODEL_FAIL_THRESHOLD = 2  # 连续失败达到该次数后，本次运行跳过该模型
_MODEL_FAILS = {}
_MODEL_DISABLED = set()
_LAST_GOOD_MODEL = None


def _reset_model_health():
    global _LAST_GOOD_MODEL
    _MODEL_FAILS.clear()
    _MODEL_DISABLED.clear()
    _LAST_GOOD_MODEL = None


def _call_with_fallback(code: str, external_info: str, debug: bool = False,
                        model_hint: Optional[str] = None,
                        deadline=None) -> Tuple[bool, str, List[str], List[dict], str]:
    global _LAST_GOOD_MODEL

    def _call_timeout():
        """单次调用超时：无 deadline 用满 LLM_CALL_TIMEOUT；有 deadline 收敛到剩余时间。"""
        if deadline is None:
            return LLM_CALL_TIMEOUT
        remaining = (deadline - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            return None
        return max(5, min(LLM_CALL_TIMEOUT, remaining))

    candidates = []
    for m in (model_hint, _LAST_GOOD_MODEL):
        if m and m in QWEN_MODEL_LIST and m not in candidates:
            candidates.append(m)
    for m in QWEN_MODEL_LIST:
        if m not in candidates and m not in _MODEL_DISABLED:
            candidates.append(m)
    for model in candidates:
        timeout = _call_timeout()
        if timeout is None:
            break
        is_q, reason, viol, vd = _call_qwen(model, code, external_info, debug, timeout=timeout)
        if is_q is not None:
            _MODEL_FAILS[model] = 0
            _LAST_GOOD_MODEL = model
            return is_q, reason, viol, vd, model
        _MODEL_FAILS[model] = _MODEL_FAILS.get(model, 0) + 1
        if _MODEL_FAILS[model] >= MODEL_FAIL_THRESHOLD and model not in _MODEL_DISABLED:
            _MODEL_DISABLED.add(model)
            print(f"  [WARN] {model} 连续失败 {_MODEL_FAILS[model]} 次，本次运行跳过该模型")
    timeout = _call_timeout()
    if timeout is None:
        print("  [FAIL] AI 截止时间已到，智谱兜底跳过 → 透传（未过滤）")
        return True, "AI 截止时间已到，按合规透传", [], [], "none"
    if debug:
        print("  [!] 千问模型均失败，切换至智谱...")
    is_q, reason, viol, vd = _call_zhipu(code, external_info, debug, timeout=timeout)
    if is_q is None:
        print("  [FAIL] 智谱兜底失败，全部模型不可用 → 透传（未过滤）")
        return True, "全部模型不可用（API失败），按合规透传", [], [], "none"
    return is_q, reason, viol, vd, ZHIPU_MODEL

# -------------------- 分级时效过滤 --------------------
def _extract_year_from_reason(text: str) -> Optional[int]:
    """从违规描述中提取最近提及的4位年份（不超过当前年）"""
    if not text:
        return None
    current_year = datetime.datetime.now().year
    matches = re.findall(r'(20\d{2})', text)
    if matches:
        years = [int(y) for y in matches if int(y) <= current_year]
        if years:
            return max(years)
    return None

def _classify_violation(vtype: str) -> str:
    """根据违规类型关键词归类为 high/medium/low"""
    tier_rules = config.get("violation_tier_rules", {})
    for severity in ["high", "medium", "low"]:
        types = tier_rules.get(severity, {}).get("types", [])
        for keyword in types:
            if keyword in vtype:
                return severity
    return "high"  # 无法归类时按最高等级处理，宁严勿松

# -------------------- 规则②本地扫描（一审） --------------------
def _local_rule2_scan(flagged_lines: List[str]) -> List[dict]:
    """扫描外部公告标题，纯代码判定规则②（监管处罚/立案）违规，命中即结论不调API"""
    if not flagged_lines:
        return []

    tier_rules = config.get("violation_tier_rules", {})
    current_year = datetime.datetime.now().year

    # 构建配置中的Rule②关键词→severity映射（只用config关键词，不用全部RISK_FLAGS）
    rule2_kw_map = {}
    for severity in ["high", "medium", "low"]:
        for kw in tier_rules.get(severity, {}).get("types", []):
            rule2_kw_map[kw] = severity

    violations = []
    for line in flagged_lines:
        matched_severity = None
        matched_keyword = None
        for kw, severity in rule2_kw_map.items():
            if kw in line:
                matched_severity = severity
                matched_keyword = kw
                break
        if not matched_keyword:
            continue

        year_val = _extract_year_from_reason(line)
        if year_val is None:
            year_val = current_year

        lookback = tier_rules.get(matched_severity, {}).get("lookback_years", 3)
        if current_year - year_val <= lookback:
            violations.append({
                "rule": "2",
                "severity": matched_severity,
                "year": year_val,
                "description": line[:30]
            })

    return violations

# -------------------- 扩展本地扫描（规则②⑤⑦⑪） --------------------
def _local_scan_extended(flagged_lines: List[str], all_external_info: str) -> List[dict]:
    """
    扫描公告标题，纯代码判定规则 ②⑤⑦⑪。
    规则②沿用现有 _local_rule2_scan（含分级×时效）。
    规则⑤⑦⑪ 为简单关键词匹配，命中即结论。
    返回所有命中的违规列表。
    """
    violations = []
    current_year = datetime.datetime.now().year

    # 规则②：分级×时效扫描
    if flagged_lines:
        rule2_violations = _local_rule2_scan(flagged_lines)
        violations.extend(rule2_violations)

    full_text = all_external_info or ""

    # 规则⑤：内控审计否定意见/无法表示意见
    for kw in ["否定意见", "无法表示意见"]:
        if kw in full_text:
            year = _extract_year_from_reason(full_text) or current_year
            violations.append({
                "rule": "5", "severity": "high", "year": year,
                "description": f"内控审计报告被出具{kw}"
            })
            break

    # 规则⑦：会计差错更正
    if "会计差错更正" in full_text:
        year = _extract_year_from_reason(full_text) or current_year
        violations.append({
            "rule": "7", "severity": "high", "year": year,
            "description": "发布会计差错更正公告"
        })

    # 规则⑪：财务造假
    if "财务造假" in full_text:
        year = _extract_year_from_reason(full_text) or current_year
        violations.append({
            "rule": "11", "severity": "high", "year": year,
            "description": "涉及财务造假"
        })

    # 退市风险提示公告（前瞻信号，不是已触发）：交易所要求公司披露的
    # 「可能被实施退市风险警示」「可能被终止上市」。必须排除撤销/消除/不存在等否定式标题。
    risk_negations = ("撤销", "申请撤销", "消除", "不存在", "不属于")
    for line in full_text.split("\n"):
        s = line.strip()
        if not s:
            continue
        # 典型写法：「可能被实施退市风险警示」「可能被终止上市」「可能因股价低于面值被终止上市」
        if not (("终止上市" in s or "退市风险警示" in s) and ("可能" in s or "风险提示" in s)):
            continue
        if any(n in s for n in risk_negations):
            continue
        violations.append({
            "rule": "DW", "severity": "high",
            "year": _extract_year_from_reason(s) or current_year,
            "description": ("退市风险提示: " + s)[:80],
        })

    return violations

def _apply_tiered_filter(is_qualified: bool, reason: str,
                         violated_rules: List[str],
                         violation_details: List[dict],
                         external_info: str = "",
                         fin_summary: str = "") -> Tuple[bool, str, List[str]]:
    """泛化证据交叉校验 + 规则②分级×时效过滤"""
    if is_qualified:
        return True, reason, violated_rules

    violated_rules = _normalize_rules(violated_rules)
    if violation_details:
        for vd in violation_details:
            if isinstance(vd.get("rule"), str):
                vd["rule"] = vd["rule"].translate(_RULE_CIRCLED)

    full_text = (fin_summary or "") + "\n" + (external_info or "")

    # ---- Step 1: 泛化证据交叉校验 ----
    # 模型声称的每条违规必须在 external_info（公告标题）中有对应关键词证据
    unverifiable_rules = []
    for rule in violated_rules:
        if rule == "2":
            continue  # 规则②有专门的分级×时效处理
        keywords = RULE_EVIDENCE_KEYWORDS.get(rule, [])
        if keywords and not any(kw in external_info for kw in keywords):
            unverifiable_rules.append(rule)

    if unverifiable_rules:
        remaining = [r for r in violated_rules if r not in unverifiable_rules]
        print(f"  [!] 规则{','.join(unverifiable_rules)}违规缺乏公告标题证据，不予采信")
        if not remaining:
            return True, reason + f"（违规缺乏固定源证据，不予采信）", remaining
        violated_rules = remaining

    # ---- Step 2: 规则②分级×时效过滤（沿用现有逻辑） ----
    if "2" not in violated_rules:
        return False, reason, violated_rules

    # 规则②本地证据校验：固定源公告标题无任何风险关键词 → 模型判断可能来自搜索引擎噪声
    if external_info and not any(kw in external_info for kw in RISK_FLAGS):
        remaining = [r for r in violated_rules if r != "2"]
        if not remaining:
            print(f"  [!] 规则②违规缺乏固定源公告证据，按合规处理")
            return True, reason + "（缺乏固定源证据，规则②不予采信）", remaining
        return False, reason, remaining

    tier_rules = config.get("violation_tier_rules", {})
    current_year = datetime.datetime.now().year

    violations = [vd for vd in (violation_details or []) if str(vd.get("rule", "")) == "2"]

    if violations:
        rule2_valid = False
        for vd in violations:
            severity = vd.get("severity", "")
            if not severity:
                severity = _classify_violation(vd.get("description", "") or reason)
            vyear = vd.get("year")
            if vyear is None or not isinstance(vyear, int):
                vyear = _extract_year_from_reason(vd.get("description", "") or reason)
            if vyear is None:
                vyear = current_year - 10
                print(f"  [!] 规则②违规年份无法提取，默认按10年前处理（{current_year - 10}）")

            lookback = tier_rules.get(severity, {}).get("lookback_years", 3)
            if current_year - vyear <= lookback:
                rule2_valid = True
                break
    else:
        severity = _classify_violation(reason)
        vyear = _extract_year_from_reason(reason)
        lookback = tier_rules.get(severity, {}).get("lookback_years", 3)
        rule2_valid = bool(vyear and current_year - vyear <= lookback)

    if not rule2_valid:
        remaining = [r for r in violated_rules if r != "2"]
        if not remaining:
            return True, reason + "（违规已超过时效窗口，豁免）", remaining
        return False, reason, remaining

    return False, reason, violated_rules

# -------------------- Layer 4: 外部搜索收尾 --------------------
def _deterministic_search(query: str, debug: bool = False) -> str:
    """
    Layer 4: 确定性外部搜索。
    用 requests 直接调搜索引擎，取前 5 条结果标题+摘要。
    不依赖 LLM 内建搜索，不改变 enable_search=False 原则。
    """
    encoded = requests.utils.quote(query)
    results = []

    # Bing 搜索（中国大陆可访问，HTML 结构较稳定）
    # 排除股价/行情类页面噪声
    exclusion = "+-股价+-行情+-走势"
    try:
        url = f"https://www.bing.com/search?q={encoded}{requests.utils.quote(exclusion)}&setlang=zh-cn&count=5"
        resp = requests.get(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }, timeout=12)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            for item in soup.select("#b_results .b_algo")[:5]:
                title_el = item.select_one("h2 a")
                snippet_el = item.select_one(".b_caption p, .b_lineclamp2, .b_snippet, .b_paractl")
                title = title_el.get_text(strip=True) if title_el else ""
                snippet = snippet_el.get_text(strip=True) if snippet_el else ""
                # 跳过纯股价页面（标题仅含股票名+价格）
                if title and not re.match(r'^[\u4e00-\u9fa5]+\s*\d{6}.*[（(].*股价.*[）)]', title):
                    results.append(f"- {title}\n  {snippet}" if snippet else f"- {title}")
    except Exception as e:
        if debug:
            print(f"  [!] Bing 搜索异常: {e}")

    if results:
        return "【外部搜索结果】\n" + "\n".join(results[:5])
    return ""


# Layer 4 高信号关键词：标题含这些才值得触发搜索
L4_HIGH_SIGNAL = [
    "涉案金额", "应诉通知书", "重大诉讼", "诉讼进展", "仲裁进展",
    "关联方资金占用", "违规担保",
]

def _should_trigger_layer4(external_info: str) -> bool:
    """Layer 3 判合规但标题含高信号关键词 → 搜索查漏补缺"""
    return any(kw in external_info for kw in L4_HIGH_SIGNAL)

# -------------------- 主筛选函数 --------------------
def filter_stocks(stock_list: List[str], delay: float = 2.0, debug: bool = False,
                  deadline=None, stats=None) -> List[str]:
    def norm(code: str) -> str:
        return code.split('.')[0] if '.' in code else code
    original_map = {norm(raw): raw for raw in stock_list}
    normalized = list(original_map.keys())
    qualified = []
    partial_mode = deadline is not None and stats is not None
    if stats is not None:
        stats['processed'] = []
        stats['qualified'] = qualified
        stats['deadline_hit'] = False
        stats['llm_failed'] = 0
    _reset_model_health()

    maintain_sources(debug, deadline=deadline)

    print(f"\n筛选 {len(normalized)} 只股票（4层流水线）")
    if debug:
        print("DEBUG模式")
    print("-" * 60)

    # baostock 登录（整个筛选周期一次）
    bs_ok = _bs_login()
    if not bs_ok:
        print("  [!] baostock 不可用，Layer2 金融数据层将全部跳过")

    with open(DEBUG_LOG, "w", encoding="utf-8") as log_file:
        log_file.write(f"=== RUN: {datetime.datetime.now().isoformat()} ===\n")

        for idx, code in enumerate(normalized, 1):
            if partial_mode and datetime.datetime.now() >= deadline:
                stats['deadline_hit'] = True
                print(f"  [截止] AI 过滤到点，已处理 {len(stats['processed'])}/{len(normalized)} 只，剩余透传未过滤")
                break
            if stats is not None:
                stats['processed'].append(code)
            raw_code = original_map[code]
            print(f"[{idx}/{len(normalized)}] {code}")
            log_file.write(f"\n{'='*60}\n")
            log_file.write(f"[{idx}/{len(normalized)}] {code}\n\n")

            # ---- 收集公告标题（Title Layer） ----
            external_info, flagged_lines = collect_external_info(raw_code, debug=debug, log_file=log_file)
            log_file.write(f"  ── 提取的 flagged_lines (RISK_FLAGS) ──\n")
            if flagged_lines:
                for fl in flagged_lines:
                    log_file.write(f"  {fl}\n")
            else:
                log_file.write(f"  (空)\n")

            # ======== Layer 1: 扩展本地扫描（规则②⑤⑦⑪） ========
            local_violations = _local_scan_extended(flagged_lines, external_info)
            if local_violations:
                vd = local_violations[0]
                rules_hit = sorted(set(v["rule"] for v in local_violations))
                print(f"  [SCAN] 标题扫描命中规则{','.join(rules_hit)} | {vd['description'][:50]}")
                print(f"  [FAIL] 剔除（Layer 1）")
                log_file.write(f"\n  ── Layer 1 标题扫描 ──\n")
                for v in local_violations:
                    log_file.write(f"  命中: rule={v['rule']}, severity={v['severity']}, year={v['year']}\n")
                    log_file.write(f"  description: {v['description']}\n")
                log_file.write(f"  结果: 跳过后续层，直接剔除\n")
                continue

            # ======== Layer 2: 金融数据核验（规则①③④⑫） ========
            fin_violations = []
            fin_summary_lines = []
            if bs_ok:
                fin_violations, fin_summary_lines = _check_financial_rules(code, raw_code, debug=debug)
            else:
                fin_summary_lines = ["- baostock 不可用，金融数据层跳过"]

            log_file.write(f"\n  ── Layer 2 金融数据核验 ──\n")
            for line in fin_summary_lines:
                log_file.write(f"  {line}\n")

            if fin_violations:
                vd = fin_violations[0]
                rules_hit = sorted(set(v["rule"] for v in fin_violations))
                print(f"  [DATA] 金融数据命中规则{','.join(rules_hit)} | {vd['description'][:50]}")
                print(f"  [FAIL] 剔除（Layer 2）")
                for v in fin_violations:
                    log_file.write(f"  命中: rule={v['rule']}, severity={v['severity']}, year={v['year']}\n")
                    log_file.write(f"  description: {v['description']}\n")
                log_file.write(f"  结果: 跳过后续层，直接剔除\n")
                continue

            # ======== Layer 3: LLM 兜底判断（无联网搜索，输入确定） ========
            fin_block = ""
            if fin_summary_lines:
                fin_block = "【金融数据核验结果】\n" + "\n".join(fin_summary_lines) + "\n\n"

            augmented_info = fin_block + external_info if external_info else fin_block

            log_file.write(f"\n  ── 发送给模型的 augmented_info ──\n")
            log_file.write(f"{augmented_info[:3000]}\n" if augmented_info else "(空)\n")

            if not external_info.strip():
                print(f"  [!] 外部公告数据为空，仅依赖金融数据")
            elif not debug:
                print(f"  [INFO] 外部信息加载完成 ({len(external_info)}字符)")

            model_qualified, reason, rules, violation_details, model_used = _call_with_fallback(
                code, augmented_info, debug=debug, deadline=deadline)
            log_file.write(f"\n  ── 模型返回 ──\n")
            log_file.write(f"  model: {model_used}\n")
            log_file.write(f"  is_qualified: {model_qualified}\n")
            log_file.write(f"  reason: {reason}\n")
            log_file.write(f"  violated_rules: {rules}\n")
            log_file.write(f"  violation_details: {violation_details}\n")

            if model_used == "none":
                if stats is not None:
                    stats['llm_failed'] = stats.get('llm_failed', 0) + 1
                print("  [FAIL] 全部模型不可用 → 透传（未过滤）")
                log_file.write("  最终: [PASS] 透传（AI 不可用）\n")
                qualified.append(code)
                if idx < len(normalized):
                    time.sleep(delay)
                continue

            is_qualified, reason, rules = _apply_tiered_filter(
                model_qualified, reason, rules, violation_details,
                external_info=external_info, fin_summary=fin_block
            )

            # ======== Layer 4: 外部搜索查漏补缺 ========
            # 仅 Layer 3 判合规 + 标题含高信号关键词时触发（查漏杀）
            l4_triggered = False
            deadline_hit_now = partial_mode and datetime.datetime.now() >= deadline
            if deadline_hit_now:
                stats['deadline_hit'] = True
                if debug:
                    print("  [截止] 跳过 Layer 4 复审，保留 Layer 3 结论")
            if is_qualified and _should_trigger_layer4(external_info) and not deadline_hit_now:
                l4_triggered = True
                search_query = f"{code} 公告 重大诉讼 违规担保 关联方"
                if debug:
                    matched = [kw for kw in L4_HIGH_SIGNAL if kw in external_info]
                    print(f"  [L4] 合规但标题含高信号({','.join(matched)})→ 外部搜索")

                search_results = _deterministic_search(search_query, debug)
                log_file.write(f"\n  ── Layer 4 外部搜索（查漏补缺） ──\n")
                log_file.write(f"  matched_keywords: {[kw for kw in L4_HIGH_SIGNAL if kw in external_info]}\n")
                log_file.write(f"  query: {search_query}\n")
                log_file.write(f"  raw: {search_results[:500] if search_results else '(空)'}\n")

                if search_results:
                    l4_augmented = search_results + "\n\n" + fin_block + external_info
                    retry_q, retry_reason, retry_rules, retry_vd, retry_model = _call_with_fallback(
                        code, l4_augmented, debug=debug, model_hint=model_used, deadline=deadline
                    )
                    log_file.write(f"\n  ── Layer 4 复审模型返回 ──\n")
                    log_file.write(f"  model: {retry_model}\n")
                    log_file.write(f"  is_qualified: {retry_q}\n")
                    log_file.write(f"  reason: {retry_reason}\n")
                    log_file.write(f"  violated_rules: {retry_rules}\n")

                    if retry_q is not None and not retry_q:
                        l4_is_q, l4_reason, l4_rules = _apply_tiered_filter(
                            retry_q, retry_reason, retry_rules, retry_vd,
                            external_info=external_info, fin_summary=fin_block
                        )
                        if not l4_is_q:
                            print(f"  [L4→FAIL] 外部搜索证实违规，覆写Layer 3结果")
                            is_qualified = False
                            reason = l4_reason
                            rules = l4_rules
                            model_qualified = retry_q
                    elif retry_q is not None:
                        if debug:
                            print(f"  [L4] 外部搜索后仍判定合规")
                elif debug:
                    print(f"  [L4] 外部搜索无结果，维持Layer 3合规判定")

            if is_qualified:
                if not model_qualified:
                    print(f"  [OK] 保留（时效豁免/证据不足豁免）")
                    log_file.write(f"  最终: [OK] 保留（豁免）\n")
                else:
                    print(f"  [OK] 保留")
                    log_file.write(f"  最终: [OK] 保留\n")
                qualified.append(code)
            else:
                print(f"  [FAIL] 剔除 | 触发规则: {', '.join(rules) if rules else '无'} | {reason[:80]}")
                log_file.write(f"  最终: [FAIL] 剔除\n")
            if idx < len(normalized):
                time.sleep(delay)

    _bs_logout()
    print("-" * 60)
    print(f"完成，{len(qualified)}/{len(normalized)} 合规")
    if partial_mode and stats.get('deadline_hit'):
        processed_set = set(stats['processed'])
        qualified_set = set(qualified)
        final = [c for c in normalized if c not in processed_set or c in qualified_set]
        print(f"[部分过滤] 已处理 {len(processed_set)} 只（合规 {len(qualified_set)}），"
              f"未处理 {len(normalized) - len(processed_set)} 只透传未过滤")
        return [original_map[code] for code in final]
    return [original_map[code] for code in qualified]

if __name__ == "__main__":
    # test = ["000001.sz", "000858.sz", "600519.sh", "000639.sz", "605177.sh", "002758.sz"]
    test = ["600638.XSHG", "002582.XSHE", "000498.XSHE", "000421.XSHE", "001218.XSHE", "000906.XSHE", "002614.XSHE", "600455.XSHG", "601188.XSHG", "605177.XSHG", "600768.XSHG", "002758.XSHE", "002054.XSHE", "002745.XSHE"]
    result = filter_stocks(test, delay=2.0, debug=True)
    print(f"\n最终合规股票池: {result}")
