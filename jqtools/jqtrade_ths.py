"""聚宽策略交易桥 —— 同花顺跟单(THS_SERVER)。

本模块不能单独运行:必须与同目录的 jqtool.py 一起上传,且聚宽侧改名为
jqtrade.py。jqtool 在 import 阶段 `import jqtrade`,成功后把本模块 __all__
里的公开名字注入自己,策略侧仍然只 `from jqtool import *`。

test 模式语义(与其余三桥统一):回测里装装饰器并真转发,用来验证整条链路;
模拟盘里自动降级回 off,一条信号都不发。也就是说 test 只该出现在回测配置里。

账户:信号里不带账户,服务端按策略名决定跟哪个账户(见 THS_TOKEN 与策略名约定)。
撤单只记日志不转发(同花顺侧无撤单接口)。
"""

import atexit
import collections
import hashlib
import json
import sys
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from functools import wraps
from urllib.error import URLError
try:
    from jqtools import jqtool as _jq   # 仓库内:与测试/调用方共用同一个模块实例
except ImportError:                     # 上传到聚宽后是同目录顶层模块
    import jqtool as _jq

__all__ = [
    "get_asset", "get_positions", "get_orders", "get_trades",
    "check_ths_jq_sync", "check_qmt_jq_sync",
    "ths_send_signal", "ths_health", "ths_preheat",
]



# ============================================================
# 同花顺跟单桥配置（LingTradeBridge HTTP 信号服务）
# ============================================================
# 跟单器默认监听 127.0.0.1:8765（见 LingTradeBridge/DEFAULT_CONFIG.http_port）。
# 注意：策略跑在聚宽云端时，"127.0.0.1" 指的是聚宽那台机器，收不到你本机的信号 ——
#       这种情况下要么在聚宽侧用 Redis 通道（tools_ths_redis.py），
#       要么把 THS_SERVER 指向能访问到跟单器的地址（需自行做内网穿透/端口映射,
#       且 HTTP 是明文，务必先改掉默认 Token）。
THS_SERVER = "http://127.0.0.1:8765"
# 鉴权 Token，必须与跟单器配置项 http_api_token 完全一致（请求头 Authorization: Bearer <token>）。
THS_TOKEN = "your_ths_bridge_token"

# 信号超时：跟单器在 HTTP 线程里同步执行键盘下单（含逐键延迟/等弹窗），
# 一笔单几秒很正常，这里给足 60s。超时不代表没下单 —— 跟单器可能仍在执行，
# 且它会按 signal_id 去重，所以本模块**不自动重试**，只报失败让人工核对。
SIGNAL_TIMEOUT = 60
# 查询超时：/account /positions 等是读界面表格，正常 < 2s；读不到会返回 503。
QUERY_TIMEOUT = 8

# 买入现金预检：True 时 buy 前先读同花顺「资金明细」可用金额，按可用资金整手化调股数。
# 默认 False —— 读账户会切换同花顺页签、和键盘下单抢界面,盘中反而添乱；
# 跟单器本身有买入价格上限/比例控制，资金不足时下单客户端会自己拒单。
THS_BUY_CASH_PRECHECK = False

# 买入金额预检：留 0.5% 现金当手续费/价格波动 buffer（仅 THS_BUY_CASH_PRECHECK=True 生效）
BUY_CASH_BUFFER = 0.005
# A股 1 手 = 100 股（主板/创业板通用；科创板 688xxx 是 200，需要时自行扩展）
LOT_SIZE = 100

DEBUG = False  # True = dry-run，只打 [DEBUG] 日志不发信号（不会碰跟单器/同花顺）


def _get_strategy_name():
    """策略名:仅作跟单器日志/记账标识,不做过滤。

    来源优先级:g._strategy_name → 调用栈上策略模块的 STRATEGY_NAME → "未命名策略"
    """
    g = _jq._find_from_stack('g')
    if g is not None:
        name = getattr(g, '_strategy_name', None)
        if name and name != "未命名策略":
            return str(name)
    for globals_dict, _module_name in _jq._walk_caller_frames():
        name = globals_dict.get('STRATEGY_NAME')
        if name:
            return str(name)
    return "未命名策略"


# ============================================================
# HTTP 通用层（信号投递 + 查询）
# ============================================================

class _ThsBridgeError(Exception):
    """跟单桥传输/协议/服务端错误（非"下单失败"业务结果本身）。"""

    def __init__(self, message, status_code=None, payload=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


def _ths_url(path):
    """构造跟单桥完整 URL；THS_SERVER 自动补 http:// 前缀。"""
    base = THS_SERVER
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    return f"{base}{path}"


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0")
_direct_opener = None


def _ths_uses_loopback():
    """THS_SERVER 是否指向本机（决定要不要绕开系统代理）。"""
    host = urllib.parse.urlsplit(_ths_url("/")).hostname or ""
    return host in _LOOPBACK_HOSTS


def _ths_open(req, timeout):
    """发请求。

    本机地址**必须绕开系统代理**：开着 Clash/Surge 之类的机器上，系统代理
    会把 http://127.0.0.1:8765 也当成外网请求转发出去，于是跟单桥收不到任何
    东西，报出来的却是 404 / 网络异常 —— 排查时特别容易误判成"桥没启动"。
    urllib 默认读环境里的代理设置，这里对回环地址显式用空 ProxyHandler。
    """
    global _direct_opener
    if _ths_uses_loopback():
        if _direct_opener is None:
            _direct_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
        return _direct_opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _ths_headers():
    """按当前 THS_TOKEN 动态构造请求头（便于测试改 Token）。"""
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Authorization": "Bearer " + THS_TOKEN,
    }


