"""聚宽策略交易桥 —— 大 QMT(LingQMTBridge bigQMT_simple >= 2.3.0)。

本模块不能单独运行:必须与同目录的 jqtool.py 一起上传,且聚宽侧改名为
jqtrade.py。jqtool 在 import 阶段 `import jqtrade`,成功后把本模块 __all__
里的公开名字注入自己,策略侧仍然只 `from jqtool import *`。

协议: POST /api/call,body 为 pickle 序列化的 {method, params},
响应 {"code":0,"data":<base64 pickle>}。

test 模式语义:装饰器照装,但 push_order 转发层直接提示「此功能已停用」并返回
原版结果 —— 不产生任何 QMT 请求,执行效果等同 off。这是大 QMT 桥的既有约定
(LingQMTBridge 无服务端交易开关可临时关),与 mini 桥不同。
"""

import io
import json
import pickle
import threading
import time
import uuid
import urllib.error
import urllib.request
from functools import wraps
from urllib.error import URLError

# 基础库(日志 / 飞书 / 运行期钩子 / trade_mode 状态)全部在 jqtool 里。
# 这里只在**运行时**用 _jq.xxx 访问,模块级不取任何属性 ——
# jqtrade 被 jqtool import 时,jqtool 还处于"部分初始化"状态,
# 模块级读取会拿到 None 或半成品;函数内访问才是最新值。
try:
    from jqtools import jqtool as _jq   # 仓库内:与测试/调用方共用同一个模块实例
except ImportError:                     # 上传到聚宽后是同目录顶层模块
    import jqtool as _jq

__all__ = [
    "get_asset", "get_positions", "get_orders", "get_trades",
    "check_qmt_jq_sync",
]



# ============================================================
# QMT 配置（大 QMT / LingQMTBridge bigQMT_simple ≥2.3.0）
# ============================================================
# LingQMTBridge HTTP 桥地址（qmt_server.py 部署在 QMT 策略编辑器中）。
# 新协议: POST /api/call (pickle)。公网侧固定映射 60010，与服务端本机 PORT 无关。
QMT_SERVER = "http://203.0.113.10:60010"
# LingQMTBridge X-Token 认证密钥（qmt_server.py 顶部 TOKEN 常量，请求头 X-Token）。
API_KEY = "qmt_bridge_api_key_placeholder"
# QMT 资金账号（get_trade_detail_data / passorder / cancel 使用），
# 必须与 qmt_server.py 的 ACCOUNT_ID 一致，不能再用占位 "stock"。
QMT_ACCOUNT = "8800000001"

# QMT 价格类型（与 QMT EPriceType / passorder prType 一致）
#   5  = 最新价
#   11 = 指定价/模型价（限价，只对单股有效）
# 透传协议下 5 理论可用，但客户端仍默认盘口转限价（price<=0 时），避免市价语义在柜台被拒。
PRICE_TYPE_MARKET = 5
PRICE_TYPE_LIMIT = 11
# passorder opType / orderType
PASSORDER_BUY = 23
PASSORDER_SELL = 24
PASSORDER_ORDER_TYPE_LOT = 1101  # 单股、单账号、普通、股
# 交易泵默认等待 30s；客户端超时必须更长，否则会误判网络失败。
TRADE_PUMP_WAIT_S = 30

# 买入金额预检：留 0.5% 现金当手续费/价格波动 buffer
BUY_CASH_BUFFER = 0.005
# A股 1 手 = 100 股(主板/创业板/北交所通用,科创板 688xxx 是 200,后续可按 stock_code 前缀区分)
LOT_SIZE = 100

# 其他
# /api/call 超时：查询通常 <1s；交易目标走交易泵，默认最长 30s，
# 这里取 40s 留缓冲，避免泵内成交/拒单还没回来客户端就超时。
HTTP_TIMEOUT = 40
DEBUG = False  # 测试 QMT 请求,dry-run 模式仅打 [DEBUG] 日志不真下单


# ============================================================
# QMT API 调用器
# ============================================================

def _qmt_url(path):
    """构造 QMT Bridge 完整 URL；QMT_SERVER 自动补 http:// 前缀。"""
    base = QMT_SERVER
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    return f"{base}{path}"


def _qmt_headers():
    """按当前 API_KEY 动态构造请求头（便于测试改 token）。"""
    return {
        "Content-Type": "application/python-pickle",
        "X-Token": API_KEY,
    }


def _gen_request_id() -> str:
    """生成 8 字符 request_id(短 uuid 十六进制),用于串联同一调用的多条 log。

    单进程内多次调用各自独立;push_order 在一调 push 时生成 1 个 id 贯穿全链路。
    """
    return uuid.uuid4().hex[:8]


def _sanitize_kwargs(kwargs, max_val_len=50):
    """kwargs 摘要用于 log,过长 value 截断 + '...' 避免日志爆炸。"""
    if not kwargs:
        return "{}"
    parts = []
    for k, v in kwargs.items():
        v_str = str(v)
        if len(v_str) > max_val_len:
            v_str = v_str[:max_val_len] + "..."
        parts.append(f"{k}={v_str}")
    return "{" + ", ".join(parts) + "}"


# ============================================================
# pickle 兼容层（QMT 自定义对象在聚宽侧无法 import）
# ============================================================

class _QmtObj:
    """QMT 自定义对象的本地占位：保留 __dict__ 中的 m_* 字段。"""

    def __init__(self, *args, **kwargs):
        self._qmt_ctor_args = args
        self.__dict__.update(kwargs)

    def __setstate__(self, state):
        if isinstance(state, dict):
            self.__dict__.update(state)
        elif isinstance(state, (list, tuple)):
            # (dict, slots) 或纯 args 形态
            if len(state) == 2 and isinstance(state[0], dict):
                self.__dict__.update(state[0])
                if isinstance(state[1], dict):
                    self.__dict__.update(state[1])
            else:
                self._qmt_ctor_args = tuple(state)
        else:
            self._qmt_state = state

    def __repr__(self):
        keys = sorted(k for k in self.__dict__ if not k.startswith("_"))
        preview = {k: self.__dict__[k] for k in keys[:8]}
        return f"_QmtObj({preview})"


class _CompatUnpickler(pickle.Unpickler):
    """未知类退化为 _QmtObj 子类，避免 QMT 对象在聚宽侧反序列化失败。"""

    def find_class(self, module, name):
        try:
            return super().find_class(module, name)
        except Exception:
            type_name = f"Qmt_{module}_{name}".replace(".", "_").replace(" ", "_")
            return type(type_name, (_QmtObj,), {"__module__": module, "__qualname__": name})