def _gen_request_id() -> str:
    """生成 8 字符 request_id(短 uuid 十六进制),用于串联同一调用的多条 log。"""
    return uuid.uuid4().hex[:8]


def _ths_request(method, path, *, payload=None, timeout=None, request_id=None):
    """调跟单桥 HTTP 接口（JSON）。

    Returns:
        dict: 响应 JSON（已确认 ok != False）

    Raises:
        _ThsBridgeError: 网络异常 / 4xx-5xx / 响应非 JSON / ok=false
    """
    rid = request_id or '-'
    url = _ths_url(path)
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=_ths_headers(), method=method)
    try:
        with _ths_open(req, timeout or QUERY_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        detail = ""
        try:
            detail = str((json.loads(raw.decode("utf-8")) or {}).get("error") or "")
        except Exception:
            detail = raw.decode("utf-8", "replace")[:120]
        if e.code == 401:
            msg = "HTTP 401 unauthorized: THS_TOKEN 与跟单器「HTTP Token」不一致"
        elif e.code == 503:
            msg = f"跟单桥暂时不可用(503): {detail or '同花顺未就绪/未停在交易界面'}"
        else:
            msg = f"HTTP {e.code}: {detail or 'no body'}"
        _jq.log.error(f"[THS] ✗ {method} {path} request_id={rid} {msg}")
        raise _ThsBridgeError(msg, status_code=e.code)
    except Exception as e:
        _jq.log.error(f"[THS] ✗ network fail {method} {path} request_id={rid} err={e}")
        raise _ThsBridgeError(f"网络异常: {e}", payload={"type": type(e).__name__, "message": str(e)})

    try:
        body = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception as e:
        _jq.log.error(f"[THS] ✗ json parse fail {method} {path} request_id={rid} err={e}")
        raise _ThsBridgeError(f"响应解析失败: {e}")

    if isinstance(body, dict) and body.get("ok") is False:
        raise _ThsBridgeError(str(body.get("error") or "服务端返回 ok=false"))
    return body if isinstance(body, dict) else {}


# ============================================================
# 代码格式转换（聚宽 / 同花顺）
# ============================================================

def _ths_exchange(code):
    """6 位裸码 → 交易所后缀 'SH' / 'SZ' / 'BJ'。

    规则(和同花顺界面习惯一致,不查行情表):
      6/9/5 开头 → SH(沪市主板/科创板/沪基金/沪B)
      4/8 开头   → BJ(北交所)
      其余(0/1/2/3) → SZ(深市主板/创业板/深基金/深B)
    """
    c = str(code or "").strip().upper()
    if c.startswith(("6", "9", "5")):
        return "SH"
    if c.startswith(("4", "8")):
        return "BJ"
    return "SZ"


def _ths_to_jq(code):
    """同花顺代码（600519 / 600519.SH / 000001）→ 聚宽代码（600519.XSHG / 000001.XSHE）。

    无法识别的返回 ""（调用方跳过,不猜）。
    """
    c = str(code or "").strip().upper()
    if not c:
        return ""
    if "." in c:
        base, _, suffix = c.partition(".")
        if not base.isdigit():
            return ""
        suffix_map = {"SH": "XSHG", "SZ": "XSHE", "BJ": "BJ",
                      "XSHG": "XSHG", "XSHE": "XSHE"}
        return f"{base}.{suffix_map.get(suffix, suffix)}"
    if not c.isdigit():
        return ""
    return f"{c}.{'XSHG' if _ths_exchange(c) == 'SH' else ('BJ' if _ths_exchange(c) == 'BJ' else 'XSHE')}"


def _jq_to_ths(code):
    """聚宽代码（600519.XSHG）→ 同花顺风格（600519.SH）；裸码按规则补后缀。"""
    c = str(code or "").strip().upper()
    if not c:
        return ""
    if "." in c:
        base, _, suffix = c.partition(".")
        suffix_map = {"XSHG": "SH", "XSHE": "SZ", "BJ": "BJ"}
        return f"{base}.{suffix_map.get(suffix, suffix)}"
    if not c.isdigit():
        return c
    return f"{c}.{_ths_exchange(c)}"


def _ths_bare_code(code):
    """任意格式 → 6 位裸码（同花顺键盘下单用裸码）。"""
    return str(code or "").strip().upper().split(".")[0]


# ============================================================
# 结果构造 / 信号投递
# ============================================================

def _make_result(success, order_id, message):
    """构造 {success, order_id, message} 三字段结果。

    本模块没有真正的订单号（下单是同花顺客户端做的），order_id 位放 signal_id，
    方便拿到跟单器日志里 grep 同一条信号。
    """
    return {"success": success, "order_id": order_id, "message": message}


# 跟单器 submit_signal 的返回状态 → (是否成功, 人话说明)
_SIGNAL_STATUS_TEXT = {
    "accepted": (True, "信号已受理(跟单器已开始下单)"),
    "duplicate": (True, "重复信号(跟单器已跟过同一 signal_id,未重复下单)"),
    "filtered": (False, "被跟单器规则过滤(比例换算后不足最小下单量/价格超上限/忽略买卖方向)"),
    "not_following": (False, "跟单器当前不在跟单状态(未点[开始跟单]),信号被丢弃"),
}


def _post_signal(security, action, amount, price, *, request_id=None, extra=None):
    """把一条信号 POST 到跟单器 /signal，返回 {success, order_id, message}。

    Args:
        security: 聚宽代码（000001.XSHE）或裸码
        action: "buy" / "sell" / "preheat"
        amount: 股数（preheat 时为 0）
        price: 信号价（preheat 时为 0）
        extra: 额外字段（如 preheat 用），并入请求体

    Raises:
        _ThsBridgeError: 传输层失败（caller 决定是否告警）
    """
    rid = request_id or '-'
    code = _ths_bare_code(security)
    strategy_name = _get_strategy_name()
    ts = _jq._get_timestamp()
    signal_id = f"{strategy_name}:{code}:{action}:{abs(int(amount))}:{int(time.time() * 1000)}"

    payload = {
        "msg_version": "1.0",
        "signal_id": signal_id,
        "strategy_name": strategy_name,
        "security": str(security or code),
        "action": action,
        "current_price": float(price or 0),
        "amount_diff": abs(int(amount)),
        "trade_value": round(float(price or 0) * abs(int(amount)), 2),
        "xdsj": ts,
        "current_time": time.time(),
    }
    if extra:
        payload.update(extra)

    _jq.log.debug(f"[THS信号] request_id={rid} {code} {action} {abs(int(amount))}股 @{price} signal_id={signal_id}")
    body = _ths_request("POST", "/signal", payload=payload,
                        timeout=SIGNAL_TIMEOUT, request_id=rid)

    status = str(body.get("status") or "")
    success, text = _SIGNAL_STATUS_TEXT.get(status, (False, f"跟单器返回未知状态: {status or '(空)'}"))
    if success:
        _jq.log.info(f"[THS信号受理] request_id={rid} {code} {action} {abs(int(amount))}股 @{price} status={status}")
    else:
        _jq.log.error(f"[THS信号未执行] request_id={rid} {code} {action} {abs(int(amount))}股 @{price} status={status} {text}")
    return _make_result(success, signal_id, text)


def ths_send_signal(security, action, amount, price=0):
    """手工发一条信号（不经过 order_* 装饰器）。

    适用场景:策略在非 order_* 路径上自己算出了要下的单（比如按目标仓位表直接下单），
    或者想发预热信号。注意本函数**不受 trade_mode 控制**，调用即发。

    Args:
        security: 聚宽代码或裸码
        action: "buy" / "sell" / "preheat"
        amount: 股数（preheat 传 0）
        price: 信号价（0 表示不提供价格；跟单器买入价格上限过滤会拿不到价）

    Returns:
        dict: {success, order_id(signal_id), message}
    """
    rid = _gen_request_id()
    act = str(action or "").strip().lower()
    if act in ("买入",):
        act = "buy"
    elif act in ("卖出",):
        act = "sell"
    if act not in ("buy", "sell", "preheat"):
        return _make_result(False, None, f"不支持的动作: {action!r}(只支持 buy/sell/preheat)")
    if DEBUG:
        _jq.log.debug(f"[DEBUG] request_id={rid} 跳过发送: {security} {act} {amount}股 @{price}")
        return _make_result(True, None, "DEBUG 模式未发送")
    try:
        return _post_signal(security, act, amount, price, request_id=rid)
    except _ThsBridgeError as e:
        return _make_result(False, None, str(e))


def ths_preheat():
    """发预热信号:让跟单器提前激活下单窗口(不下单),首个真实信号零延迟。"""
    return ths_send_signal("", "preheat", 0, 0)


def ths_health():
    """健康检查（GET /health，免鉴权）。

    Returns:
        bool: True=跟单器 HTTP 服务活着（不代表同花顺/跟单状态就绪）
    """
    try:
        body = _ths_request("GET", "/health", timeout=3)
    except _ThsBridgeError:
        return False
    return bool(body.get("ok"))


# ============================================================
# 查询结果归一化（同花顺界面表格 → 结构化 dict）
# ============================================================

def _pick(row, *names, default=None):
    """按列名候选取值；空串/占位符统一成 default。"""
    for name in names:
        if name in row:
            v = row.get(name)
            if v in (None, "", "-", "--", "－", "—"):
                continue
            return v
    return default


def _as_int(v, default=0):
    try:
        return int(round(float(str(v).replace(",", ""))))
    except Exception:
        return default


def _as_float(v, default=0.0):
    try:
        return float(str(v).replace(",", ""))
    except Exception:
        return default


def _normalize_position_row(row):
    """持仓表一行 → {stock_code, code, volume, can_use_volume, ...}。

    stock_code 用同花顺风格（600519.SH），
    对账时统一转聚宽代码再比。
    """
    raw_code = str(_pick(row, "证券代码", "股票代码", "代码", default="") or "")
    code = _ths_bare_code(raw_code)
    if not code:
        return None
    return {
        "stock_code": _jq_to_ths(code),
        "code": code,
        "volume": _as_int(_pick(row, "股票余额", "证券数量", "持股数量", "数量", "实际数量")),
        "can_use_volume": _as_int(_pick(row, "可用余额", "可用数量", "可用股数", "可卖数量", "可用")),
        "cost_price": _as_float(_pick(row, "成本价", "成本价格", "参考成本价")),
        "price": _as_float(_pick(row, "市价", "现价", "最新价")),
        "market_value": _as_float(_pick(row, "市值", "参考市值", "最新市值")),
    }


def _normalize_order_row(row):
    """委托表一行 → {stock_code, order_id, status, direction, price, volume, ...}"""
    raw_code = str(_pick(row, "证券代码", "股票代码", "代码", default="") or "")
    code = _ths_bare_code(raw_code)
    if not code:
        return None
    return {
        "stock_code": _jq_to_ths(code),
        "code": code,
        "order_id": str(_pick(row, "委托编号", "合同编号", "申请编号", "委托序号", default="") or ""),
        "direction": str(_pick(row, "买卖标志", "操作", "买卖方向", "委托类别", default="") or ""),
        "status": str(_pick(row, "备注", "状态", "委托状态", "处理结果", default="") or ""),
        "price": _as_float(_pick(row, "委托价格", "委托价", "价格")),
        "volume": _as_int(_pick(row, "委托数量", "委托量")),
        "traded_volume": _as_int(_pick(row, "成交数量", "已成交数量")),
        "cancelled_volume": _as_int(_pick(row, "撤销数量", "已撤数量")),
        "time": str(_pick(row, "委托时间", "时间", default="") or ""),
        "date": str(_pick(row, "委托日期", "日期", default="") or ""),
    }


def _normalize_deal_row(row):
    """成交表一行 → {stock_code, trade_id, direction, price, volume, amount, ...}"""
    raw_code = str(_pick(row, "证券代码", "股票代码", "代码", default="") or "")
    code = _ths_bare_code(raw_code)
    if not code:
        return None
    return {
        "stock_code": _jq_to_ths(code),
        "code": code,
        "trade_id": str(_pick(row, "成交编号", "合同编号", "成交序号", default="") or ""),
        "direction": str(_pick(row, "买卖标志", "操作", "买卖方向", default="") or ""),
        "price": _as_float(_pick(row, "成交价格", "成交价", "价格")),
        "volume": _as_int(_pick(row, "成交数量", "数量")),
        "amount": _as_float(_pick(row, "成交金额", "金额")),
        "time": str(_pick(row, "成交时间", "时间", default="") or ""),
        "date": str(_pick(row, "成交日期", "日期", default="") or ""),
    }


def _rows_of(body):
    rows = body.get("rows")
    return rows if isinstance(rows, list) else []


# ============================================================
# 同花顺查询（模块级）
# ============================================================

def ths_query_account():
    """资金明细 → {cash, available_money, m_dAvailable, m_dBalance}（多字段名兜底）。

    同花顺「资金明细」的「可用金额」当 cash；「总资产」当 balance。
    读不到返回 None（界面没开/不在交易页/无辅助功能权限时 → 503）。
    """
    try:
        body = _ths_request("GET", "/account", timeout=QUERY_TIMEOUT)
    except _ThsBridgeError as e:
        _jq.log.error(f"[THS] ths_query_account 失败: {e}")
        return None
    account = body.get("account")
    if not isinstance(account, dict):
        _jq.log.error(f"[THS] ths_query_account 响应无 account 字段: {str(body)[:120]}")
        return None
    cash = _as_float(_pick(account, "可用金额", "可用资金", "可用余额", "资金可用金额"))
    balance = _as_float(_pick(account, "总资产", "资产总值", "资金余额", "总市值"))
    return {
        "cash": cash,
        "available_money": cash,
        "m_dAvailable": cash,
        "m_dBalance": balance,
        "raw": account,
    }


def ths_query_positions():
    """持仓表 → list[{stock_code, code, volume, can_use_volume, ...}]；读不到返回 None。"""
    try:
        body = _ths_request("GET", "/positions", timeout=QUERY_TIMEOUT)
    except _ThsBridgeError as e:
        _jq.log.error(f"[THS] ths_query_positions 失败: {e}")
        return None
    out = []
    for row in _rows_of(body):
        if not isinstance(row, dict):
            continue
        item = _normalize_position_row(row)
        if item is not None:
            out.append(item)
    return out


def ths_query_position(security):
    """查单只持仓（全量拉取后按裸码过滤）。"""
    code = _ths_bare_code(security)
    positions = ths_query_positions()
    if positions is None:
        return None
    for p in positions:
        if p.get("code") == code:
            return p
    return None


def ths_query_orders():
    """委托表 → list[dict]；读不到返回 None。"""
    try:
        body = _ths_request("GET", "/orders", timeout=QUERY_TIMEOUT)
    except _ThsBridgeError as e:
        _jq.log.error(f"[THS] ths_query_orders 失败: {e}")
        return None
    out = []
    for row in _rows_of(body):
        if not isinstance(row, dict):
            continue
        item = _normalize_order_row(row)
        if item is not None:
            out.append(item)
    return out


def ths_query_deals():
    """成交表 → list[dict]；读不到返回 None。"""
    try:
        body = _ths_request("GET", "/deals", timeout=QUERY_TIMEOUT)
    except _ThsBridgeError as e:
        _jq.log.error(f"[THS] ths_query_deals 失败: {e}")
        return None
    out = []
    for row in _rows_of(body):
        if not isinstance(row, dict):
            continue
        item = _normalize_deal_row(row)
        if item is not None:
            out.append(item)
    return out


def _strip_injected_price(args):
    """检测并剥离 ensure_price 追加到末尾的 price 参数"""
    if len(args) >= 3 and isinstance(args[-1], (int, float)):
        price = float(args[-1])
        return args[:-1], price
    return args, 0


def _resolve_actual_price(args, kwargs, security):
    """从 order_* 的 args/kwargs 解析价格；0 表示"不限价"。

    优先级: style.limit_price > 位置参数末尾注入的价格。
    本模块不查行情：order_value 不传价时 amount=0，push_order 会跳过转发（打日志）。
    """
    real_args, injected_price = _strip_injected_price(args)
    style = kwargs.get('style')
    if not style and len(real_args) >= 3 and hasattr(real_args[2], 'limit_price'):
        style = real_args[2]
    if style is not None and hasattr(style, 'limit_price') and style.limit_price > 0:
        return style.limit_price
    return injected_price if injected_price > 0 else 0


def _adjust_buy_to_cash(security, amount, actual_price):
    """buy 时按同花顺可用资金调股数（默认关闭,见 THS_BUY_CASH_PRECHECK）。

    逻辑:
      - 开关关闭 / amount<=0 / price<=0 → 原样返回 (amount, False)
      - 查不到账户（界面没开等）→ 不动 (amount, False)，让客户端自己拒单
      - affordable = int(cash × (1-buffer) / price)，向下整手化

    Returns:
        (adjusted_amount, was_adjusted)
    """
    if not THS_BUY_CASH_PRECHECK:
        return amount, False
    if amount <= 0 or actual_price <= 0:
        return amount, False
    asset = ths_query_account()
    if not asset:
        return amount, False
    cash = asset.get("cash", 0)
    if not isinstance(cash, (int, float)) or cash <= 0:
        return amount, False
    affordable_raw = int(cash * (1 - BUY_CASH_BUFFER) / actual_price)
    affordable_lot = (affordable_raw // LOT_SIZE) * LOT_SIZE
    if affordable_lot <= 0:
        return 0, True
    if amount > affordable_lot:
        return affordable_lot, True
    return amount, False


# ============================================================
# 派发 + 告警
# ============================================================

def _dispatch_to_ths(security, action, amount, actual_price, *, request_id=None):
    """把一笔买卖转成信号发给跟单器，返回 {success, order_id, message}。

    - DEBUG=True: 只写一行日志，不真发，返回 None
    """
    if DEBUG:
        _jq.log.debug(f"[DEBUG] request_id={request_id or '-'} {security} {action} {amount}股 @{actual_price} (跳过)")
        return None
    result = _post_signal(security, action, abs(int(amount)), actual_price, request_id=request_id)
    _jq.log.debug(f"[已推送] request_id={request_id or '-'} {security} {action} {amount}股 @{actual_price}")
    return result


def _format_ths_failure_message(security, action, display, actual_price, reason, max_len=180):
    """构造失败消息，聚宽 send_message 200 字符硬上限，留 20 字符缓冲。"""
    prefix = f"同花顺信号失败: {security} {action} {display} @{actual_price}\n原因: "
    available = max_len - len(prefix) - 3
    if available > 0 and len(reason) > available:
        return prefix + reason[:available] + "..."
    return prefix + reason


def _format_ths_success_message(security, action, display, actual_price, signal_id, max_len=180):
    """构造受理成功消息（只是"信号已受理"，不是成交回执）。"""
    msg = f"同花顺信号已受理: {security} {action} {display} @{actual_price}\nsignal: {signal_id}"
    if len(msg) > max_len:
        return msg[:max_len - 3] + "..."
    return msg


def _notify_ths_order_failure(security, action, display, actual_price, reason, *, request_id=None):
    """信号失败: log.error + send_feishu（直发,不走 send_message,避免通道自身失败漏告）。"""
    _jq.log.error(f"[THS信号失败] request_id={request_id or '-'} {security} {action} {display} @{actual_price} 原因: {reason}")
    _jq.send_feishu(_format_ths_failure_message(security, action, display, actual_price, reason))


def _notify_ths_order_success(security, action, display, actual_price, signal_id, *, request_id=None):
    """信号受理: log.info + send_feishu。"""
    _jq.log.info(f"[THS信号受理] request_id={request_id or '-'} {security} {action} {display} @{actual_price} signal={signal_id}")
    _jq.send_feishu(_format_ths_success_message(security, action, display, actual_price, signal_id))


# ============================================================
# push_order 装饰器
# ============================================================

def push_order(func):
    """包装下单函数：先调用聚宽原版，再按函数名分支追加信号转发。

    覆盖 6 种 order_* 签名（按 func.__name__ 分支）:
    - 'order_value':        args[1] 是元,换算 amount = int(abs(value)/actual_price)
    - 'order_target':       args[1] 是目标股数,按当前持仓差额计算实际买卖量
    - 'order_target_value': 同 order_target
    - 'cancel_order':       同花顺键盘无法可靠撤单 → 只打日志,不转发
    - 其他 (order/order_shares): args[1] 是正负股数,正数买/负数卖

    仅 enable_trade_mode("test")（限回测）或 live+sim_trade 会安装本装饰器；
    test 下 wrapper 与 live 走同一条转发路径，不再有「此功能已停用」这回事。
    """
    if getattr(func, '_push_order_wrapped', False):
        return func

    is_value_func = func.__name__ == 'order_value'
    is_target_func = func.__name__ in ('order_target', 'order_target_value')
    is_cancel_func = func.__name__ == 'cancel_order'

    @wraps(func)
    def wrapper(*args, **kwargs):
        result = func(*args, **kwargs)

        if is_cancel_func:
            # 撤单：同花顺键盘自动化没法可靠定位某笔委托去撤，只记日志不转发
            request_id = _gen_request_id()
            order_arg = args[0] if args else None
            order_id = getattr(order_arg, "order_id", None)
            _jq.log.info(
                f"[THS撤单] request_id={request_id} 已调用聚宽原版 cancel_order(order_id={order_id});"
                f"同花顺键盘跟单不支持撤单转发,请在客户端人工撤单"
            )
            return result

        try:
            request_id = _gen_request_id()
            security = args[0] if args else ""
            param = args[1] if len(args) >= 2 else 0
            actual_price = _resolve_actual_price(args, kwargs, security)

            if is_value_func:
                value = float(param)
                amount = int(abs(value) / actual_price) if actual_price > 0 else 0
                action = "buy" if value > 0 else "sell"
                display = f"{value}元"
            elif is_target_func:
                target_amount = abs(param)
                current_amount = 0
                ctx = _jq._find_context_from_stack()
                if ctx:
                    pos = ctx.portfolio.positions.get(security)
                    if pos:
                        current_amount = int(pos.total_amount)
                if target_amount == 0:
                    action = "sell"
                    amount = current_amount
                elif target_amount > current_amount:
                    action = "buy"
                    amount = target_amount - current_amount
                else:
                    action = "sell"
                    amount = current_amount - target_amount
                display = f"{int(param)}股"
            else:
                amount = abs(param)
                action = "buy" if param > 0 else "sell"
                display = f"{int(param)}股"

            if amount <= 0:
                _jq.log.debug(f"[THS跳过] request_id={request_id} {security} {action} 数量为0,不转发")
                return result

            if action == "buy":
                adjusted_amount, was_adjusted = _adjust_buy_to_cash(security, amount, actual_price)
                if adjusted_amount == 0 and amount > 0:
                    _jq.log.warning(
                        f"[THS金额预检] request_id={request_id} {security} 可用资金不足1手"
                        f"({actual_price}),跳过本次 buy({amount}股)"
                    )
                    return result
                if was_adjusted:
                    _jq.log.info(
                        f"[THS金额预检] request_id={request_id} {security} {action} {amount}股 → "
                        f"调整为 {adjusted_amount}股 (资金不足,整手化)"
                    )
                amount = adjusted_amount

            _jq.log.debug(
                f"[THS最终下单] request_id={request_id} {security} {action} {amount}股 @{actual_price}"
            )

            try:
                signal_result = _dispatch_to_ths(security, action, amount, actual_price, request_id=request_id)
            except (URLError, TimeoutError, ConnectionError) as e:
                _jq.log.debug(f"[THS网络异常] request_id={request_id} {type(e).__name__}: {e}")
                _notify_ths_order_failure(security, action, display, actual_price,
                                          f"网络异常: {type(e).__name__}: {e}",
                                          request_id=request_id)
                return result
            except Exception as e:
                _jq.log.debug(f"[THS派发异常] request_id={request_id} {type(e).__name__}: {e}")
                _notify_ths_order_failure(security, action, display, actual_price,
                                          f"派发异常: {type(e).__name__}: {e}",
                                          request_id=request_id)
                return result

            if signal_result is not None and not signal_result.get('success', False):
                _notify_ths_order_failure(security, action, display, actual_price,
                                          signal_result.get('message', '未知失败'),
                                          request_id=request_id)
            elif signal_result is not None and signal_result.get('success', False):
                _notify_ths_order_success(security, action, display, actual_price,
                                          signal_result.get('order_id'), request_id=request_id)

        except ValueError as e:
            _jq.log.debug(f"[参数异常] request_id={request_id} {type(e).__name__}: {e}")
        except Exception as e:
            _jq.log.debug(f"[THS信号解析异常] request_id={request_id} {type(e).__name__}: {e}")

        return result

    wrapper._push_order_wrapped = True
    return wrapper


def push_send_message(func):
    """包装聚宽 send_message，在原版基础上追加 send_feishu。

    调用顺序：原 send_message 先，飞书通道后；两路异常互不阻塞。
    由运行期钩子在 is_sim_trade 或 trade_mode='test' 环境安装。
    """
    if getattr(func, '_push_send_message_wrapped', False):
        return func

    @wraps(func)
    def wrapper(msg, *args, **kwargs):
        try:
            result = func(msg, *args, **kwargs)
        except Exception as e:
            _jq.log.debug(f"[send_message] 原版调用失败: {e}")
            result = None
        try:
            _jq.send_feishu(str(msg))
        except Exception as e:
            _jq.log.debug(f"[send_message] 飞书发送异常: {e}")
        return result

    wrapper._push_send_message_wrapped = True
    return wrapper


# ============================================================
# 交易模块装饰器安装 + 公开切换 API
# ============================================================

def enable_trade_mode(mode):
    """切换交易模式。语义与中信版一致：回测里 test 真转发，模拟盘里 test 降级 off。

    本桥只提供「怎么装装饰器」这一个动作，模式判断全部在基础库的
    `_apply_trade_mode` 里，四套桥共用同一份语义。
    """
    return _jq._apply_trade_mode(
        mode,
        install_order_decorators=_install_order_decorators,
        after_apply=None,
    )


def _install_order_decorators():
    """从调用栈找到策略 globals，按 trade_mode 幂等包装 order_*。"""
    order_funcs = ['order', 'order_target', 'order_shares',
                   'order_target_value', 'order_value', 'cancel_order']

    for globals_dict, module_name in _jq._walk_caller_frames():
        if 'order' in globals_dict:
            replaced_names = []
            for name in order_funcs:
                if name in globals_dict:
                    original = globals_dict[name]
                    globals_dict[name] = push_order(original)
                    replaced_names.append(name)
            _jq.log.debug(
                f"[jq_ths] order_* 已包装(trade_mode={_jq._default_ctx.trade_mode}),"
                f"模块={module_name},替换: {replaced_names}"
            )
            break
    else:
        _jq.log.debug("[jq_ths] 未找到策略模块的 order 函数")


# ============================================================
# 公开查询入口
# ============================================================

def get_asset():
    """查询同花顺账户资金（读界面「资金明细」）。"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[THS错误] get_asset 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[THS错误] get_asset 在 trade_mode=off 下不可用")
        return None
    return ths_query_account()


def get_positions(security=None):
    """查询同花顺持仓；security 为聚宽代码或裸码，不传返回全部。"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[THS错误] get_positions 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[THS错误] get_positions 在 trade_mode=off 下不可用")
        return None
    if security:
        return ths_query_position(security)
    return ths_query_positions()


def get_orders():
    """查询同花顺当日委托（读界面「委托」）。"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[THS错误] get_orders 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[THS错误] get_orders 在 trade_mode=off 下不可用")
        return None
    return ths_query_orders()


def get_trades():
    """查询同花顺当日成交（读界面「成交」）。"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[THS错误] get_trades 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[THS错误] get_trades 在 trade_mode=off 下不可用")
        return None
    return ths_query_deals()