def _pickle_loads(data):
    return _CompatUnpickler(io.BytesIO(data)).load()


def _attr(obj, *names, default=None):
    """从对象/dict 取第一个可用字段（兼容 _QmtObj 与原生 dict）。"""
    if obj is None:
        return default
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            try:
                return getattr(obj, name)
            except Exception:
                pass
    d = getattr(obj, "__dict__", None)
    if isinstance(d, dict):
        for name in names:
            if name in d:
                return d[name]
    return default


def _as_obj_list(raw):
    """把 get_trade_detail_data 返回值规范成 list。

    约定：合法结果是 list/tuple/None/单对象。若服务端把不可 pickle 的
    C*Detail 降级成 repr 字符串，视为协议失败，返回 None 由调用方报错。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        return None
    if isinstance(raw, (list, tuple)):
        return list(raw)
    return [raw]


def _qmt_to_code(security):
    """聚宽代码（XXX.XSHG/XSHE）→ QMT 代码（XXX.SH/SZ）"""
    if not isinstance(security, str) or "." not in security:
        return security
    code, exchange = security.split(".", 1)
    exchange_map = {"XSHG": "SH", "XSHE": "SZ"}
    return f"{code}.{exchange_map.get(exchange, exchange)}"


def _instrument_code(obj):
    """从 QMT 委托/成交/持仓对象拼出 600519.SH 形态代码。"""
    code = _attr(obj, "m_strInstrumentID", "stock_code", "StockCode", default="")
    exch = _attr(obj, "m_strExchangeID", default="")
    code = str(code or "")
    exch = str(exch or "")
    if not code:
        return ""
    if "." in code:
        return code.upper()
    if exch:
        return f"{code}.{exch}".upper()
    return code.upper()


# ContextInfo 占位：服务端 QMTCallDispatcher 会递归替换为当前策略上下文。
_CTX = {"__qmt_context__": True}

# QMT EEntrustStatus：50 已报 / 55 部成（剩余可撤）。int 枚举，不是字符串。
_CANCELABLE_ENTRUST_STATUS = {50, 55}


class _QmtBridgeError(Exception):
    """LingQMTBridge 传输/协议/服务端错误（非业务拒单本身）。"""

    def __init__(self, message, status_code=None, payload=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


def _parse_bridge_error(raw, target):
    """把错误响应体解析成 {type,message,target}。"""
    try:
        payload = _pickle_loads(raw)
        if isinstance(payload, dict):
            payload.setdefault("target", target)
            return payload
        return {"type": "Unknown", "message": str(payload), "target": target}
    except Exception:
        try:
            text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception:
            text = ""
        return {"type": "HTTPError", "message": text[:300] or "no body", "target": target}


def _resolve_market_price(qmt_code, action, *, request_id=None):
    """无价格下单时用 ContextInfo.get_full_tick 盘口生成限价。

    买入用卖一价(askPrice[0]),卖出用买一价(bidPrice[0]);
    盘口缺失时退 lastPrice。取不到行情返回 0(调用方按失败处理,不盲发)。
    """
    rid = request_id or '-'
    try:
        body = _qmt_call("ContextInfo.get_full_tick", [qmt_code], request_id=rid)
    except _QmtBridgeError as e:
        _jq.log.error(f"[QMT市价转换] request_id={rid} {qmt_code} full_tick 失败: {e}")
        return 0
    tick = body.get(qmt_code) if isinstance(body, dict) else None
    if not isinstance(tick, dict):
        _jq.log.error(f"[QMT市价转换] request_id={rid} {qmt_code} 行情不可用(full_tick 无数据)")
        return 0
    side = "askPrice" if action == "buy" else "bidPrice"
    levels = tick.get(side) or []
    price = levels[0] if isinstance(levels, (list, tuple)) and levels else tick.get("lastPrice")
    try:
        price = float(price or 0)
    except (TypeError, ValueError):
        price = 0
    if price <= 0:
        _jq.log.error(f"[QMT市价转换] request_id={rid} {qmt_code} 盘口/最新价无效: {tick.get(side)} last={tick.get('lastPrice')}")
        return 0
    _jq.log.info(f"[QMT市价转换] request_id={rid} {qmt_code} {action} 限价 {price} (来自 {side}[0])")
    return price


def _make_result(success, order_id, message):
    """构造 {success, order_id, message} 三字段结果。"""
    return {"success": success, "order_id": order_id, "message": message}


def _format_passorder_result(exc=None, *, request_id=None, order_id=None):
    """把 passorder 调用结果归一化成 {success, order_id, message}。

    新协议下 passorder 返回 None；HTTP 200 = 交易泵已接受并执行。
    真正是否报单成功需另查 get_trade_detail_data('order')。
    """
    rid = request_id or '-'
    if exc is not None:
        _jq.log.error(f"[QMT委托失败] request_id={rid} 原因:{exc}")
        return _make_result(False, order_id, str(exc) or "委托失败")
    _jq.log.info(f"[QMT委托成功] request_id={rid} order_id={order_id} msg=委托已提交(泵执行成功)")
    return _make_result(True, order_id, "委托已提交")


# ============================================================
# QMT 公开 API（模块级函数）
# ============================================================

def _qmt_call(target, *args, request_id=None, **kwargs):
    """调 LingQMTBridge POST /api/call（pickle protocol 4）。

    请求: pickle({target, args, kwargs})
    成功: HTTP 200 + pickle(QMT 原始返回值) —— 可能是 None/list/dict/bool
    失败: HTTP 400/500 + pickle({type,message,target,traceback}) 或网络异常

    Returns:
        unpickle 后的 QMT 返回值

    Raises:
        _QmtBridgeError: 传输失败 / 协议错误 / 服务端 4xx/5xx
    """
    rid = request_id or '-'
    url = _qmt_url("/api/call")
    payload = {"target": target, "args": list(args), "kwargs": dict(kwargs)}
    data = pickle.dumps(payload, protocol=4)
    req = urllib.request.Request(url, data=data, headers=_qmt_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        err = _parse_bridge_error(raw, target)
        msg = err.get("message") or f"HTTP {e.code}"
        _jq.log.error(
            f"[QMT] HTTP {e.code} target={target} request_id={rid} "
            f"type={err.get('type')} msg={msg}"
        )
        raise _QmtBridgeError(msg, status_code=e.code, payload=err)
    except Exception as e:
        _jq.log.error(f"[QMT] ✗ network fail target={target} request_id={rid} err={e}")
        raise _QmtBridgeError(f"网络异常: {e}", payload={"type": type(e).__name__, "message": str(e)})
    try:
        return _pickle_loads(raw)
    except Exception as e:
        _jq.log.error(f"[QMT] ✗ unpickle fail target={target} request_id={rid} err={e}")
        raise _QmtBridgeError(f"响应反序列化失败: {e}")


def _passorder(op_type, qmt_code, price, volume, *, request_id=None):
    """统一下单入口，对齐 miniqmt 的 market/limit 分支。

    price>0 → prType=11 指定价；
    price<=0 → prType=5 最新价（由 QMT 取盘口，客户端不查行情）。
    quickTrade=1：最后一根 bar 上立即触发。
    返回 {success, order_id, message}；passorder 无返回单号时 order_id=None。
    """
    rid = request_id or '-'
    try:
        price = float(price or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price > 0:
        pr_type = PRICE_TYPE_LIMIT
        modelprice = price
    else:
        pr_type = PRICE_TYPE_MARKET
        modelprice = 0
    try:
        _qmt_call(
            "passorder",
            op_type,
            PASSORDER_ORDER_TYPE_LOT,
            QMT_ACCOUNT,
            qmt_code,
            pr_type,
            modelprice,
            int(volume),
            "",
            1,
            _CTX,
            request_id=rid,
        )
    except _QmtBridgeError as e:
        return _format_passorder_result(e, request_id=rid)
    return _format_passorder_result(None, request_id=rid)


def qmt_buy(security, amount, price, *, request_id=None):
    """买入（passorder opType=23）。

    price>0 限价；price<=0 最新价（prType=5），与 miniqmt 的 market 单语义一致。
    """
    rid = request_id or '-'
    _jq.log.debug(
        f"[QMT] qmt_buy request_id={rid} "
        f"security={security} amount={int(amount)} price={price}"
    )
    return _passorder(PASSORDER_BUY, _qmt_to_code(security), price, abs(int(amount)), request_id=rid)


def qmt_sell(security, amount, price, *, request_id=None):
    """卖出（passorder opType=24）。amount 正负都按卖出，volume 取绝对值。"""
    rid = request_id or '-'
    _jq.log.debug(
        f"[QMT] qmt_sell request_id={rid} "
        f"security={security} amount={int(amount)} price={price}"
    )
    return _passorder(PASSORDER_SELL, _qmt_to_code(security), price, abs(int(amount)), request_id=rid)


def _extract_cancel_order(order_arg):
    """从 cancel_order 入参提取 (security, order_id)。

    聚宽 cancel_order(order, market=True) 的 order 入参:
    - Order 对象（策略从 get_orders() 取）→ 取 .security + .order_id
    - 其他（None / 缺任一字段）→ 返回 None 跳过转发(不猜测撤单)
    """
    if order_arg is None:
        return None
    if hasattr(order_arg, "order_id") and hasattr(order_arg, "security"):
        return order_arg.security, order_arg.order_id
    return None


def qmt_cancel_order(order, *, request_id=None):
    """撤单:匹配 QMT 当日委托 → cancel(order_sys_id)。

    聚宽 Order.order_id ≠ QMT 委托系统号,不能直接撤,流程:
      1. get_trade_detail_data(acc, 'stock', 'order') 拉当日委托
      2. 候选匹配: m_strInstrumentID.m_strExchangeID == QMT 代码
         且 m_nOrderStatus ∈ {50 已报, 55 部成}
      3. cancel(m_strOrderSysID, account, 'stock', CTX)
    匹配不到/查单失败 → 返回失败(不猜测撤单,避免误撤)。

    Args:
        order: 聚宽 Order 对象(或兼容 .security/.order_id 的对象)
    """
    rid = request_id or '-'
    pair = _extract_cancel_order(order)
    if pair is None:
        _jq.log.debug(f"[QMT] qmt_cancel_order request_id={rid} 缺少 security/order_id,跳过")
        return _make_result(False, None, "撤单参数缺失(需 Order 对象)")
    security, order_id = pair
    qmt_code = _qmt_to_code(security)
    _jq.log.debug(
        f"[QMT] qmt_cancel_order request_id={rid} "
        f"security={security} order_id={order_id}"
    )

    try:
        raw_orders = _qmt_call(
            "get_trade_detail_data", QMT_ACCOUNT, "stock", "order", request_id=rid
        )
    except _QmtBridgeError as e:
        reason = f"查单失败: {e}"
        _jq.log.error(f"[QMT撤单失败] request_id={rid} {reason}")
        return _make_result(False, None, reason)

    if isinstance(raw_orders, str):
        reason = "查单响应异常(服务端返回 repr 字符串，COrderDetail 未结构化)"
        _jq.log.error(f"[QMT撤单失败] request_id={rid} {reason} raw={raw_orders[:120]}")
        return _make_result(False, None, reason)

    orders = _as_obj_list(raw_orders)
    if orders is None or raw_orders is None:
        reason = "查单失败(无当日委托响应)"
        _jq.log.error(f"[QMT撤单失败] request_id={rid} {reason}")
        return _make_result(False, None, reason)

    for o in orders:
        candidate = _instrument_code(o)
        if candidate.upper() != qmt_code.upper():
            continue
        try:
            status = int(_attr(o, "m_nOrderStatus", default=-1))
        except (TypeError, ValueError):
            continue
        if status not in _CANCELABLE_ENTRUST_STATUS:
            continue
        sys_id = str(
            _attr(o, "m_strOrderSysID", "m_strOrderRef", "m_nOrderId", default="") or ""
        )
        if not sys_id:
            continue
        _jq.log.info(f"[QMT撤单] request_id={rid} 匹配委托 sys_id={sys_id} stock={candidate}")
        try:
            cancel_ret = _qmt_call(
                "cancel", sys_id, QMT_ACCOUNT, "stock", _CTX, request_id=rid
            )
        except _QmtBridgeError as e:
            return _make_result(False, sys_id, str(e) or "撤单失败")
        if cancel_ret:
            _jq.log.info(f"[QMT撤单成功] request_id={rid} order_id={sys_id}")
            return _make_result(True, sys_id, "撤单成功")
        _jq.log.error(f"[QMT撤单失败] request_id={rid} cancel 返回 False order_id={sys_id}")
        return _make_result(False, sys_id, "撤单被服务端拒绝")

    _jq.log.error(
        f"[QMT撤单失败] request_id={rid} 未找到可撤委托 "
        f"(qmt_code={qmt_code}, order_id={order_id})"
    )
    return _make_result(False, None, "未找到可撤委托(可能已成交/已撤/代码不匹配)")


def qmt_get_trade_config():
    """查询交易开关(本地状态,不发 HTTP)。

    大 QMT / LingQMTBridge 无服务端交易开关;本函数保留兼容策略调用,
    返回 True=live(允许交易),False=off/test(不转发)。
    """
    return _jq._default_ctx.trade_mode == "live"


def qmt_set_trade_config(enabled):
    """设置交易开关(本地 no-op,保留函数名防策略调用崩)。

    大 QMT / LingQMTBridge 无服务端交易开关,旧协议的 set 语义已删除。
    参数被忽略,返回 True(不抛异常,不改变任何状态)。
    """
    _jq.log.debug(f"[QMT] qmt_set_trade_config({enabled!r}) 已忽略(LingQMTBridge 无服务端交易开关)")
    return True


def qmt_query_asset():
    """查询账户资金(get_trade_detail_data → ACCOUNT)。

    归一化为 {cash, available_money, m_dAvailable, m_dBalance}——
    _adjust_buy_to_cash 只读 cash。
    """
    try:
        raw = _qmt_call("get_trade_detail_data", QMT_ACCOUNT, "stock", "account")
    except _QmtBridgeError as e:
        _jq.log.error(f"[QMT] qmt_query_asset 失败: {e}")
        return None
    accounts = _as_obj_list(raw)
    if not accounts:
        return None
    a = accounts[0]
    try:
        cash = float(_attr(a, "m_dAvailable", default=0) or 0)
    except (TypeError, ValueError):
        cash = 0.0
    try:
        balance = float(_attr(a, "m_dBalance", default=0) or 0)
    except (TypeError, ValueError):
        balance = 0.0
    return {
        "cash": cash,
        "available_money": cash,
        "m_dAvailable": cash,
        "m_dBalance": balance,
    }


def _adjust_buy_to_cash(security: str, amount: int, actual_price: float) -> tuple:
    """buy 时按 QMT cash 调股数,避免 broker 因资金不足拒单。

    逻辑:
      - amount<=0 或 actual_price<=0 → 不调 QMT,直接返回 (amount, False)
      - qmt_query_asset 失败/无 cash 字段/cash<=0 → 不动 (amount, False),让 broker 拒单
      - 否则算 affordable = int(cash × (1-BUY_CASH_BUFFER) / price)
      - 整手化 (LOT_SIZE 整倍数,向下取整)
      - amount > affordable_lot → 返回 (affordable_lot, True)
      - amount <= affordable_lot → 返回 (amount, False)

    A 股 1 手 = 100 股, 整手化确保调整后仍是合法委托。
    push_order 装饰器只在 action=='buy' + trade_mode == 'live' 时调用本函数
    (test 模式不调 QMT,不触发现金预检)。
    """
    if amount <= 0 or actual_price <= 0:
        return amount, False

    asset = qmt_query_asset()
    if not asset or not isinstance(asset, dict):
        return amount, False
    cash = asset.get("cash", 0)
    if not isinstance(cash, (int, float)) or cash <= 0:
        return amount, False

    # 留 buffer 给手续费/价格波动
    affordable_raw = int(cash * (1 - BUY_CASH_BUFFER) / actual_price)
    # 整手化(A股 1 手 = 100 股)
    affordable_lot = (affordable_raw // LOT_SIZE) * LOT_SIZE

    if amount > affordable_lot:
        return affordable_lot, True
    return amount, False


def _normalize_position_obj(p):
    """QMT position 对象 → {stock_code, volume, can_use_volume, m_*...}"""
    item = {
        "stock_code": _instrument_code(p),
        "volume": int(_attr(p, "m_nVolume", "volume", "Volume", default=0) or 0),
        "can_use_volume": int(_attr(p, "m_nCanUseVolume", default=0) or 0),
    }
    d = getattr(p, "__dict__", None)
    if isinstance(d, dict):
        for k, v in d.items():
            if k.startswith("m_") and k not in item:
                item[k] = v
    elif isinstance(p, dict):
        for k, v in p.items():
            if k.startswith("m_") and k not in item:
                item[k] = v
    return item


def qmt_query_positions():
    """查询全部持仓(get_trade_detail_data → POSITION)。

    归一化为 list[dict]:{stock_code, volume, can_use_volume, ...}——
    check_qmt_jq_sync 的 _normalize_qmt_positions 与 qmt_query_position 依赖该形态。
    """
    try:
        raw = _qmt_call("get_trade_detail_data", QMT_ACCOUNT, "stock", "position")
    except _QmtBridgeError as e:
        _jq.log.error(f"[QMT] qmt_query_positions 失败: {e}")
        return None
    if isinstance(raw, str):
        _jq.log.error(f"[QMT] qmt_query_positions 响应异常(未结构化): {raw[:120]}")
        return None
    items = _as_obj_list(raw)
    if items is None:
        return None
    return [_normalize_position_obj(p) for p in items]


def qmt_query_position(security):
    """查询单只股票持仓（全量拉取后按 QMT 代码过滤）。"""
    qmt_code = _qmt_to_code(security).upper()
    positions = qmt_query_positions()
    if positions is None:
        return None
    for p in positions:
        if str(p.get("stock_code") or "").upper() == qmt_code:
            return p
    return None


def _normalize_trade_obj(o, *, kind):
    """order/deal 对象 → dict，补齐 stock_code，保留 m_*。"""
    item = {
        "stock_code": _instrument_code(o),
        "order_sys_id": _attr(o, "m_strOrderSysID", "order_sys_id", default=""),
        "order_id": _attr(o, "m_strOrderRef", "m_nOrderId", "order_id", default=""),
        "status": _attr(o, "m_nOrderStatus", "status", default=None),
        "price": _attr(o, "m_dLimitPrice", "m_dPrice", "price", default=None),
        "volume": _attr(
            o, "m_nVolumeTotalOriginal", "m_nVolume", "volume", default=None
        ),
        "traded_volume": _attr(o, "m_nVolumeTraded", "traded_volume", default=None),
    }
    if kind == "deal":
        item["trade_id"] = _attr(o, "m_strTradeID", "trade_id", default="")
        item["price"] = _attr(o, "m_dPrice", "price", default=None)
        item["volume"] = _attr(o, "m_nVolume", "volume", default=None)
    d = getattr(o, "__dict__", None)
    if isinstance(d, dict):
        for k, v in d.items():
            if k.startswith("m_") and k not in item:
                item[k] = v
    elif isinstance(o, dict):
        for k, v in o.items():
            if k not in item:
                item[k] = v
    return item


def qmt_query_orders():
    """查询当日订单(get_trade_detail_data → ORDER)，返回 list[dict]。"""
    try:
        raw = _qmt_call("get_trade_detail_data", QMT_ACCOUNT, "stock", "order")
    except _QmtBridgeError as e:
        _jq.log.error(f"[QMT] qmt_query_orders 失败: {e}")
        return None
    if isinstance(raw, str):
        _jq.log.error(f"[QMT] qmt_query_orders 响应异常(COrderDetail 未结构化): {raw[:120]}")
        return None
    items = _as_obj_list(raw)
    if items is None:
        return None
    return [_normalize_trade_obj(o, kind="order") for o in items]


def qmt_query_trades():
    """查询当日成交(get_trade_detail_data → DEAL)，返回 list[dict]。"""
    try:
        raw = _qmt_call("get_trade_detail_data", QMT_ACCOUNT, "stock", "deal")
    except _QmtBridgeError as e:
        _jq.log.error(f"[QMT] qmt_query_trades 失败: {e}")
        return None
    if isinstance(raw, str):
        _jq.log.error(f"[QMT] qmt_query_trades 响应异常(未结构化): {raw[:120]}")
        return None
    items = _as_obj_list(raw)
    if items is None:
        return None
    return [_normalize_trade_obj(o, kind="deal") for o in items]


def _strip_injected_price(args):
    """检测并剥离 ensure_price 追加到末尾的 price 参数"""
    if len(args) >= 3 and isinstance(args[-1], (int, float)):
        price = float(args[-1])
        return args[:-1], price
    return args, 0


def _extract_pindex(kwargs):
    """从 kwargs 中提取 pindex。

    优先 kwargs['pindex']；未传时走 _default_ctx.context 缓存（_resolve_runtime_context 兜底扫栈），
    与 is_sim_trade / check_qmt_jq_sync 走同一 ctx 入口。
    """
    pindex = kwargs.get("pindex", -1)
    if pindex != -1:
        return pindex
    try:
        ctx = _jq._resolve_runtime_context()
        if ctx and hasattr(ctx, 'run_params'):
            return getattr(ctx.run_params, 'pindex', -1)
    except Exception:
        pass
    return -1


def _resolve_actual_price(args, kwargs, security):
    """从 order 函数的 args/kwargs 中解析价格。

    返回 0 表示"不限价",qmt_buy/qmt_sell 会走 PRTP_LATEST(5) 让 QMT 拿最新价。
    jqtrade_qmt 不查行情:order_value 不传价时 amount=0 跳过 dispatch,见 push_order。
    优先级:style.limit_price > injected_price(从位置参数拆出)。
    """
    real_args, injected_price = _strip_injected_price(args)
    style = kwargs.get('style')
    if not style and len(real_args) >= 3 and hasattr(real_args[2], 'limit_price'):
        style = real_args[2]
    if style is not None and hasattr(style, 'limit_price') and style.limit_price > 0:
        return style.limit_price
    return injected_price if injected_price > 0 else 0


def _dispatch_to_qmt(security, action, amount, actual_price, *, request_id=None):
    """根据 DEBUG 标志决定是否实际下单 + 写日志,返回 qmt_buy/qmt_sell 结构化结果。

    决策树:
    - DEBUG=True:永远只写一行 DEBUG 日志,不真下单,返回 None
    - 其他:调 qmt_buy/qmt_sell + 写"已推送"日志 + 返回 {success, order_id, message}

    request_id: 调用链串联 id(由 push_order 传入),透传到 qmt_buy/qmt_sell。

    Returns:
        dict | None: qmt_buy/qmt_sell 返回的 {success, order_id, message}；
                     DEBUG 模式返回 None
    """
    if DEBUG:
        _jq.log.debug(f"[DEBUG] request_id={request_id or '-'} {security} {action} {amount}股 @{actual_price} (跳过)")
        return None
    if action == "buy":
        result = qmt_buy(security, abs(int(amount)), actual_price, request_id=request_id)
    else:
        result = qmt_sell(security, abs(int(amount)), actual_price, request_id=request_id)
    _jq.log.debug(f"[已推送] request_id={request_id or '-'} {security} {action} {amount}股 @{actual_price}")
    return result


def _categorize_failure_reason(reason):
    """把 HTTP 失败原因归类为短字符串,用于去重 key。

    分类:
    - network ——网络异常(URLError / ConnectionError / TimeoutError / Remote end closed)
    - http_4xx ——HTTP 4xx 客户端错误
    - http_5xx ——HTTP 5xx 服务端错误
    - server_refused ——服务端响应但业务 code != 0
    - protocol ——协议违反(字段缺失 / 解析失败)
    - other ——其他
    """
    if not reason:
        return "other"
    r = reason.lower()
    if any(k in r for k in ("urlerror", "connection", "timeout", "remote end closed", "network")):
        return "network"
    if any(k in r for k in ("status 4", "code 4", "400", "401", "403", "404")):
        return "http_4xx"
    if any(k in r for k in ("status 5", "code 5", "500", "502", "503", "504")):
        return "http_5xx"
    if any(k in r for k in ("code !=", "业务拒绝", "code 1", "code 2", "code 3")):
        return "server_refused"
    if any(k in r for k in ("协议违反", "无响应", "解析失败", "format_order")):
        return "protocol"
    return "other"


_FAILURE_ALERT_TTL = 300  # 5 分钟
_failure_alert_cache = {}  # key -> last_sent_ts


def _notify_qmt_request_failure(func_name, kwargs, reason, *, request_id=None):
    """QMTBridge HTTP 请求失败统一告警(去重 + send_feishu 直发)。

    去重 key = (func_name, kwargs_hash, reason_category),5 分钟内同一 key 不重发。
    走 send_feishu 而非 send_message:HTTP 失败是基础设施问题,直接发飞书,
    不需要走聚宽 send_message 通道(可能因 send_message 自身失败而漏告)。

    Args:
        func_name: 失败的 QMTBridge 接口名,如 qmt_buy / qmt_query_positions
        kwargs: 请求参数 dict(用于去重 + 消息内容)
        reason: 失败原因字符串
        request_id: 调用链串联 id(透传到 push_order 等场景)
    """
    import hashlib
    try:
        kwargs_str = json.dumps(kwargs or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        kwargs_str = str(kwargs)
    kwargs_hash = hashlib.md5(kwargs_str.encode("utf-8")).hexdigest()[:8]
    category = _categorize_failure_reason(reason)
    key = (func_name, kwargs_hash, category)

    now = time.time()
    last_ts = _failure_alert_cache.get(key, 0)
    if now - last_ts < _FAILURE_ALERT_TTL:
        _jq.log.debug(f"[QMT告警去重] key={key} ttl剩余={int(_FAILURE_ALERT_TTL - (now - last_ts))}s,跳过")
        return

    _failure_alert_cache[key] = now

    # 限制 kwargs 序列化长度,避免消息超 200 字符
    kwargs_display = kwargs_str
    if len(kwargs_display) > 100:
        kwargs_display = kwargs_display[:97] + "..."

    msg_lines = [
        f"[QMT请求失败] {func_name}({kwargs_display})",
        f"原因: {reason}",
    ]
    if request_id:
        msg_lines.append(f"request_id: {request_id}")

    _jq.log.error(f"[QMT请求失败] func={func_name} kwargs={kwargs} reason={reason} request_id={request_id or '-'}")
    _jq.send_feishu("\n".join(msg_lines))


def _format_qmt_failure_message(security, action, display, actual_price, reason, max_len=180):
    """构造 QMT 委托失败消息,聚宽 send_message 200 字符硬上限,留 20 字符缓冲。

    reason 超长时按可用空间截断尾部并加 '...' 标识。
    """
    prefix = f"QMT委托失败: {security} {action} {display} @{actual_price}\n原因: "
    available = max_len - len(prefix) - 3
    if available > 0 and len(reason) > available:
        return prefix + reason[:available] + "..."
    return prefix + reason


def _format_qmt_success_message(security, action, display, actual_price, order_id, max_len=180):
    """构造 QMT 委托成功消息,聚宽 send_message 200 字符硬上限,留 20 字符缓冲。

    order_id 为 9999 表示 test 模式模拟成功(服务端 fake 响应,无真实订单号)。
    """
    msg = f"QMT委托成功: {security} {action} {display} @{actual_price}\n订单号: {order_id}"
    if len(msg) > max_len:
        return msg[:max_len - 3] + "..."
    return msg


def _notify_qmt_order_failure(security, action, display, actual_price, reason, *, request_id=None):
    """QMT 委托失败:log.error + send_feishu 通知(统一风格,不走 send_message)。

    直接发飞书不走聚宽 send_message 通道:HTTP 失败/下单失败是基础设施问题,
    走 send_message 可能因 send_message 自身失败漏告(基础设施问题更应直接发飞书)。
    与 _notify_qmt_request_failure 风格统一。

    request_id: 调用链串联 id,由 push_order 传入,用于 log 串联。
    """
    _jq.log.error(f"[QMT委托失败] request_id={request_id or '-'} {security} {action} {display} @{actual_price} 原因: {reason}")

    msg = _format_qmt_failure_message(security, action, display, actual_price, reason)
    _jq.send_feishu(msg)


def _notify_qmt_order_success(security, action, display, actual_price, order_id, *, request_id=None):
    """QMT 委托成功:log.info + send_feishu 通知(统一风格,不走 send_message)。

    直接发飞书不走聚宽 send_message 通道:与 _notify_qmt_order_failure 风格统一。

    order_id > 0 表示真实订单,order_id == 9999 表示 test 模式模拟成功(服务端 fake 响应)。

    request_id: 调用链串联 id,由 push_order 传入,用于 log 串联。
    """
    _jq.log.info(f"[QMT委托成功] request_id={request_id or '-'} {security} {action} {display} @{actual_price} 订单号={order_id}")

    msg = _format_qmt_success_message(security, action, display, actual_price, order_id)
    _jq.send_feishu(msg)


_TEST_DISABLED_MSG = "此功能已停用，请尽快停止使用"


def _notify_test_disabled(action, args, *, request_id=None):
    """test 模式停用提示:order_* 原版已执行(等同 off),仅提示不改变结果。

    test 模式不产生任何 QMT 请求、不模拟成功;日志按 error 记录(策略作者/
    运维可见),飞书走 send_feishu 去重限速(60s 同内容去重 + 60/min 限速)。
    """
    security = args[0] if args else ""
    rid = request_id or '-'
    _jq.log.error(
        f"[QMT停用] request_id={rid} test 模式已停用: {action} {security} "
        f"{_TEST_DISABLED_MSG}(策略执行效果等同 off,已按聚宽原版执行)"
    )
    _jq.send_feishu(f"[QMT停用] {action} {security}: {_TEST_DISABLED_MSG}")


def push_order(func):
    """包装下单函数：先调用聚宽原版，再按函数名分支追加 QMT 转发。

    覆盖 6 种 order_* 函数签名（按 func.__name__ 分支）:
    - 'order_value':           args[1] 是元,换算 amount = int(abs(value)/actual_price)
    - 'order_target':          args[1] 是目标股数,按当前持仓差额计算实际买卖量
    - 'order_target_value':    同 order_target
    - 'cancel_order':          args[0] 是 Order 对象,提取 security+order_id 匹配撤单
    - 其他 (order/order_shares): args[1] 是正负股数,正数买/负数卖

    仅 enable_trade_mode("test") 或 live+sim_trade 会安装本装饰器；
    live 装上后 wrapper 内无条件走转发；test 模式装上但转发层直接提示
    「此功能已停用」并返回原版结果(执行效果等同 off,不产生 QMT 请求)。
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
            # 撤单独立路径:test 模式停用提示;live 调 qmt_cancel_order(Order 对象)
            try:
                request_id = _gen_request_id()
                order_arg = args[0] if args else None
                if _extract_cancel_order(order_arg) is None:
                    arg_type = type(order_arg).__name__ if order_arg is not None else "None"
                    _jq.log.debug(f"[QMT撤单跳过] request_id={request_id} 无法提取 security/order_id from {arg_type}")
                    return result

                if _jq._default_ctx.trade_mode == "test":
                    # test 模式:原版已执行(等同 off),仅提示停用,不产生 QMT 请求
                    _notify_test_disabled("cancel_order", args, request_id=request_id)
                    return result

                order_id = getattr(order_arg, "order_id", None)
                _jq.log.debug(f"[QMT撤单信号] request_id={request_id} order_id={order_id}")

                qmt_cancel = qmt_cancel_order(order_arg, request_id=request_id)
                if qmt_cancel is not None and not qmt_cancel.get('success', False):
                    _notify_qmt_order_failure(
                        security="cancel", action="cancel",
                        display=f"order_id={order_id}", actual_price=0,
                        reason=qmt_cancel.get('message', '撤单失败'),
                        request_id=request_id,
                    )
                elif qmt_cancel is not None and qmt_cancel.get('success', False):
                    _notify_qmt_order_success(
                        security="cancel", action="cancel",
                        display=f"order_id={order_id}", actual_price=0,
                        order_id=qmt_cancel.get('order_id'),
                        request_id=request_id,
                    )
            except ValueError as e:
                _jq.log.debug(f"[QMT撤单参数异常] request_id={request_id} {type(e).__name__}: {e}")
            except Exception as e:
                _jq.log.debug(f"[QMT撤单派发异常] request_id={request_id} {type(e).__name__}: {e}")

            return result

        try:
            # request_id 第一个生成,保证下面所有 log(含 except handler)都能带上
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
                ctx = _find_context_from_stack()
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

            if _jq._default_ctx.trade_mode == "test":
                # test 模式已停用:原版已执行(等同 off),仅提示停用,不产生 QMT 请求
                _notify_test_disabled(action, args, request_id=request_id)
                return result

            # buy 路径按 QMT cash 调股数(A股 1 手 = 100 股,整手化)
            # - 仅 live 模式调用(test 模式已在上面 return,不触发现金预检)
            # - sell 路径不调:卖单无 cash 约束
            # - amount 调到 0 时跳过 dispatch(避免浪费 QMT 调用 + 飞书噪音)
            if action == "buy":
                adjusted_amount, was_adjusted = _adjust_buy_to_cash(
                    security, amount, actual_price
                )
                if adjusted_amount == 0 and amount > 0:
                    _jq.log.warning(
                        f"[QMT金额预检] request_id={request_id} {security} cash<1手价格({actual_price}),"
                        f"跳过本次 buy({amount}股)"
                    )
                    return result
                if was_adjusted:
                    _jq.log.info(
                        f"[QMT金额预检] request_id={request_id} {security} {action} {amount}股 → "
                        f"调整为 {adjusted_amount}股 (cash不足,整手化)"
                    )
                amount = adjusted_amount

            _jq.log.debug(
                f"[QMT最终下单] request_id={request_id} {security} {action} "
                f"{amount}股 @{actual_price}"
            )

            # 派发阶段:网络/其他异常 + QMT 返回失败都触发 send_message 通知
            try:
                qmt_result = _dispatch_to_qmt(security, action, amount, actual_price, request_id=request_id)
            except (URLError, TimeoutError, ConnectionError) as e:
                _jq.log.debug(f"[QMT网络异常] request_id={request_id} {type(e).__name__}: {e}")
                _notify_qmt_order_failure(security, action, display, actual_price,
                                          f"网络异常: {type(e).__name__}: {e}",
                                          request_id=request_id)
                return result
            except Exception as e:
                _jq.log.debug(f"[QMT派发异常] request_id={request_id} {type(e).__name__}: {e}")
                _notify_qmt_order_failure(security, action, display, actual_price,
                                          f"派发异常: {type(e).__name__}: {e}",
                                          request_id=request_id)
                return result

            if qmt_result is not None and not qmt_result.get('success', False):
                failure_msg = qmt_result.get('message', '未知失败')
                _notify_qmt_order_failure(security, action, display, actual_price, failure_msg,
                                          request_id=request_id)

            # 成功通知(DEBUG dry-run 模式 qmt_result is None 时不发)
            elif qmt_result is not None and qmt_result.get('success', False):
                _notify_qmt_order_success(security, action, display, actual_price,
                                          qmt_result.get('order_id'),
                                          request_id=request_id)

        except ValueError as e:
            # 参数解析错误(非 QMT 失败),只记日志不通知
            _jq.log.debug(f"[参数异常] request_id={request_id} {type(e).__name__}: {e}")
        except Exception as e:
            # 信号解析阶段异常(非 QMT 失败),只记日志不通知
            _jq.log.debug(f"[QMT信号解析异常] request_id={request_id} {type(e).__name__}: {e}")

        return result

    wrapper._push_order_wrapped = True
    return wrapper