# ============================================================
# 持仓对账通知（check_ths_jq_sync / check_qmt_jq_sync 别名）
# ============================================================

# send_message 由调用方策略（`from jqdata import *` 后）通过 _find_from_stack 注入；
# 本模块不主动 import jqdata，避免触发其内嵌的 Redis 连接逻辑。

_SECTION_MAX_LEN = 150   # 单 section（"同花顺持仓：..."）超长退化为摘要


def _normalize_ths_positions(raw):
    """[{stock_code:'600519.SH', volume:n}, ...] → {jq_code: volume}；跳过北交所。"""
    out = {}
    for p in raw or []:
        if not isinstance(p, dict):
            continue
        ths_code = p.get("stock_code", "")
        if not ths_code:
            continue
        if ".BJ" in ths_code.upper():
            continue
        jq_code = _ths_to_jq(ths_code)
        if not jq_code:
            continue
        out[jq_code] = int(p.get("volume", 0) or 0)
    return out


def _build_diff_message(diffs):
    """diff 列表拼成多行分组通知；单 section 超长退化为 `...等N只` 摘要。

    格式（仅在有差异时输出）：
        警告：同花顺持仓与JQ不一致
        同花顺持仓：600519.XSHG、000001.XSHE（共2只）
        JQ持仓：301236.XSHE
    """
    if not diffs:
        return ""

    ths_only = [d['code'] for d in diffs if d['side'] == 'ths_only']
    jq_only = [d['code'] for d in diffs if d['side'] == 'jq_only']
    title = '警告：同花顺持仓与JQ不一致'

    def section(label, codes):
        if not codes:
            return None
        body = '、'.join(codes)
        full_section = f"{label}：{body}（共{len(codes)}只）"
        if len(full_section) <= _SECTION_MAX_LEN:
            return full_section
        return f"{label}：...等{len(codes)}只"

    sections = [s for s in (section('同花顺持仓', ths_only), section('JQ持仓', jq_only)) if s]
    return '\n'.join([title] + sections)


def check_ths_jq_sync():
    """对比 JQ 与同花顺持仓股票集合，集合不一致时通过 send_message + send_feishu 双通道通知。

    从 _default_ctx.context（setup_quant / _resolve_runtime_context 缓存）取 context，
    **不接 context 参数**；为 None 时直接返回错误报告。

    只比对持仓股票代码（set 比对），不比对数量 —— 数量差异属正常调仓副作用。
    支持所有 run_params.type：回测场景下 JQ portfolio 是模拟持仓、同花顺是真实账户，
    两者天然不一致，调用方可借此核对回测 vs 实盘的偏差。
    单条 ≤ 200 字符，超长截断为 `...共N只`；只检测 + 通知，**不做自动对冲**。

    Returns:
        dict: {'diffs': [{code, side}], 'sent': bool, 'errors': [str]}
              side: 'jq_only' / 'ths_only'
    """
    context = _jq._resolve_runtime_context()
    if context is None:
        _jq.log.debug("[对账] [err] context 未初始化,setup_quant 未调用或 auto-setup 未触发")
        return {'diffs': [], 'sent': False, 'errors': ['context 未初始化（setup_quant 未调用？）']}

    run_type = getattr(getattr(context, 'run_params', None), 'type', None)
    _jq.log.debug(f"[对账] [run] run_type={run_type}")

    report = {'diffs': [], 'sent': False, 'errors': []}

    try:
        jq_positions = {
            code: int(getattr(pos, 'total_amount', 0) or 0)
            for code, pos in context.portfolio.positions.items()
        }
    except Exception as e:
        report['errors'].append(f"jq_positions 读取失败: {e}")
        _jq.log.debug(f"[对账] [err] jq_positions 读取失败:{e}")
        return report

    raw = ths_query_positions()
    if raw is None:
        report['errors'].append("query_positions 返回 None（跟单桥/同花顺不可达）")
        _jq.log.debug("[对账] [err] ths_query_positions 返回 None,跟单桥或同花顺不可达")
        return report

    ths_positions = _normalize_ths_positions(raw)
    jq_keys = set(jq_positions.keys())
    ths_keys = set(ths_positions.keys())

    diffs = [{'code': c, 'side': 'jq_only'} for c in jq_keys - ths_keys]
    diffs += [{'code': c, 'side': 'ths_only'} for c in ths_keys - jq_keys]
    report['diffs'] = diffs

    if not diffs:
        _jq.log.debug(f"[对账] [ok] 持仓一致 run_type={run_type} jq={len(jq_keys)} ths={len(ths_keys)}")
        return report

    msg = _build_diff_message(diffs)
    if not _jq.send_message(msg, channel='weixin'):
        report['errors'].append("send_message 不可用或发送失败")
        _jq.log.debug("[对账] [err] send_message 不可用或发送失败,未发出")
        return report

    report['sent'] = True
    _jq.log.debug(f"[对账] [ok] 通知已发 sent=True 差异={len(diffs)} msg_len={len(msg)}")
    return report


# 同名别名：习惯旧命名的策略不用改函数名
check_qmt_jq_sync = check_ths_jq_sync


# ============================================================
# 基础库钩子（可选，没实现就走基础层默认行为）
# ============================================================

def _setup_hint():
    """setup_quant 补的一句提示:信号目标地址。"""
    return f"[jqtrade] 信号目标={THS_SERVER}/signal"


# ============================================================
# import 时自动初始化（与基础库一致:检测到策略模块上下文才触发）
# ============================================================

try:
    for _strategy_globals, _module_name in _jq._walk_caller_frames():
        if 'write_file' in _strategy_globals or 'log' in _strategy_globals:
            _jq.setup_quant()
            break
except Exception:
    pass