def push_send_message(func):
    """包装聚宽 send_message，在原版基础上追加 send_feishu。

    调用顺序：原 send_message 先，飞书通道后；两路异常互不阻塞。
    本装饰器由运行期钩子在 is_sim_trade 或 trade_mode='test' 环境安装
    （test + 回测 = live + sim_trade 行为镜像），与 trade_mode 内部解耦。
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

def _setup_hint():
    """setup_quant 补的一句提示:信号目标地址(基础层自己打印 trade_mode)。"""
    return f"[jqtrade] 信号目标={QMT_SERVER}/api/call"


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
                    wrapped = push_order(original)
                    globals_dict[name] = wrapped
                    replaced_names.append(name)
            _jq.log.debug(f"[jqtrade] order_* 已包装(trade_mode={_jq._default_ctx.trade_mode}),模块={module_name},替换: {replaced_names}")
            break
    else:
        _jq.log.debug("[jqtrade] 未找到策略模块的 order 函数")


def get_asset():
    """查询 QMT 账户资金"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[QMT错误] get_asset 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[QMT错误] get_asset 在 trade_mode=off 下不可用")
        return None
    return qmt_query_asset()


def get_positions(security=None):
    """查询 QMT 持仓；security 为聚宽代码，不传返回全部"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[QMT错误] get_positions 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[QMT错误] get_positions 在 trade_mode=off 下不可用")
        return None
    if security:
        return qmt_query_position(security)
    return qmt_query_positions()


def get_orders():
    """查询 QMT 当日订单"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[QMT错误] get_orders 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[QMT错误] get_orders 在 trade_mode=off 下不可用")
        return None
    return qmt_query_orders()


def get_trades():
    """查询 QMT 当日成交"""
    if not _jq._default_ctx.initialized:
        _jq.log.debug("[QMT错误] get_trades 调用前未执行 setup_quant（auto-setup 未触发？）")
        return None
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug("[QMT错误] get_trades 在 trade_mode=off 下不可用")
        return None
    return qmt_query_trades()


# ============================================================
# 持仓对账通知（check_qmt_jq_sync）
# ============================================================

# send_message 由调用方策略（`from jqdata import *` 后）通过 _find_from_stack
# 注入；本模块不主动 import jqdata，避免触发其内嵌的 Redis 连接逻辑。

# 单条消息硬上限（聚宽约束）
_MSG_MAX_LEN = 200
# 单 section 行（"QMT持仓：..." / "JQ持仓：..."）最大长度；超过则退化为 `...等N只` 摘要
_SECTION_MAX_LEN = 150


def _normalize_qmt_positions(raw):
    """QMT [{stock_code, volume}, ...] → {jq_code: volume}；跳过 .BJ 北交所。

    字段名 `stock_code` 由 jqtrade_qmt 的 qmt_query_positions 归一化自造
    (QMT position 的 m_strInstrumentID + m_strExchangeID)。
    """
    out = {}
    for p in raw or []:
        if not isinstance(p, dict):
            continue
        qmt_code = p.get('stock_code', '')
        if not qmt_code:
            continue
        if '.BJ' in qmt_code.upper():
            continue
        code, _, exch = qmt_code.partition('.')
        exch_map = {'SH': 'XSHG', 'SZ': 'XSHE'}
        jq_code = f"{code}.{exch_map.get(exch.upper(), exch)}"
        out[jq_code] = int(p.get('volume', 0) or 0)
    return out


def _build_diff_message(diffs):
    """diff 列表拼成多行分组通知；单 section 超 150 字符退化为 `...等N只` 摘要。

    格式（仅在有差异时输出）：
        警告：QMT持仓与JQ不一致
        QMT持仓：600519.XSHG、000001.XSHE（共2只）
        JQ持仓：301236.XSHE、000833.XSHE（共2只）

    单侧为空则跳过该行（仅 qmt_only 时不显示 JQ 持仓行，反之亦然）。
    """
    if not diffs:
        return ""

    qmt_only_codes = [d['code'] for d in diffs if d['side'] == 'qmt_only']
    jq_only_codes = [d['code'] for d in diffs if d['side'] == 'jq_only']
    title = '警告：QMT持仓与JQ不一致'

    def section(label, codes):
        if not codes:
            return None
        body = '、'.join(codes)
        full_section = f"{label}：{body}（共{len(codes)}只）"
        if len(full_section) <= _SECTION_MAX_LEN:
            return full_section
        return f"{label}：...等{len(codes)}只"

    sections = [s for s in (section('QMT持仓', qmt_only_codes), section('JQ持仓', jq_only_codes)) if s]
    return '\n'.join([title] + sections)


def check_qmt_jq_sync():
    """对比 JQ 与 QMT 持仓股票集合，集合不一致时通过 send_message + send_feishu 双通道通知。

    从 setup_quant 设置的 `_context` 全局取 context（与其他 jqtrade_qmt 函数一致），
    **不接 context 参数**。_context 为 None 时直接报错（setup_quant 未调用 / auto-setup 未触发）。

    只比对持仓股票代码（set 比对），不比对持仓数量 —— 数量差异属正常调仓副作用。
    **支持所有 run_params.type**（sim_trade / simple_backtest / full_backtest）——
    test 模式 + 回测场景下，JQ portfolio 是回测模拟持仓，QMT 接口返回真实账户持仓，
    两者天然不一致，调用方可借此核对回测期间 JQ 模拟交易 vs QMT 真实账户的偏差。
    单条 ≤ 200 字符（聚宽硬约束），超长截断为 `...共N只`。
    只检测 + 通知，**不做自动对冲**，由用户人工介入处理。
    节流由调用方控制：本方法每次调用最多发一条。

    Returns:
        SyncReport: dict
        {
            'diffs': list[{code, side}],  # side: 'jq_only' or 'qmt_only'
            'sent': bool,
            'errors': list[str],
        }
    """
    context = _jq._resolve_runtime_context()
    if context is None:
        _jq.log.debug("[对账] [err] context 未初始化,setup_quant 未调用或 auto-setup 未触发")
        return {'diffs': [], 'sent': False, 'errors': ['context 未初始化（setup_quant 未调用？）']}

    run_type = getattr(getattr(context, 'run_params', None), 'type', None)
    _jq.log.debug(f"[对账] [run] run_type={run_type}")

    report = {
        'diffs': [],
        'sent': False,
        'errors': [],
    }

    try:
        jq_positions = {
            code: int(getattr(pos, 'total_amount', 0) or 0)
            for code, pos in context.portfolio.positions.items()
        }
    except Exception as e:
        report['errors'].append(f"jq_positions 读取失败: {e}")
        _jq.log.debug(f"[对账] [err] jq_positions 读取失败:{e}")
        return report

    try:
        raw = qmt_query_positions()
    except Exception as e:
        report['errors'].append(f"query_positions 异常: {e}")
        _jq.log.debug(f"[对账] [err] qmt_query_positions 异常:{e}")
        return report

    if raw is None:
        report['errors'].append("query_positions 返回 None（QMT 服务不可达）")
        _jq.log.debug("[对账] [err] qmt_query_positions 返回 None,QMT 服务不可达")
        return report

    qmt_positions = _normalize_qmt_positions(raw)

    jq_keys = set(jq_positions.keys())
    qmt_keys = set(qmt_positions.keys())
    diffs = []
    for code in jq_keys - qmt_keys:
        diffs.append({'code': code, 'side': 'jq_only'})
    for code in qmt_keys - jq_keys:
        diffs.append({'code': code, 'side': 'qmt_only'})
    report['diffs'] = diffs

    if not diffs:
        _jq.log.debug(f"[对账] [ok] 持仓一致 run_type={run_type} jq={len(jq_keys)} qmt={len(qmt_keys)}")
        return report

    msg = _build_diff_message(diffs)

    # jqtrade_qmt 不 import jqdata；send_message 由策略 globals 注入，
    # 走模块级 send_message 入口转发（内部 _find_from_stack + 异常吞掉）。
    if not _jq.send_message(msg, channel='weixin'):
        report['errors'].append("send_message 不可用或发送失败")
        _jq.log.debug("[对账] [err] send_message 不可用或发送失败,未发出")
        return report

    report['sent'] = True
    _jq.log.debug(f"[对账] [ok] 通知已发 sent=True 差异={len(diffs)} msg_len={len(msg)} 注:双通道分成败由 push_send_message 吞掉,errors 不记录")
    return report
