"""聚宽策略交易桥 —— mini QMT(/api/trader/call)。

本模块不能单独运行:必须与同目录的 jqtool.py 一起上传,且聚宽侧改名为
jqtrade.py。jqtool 在 import 阶段 `import jqtrade`,成功后把本模块 __all__
里的公开名字注入自己,策略侧仍然只 `from jqtool import *`。

test 模式语义:装饰器照装,每个 order_xxx 在转发前调 _qmt_begin_test_mode()
临时关掉服务端交易开关,转发后 _qmt_end_test_mode() 恢复 —— 测试单不会真正
成交,但信号链路完整走一遍。开关状态读取失败则跳过临时禁用,只记 debug。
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
# QMT 配置
# ============================================================
QMT_SERVER = "http://203.0.113.10:60050"
API_KEY = "qmt_bridge_api_key_placeholder"

# QMT 常量
STOCK_BUY = 23
STOCK_SELL = 24
# xtquant / QMT EPriceType 取值(dict.thinktrader.net/innerApi/enum_constants.html)
#   5  = PRTP_LATEST (最新价单,price=0 让 miniQMT 拿最新价)
#   11 = PRTP_FIX    (限价单,price>0)
#   12 = PRTP_MARKET (市价_涨跌停价;国金 miniQMT 不支持,故不实现)
# 历史：旧版 PRICE_TYPE_MARKET/LIMIT 写 1/2(知乎臆造),miniQMT 报
# `invalid price type [1]`;又改 11/12,但 12 在国金 miniQMT 也 invalid。
# 实测 5 + 11 才是稳定组合。
PRICE_TYPE_MARKET = 5
PRICE_TYPE_LIMIT = 11

# 买入金额预检：留 0.5% 现金当手续费/价格波动 buffer
BUY_CASH_BUFFER = 0.005
# A股 1 手 = 100 股(主板/创业板/北交所通用,科创板 688xxx 是 200,后续可按 stock_code 前缀区分)
LOT_SIZE = 100

# 其他
# 客户端等待服务端响应的最大秒数。服务端 QMT_CALL_TIMEOUT 默认 90s，
# 这里取 30s 是为了给 broker 协商留缓冲但不让策略等太久卡住。
# 如果你跑 download_history_data 这种重操作，应单独走更长超时。
HTTP_TIMEOUT = 30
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


_QMT_HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY,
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


def _qmt_call(method, module="xttrader", kwargs=None, *, request_id=None):
    """通用 QMT API 调用。

    服务端 envelope 统一由 _extract_qmt_data 剥到业务数据(见该函数 docstring)。

    透传 is_real_trade: 服务端 ApiResponse 顶层字段(2026-07-13 协议变更),
    服务端仅对 xttrader 写操作(order_stock / cancel_order_stock / fund_transfer /
    sync_transaction_from_external 等)出现。客户端约定把 is_real_trade
    以约定键 _is_real_trade 注入到返回 dict(仅 dict 类型,非 dict 不注入),
    下游 _qmt_format_order_result 据此识别 fake/dry-run 路径。

    request_id: 调用链串联 id(由 push_order 传入,空则本函数生成)。
    入口/出口 log 都带这个 id,便于 grep 整条调用链。
    """
    if request_id is None:
        request_id = _gen_request_id()

    _jq.log.debug(
        f"[QMT调用] request_id={request_id} method={method} "
        f"module={module} kwargs={_sanitize_kwargs(kwargs)}"
    )

    payload = {
        "version": "1.0",
        "method": method,
        "module": module,
        "kwargs": kwargs or {},
    }

    url = _qmt_url("/api/trader/call")
    start_ms = time.time() * 1000
    success, body = _jq._http_post(
        url, payload=payload, headers=_QMT_HEADERS,
        method="POST", timeout=HTTP_TIMEOUT, success_code=200,
    )
    latency_ms = int(time.time() * 1000 - start_ms)

    if not success:
        _jq.log.debug(
            f"[QMT响应] request_id={request_id} method={method} "
            f"latency={latency_ms}ms http_failed=True body={body!r}"
        )
        # 失败告警:网络异常 (body=None) 或服务端业务拒绝 (body 有 code 但 != 200)
        if body is None:
            reason = f"网络异常(连接失败/超时),method={method}"
        elif isinstance(body, dict):
            reason = (
                f"服务端响应 code={body.get('code', '?')} "
                f"message={body.get('message', '?')},method={method}"
            )
        else:
            reason = f"未知失败,method={method} body={body!r}"
        _notify_qmt_request_failure(
            f"qmt.{method}", kwargs, reason, request_id=request_id,
        )
        return None
    is_real_trade = body.get("is_real_trade") if isinstance(body, dict) else None
    data = _extract_qmt_data(body)
    # 写操作返回约定:
    # - 旧协议: dict {order_id, status_msg, ...}
    # - 新协议(2026-07-20): 同步 order_stock / cancel_order_stock 直接返回 int(order_id)
    # 读操作(body 顶层无 is_real_trade)不影响。
    if isinstance(data, dict):
        if is_real_trade is not None:
            data["_is_real_trade"] = is_real_trade
    elif data is not None and is_real_trade is not None:
        # int 返回包装成 dict,让下游 _qmt_format_order_result 现有 dict 路径直接解析
        data = {"order_id": data, "_is_real_trade": is_real_trade}

    result_type = type(data).__name__
    _jq.log.debug(
        f"[QMT响应] request_id={request_id} method={method} "
        f"latency={latency_ms}ms is_real_trade={is_real_trade} "
        f"result_type={result_type}"
    )
    return data


def _extract_qmt_data(body):
    """从 QMT 服务端响应 body 提取业务数据（统一 envelope 解包入口）。

    QMT 服务端有三种 envelope 结构,本函数统一处理:

    A. /api/trader/call qmt_call 4 层路径(主调用):
       {"code": 200,
        "data": {"version": ..., "id": ..., "code": ..., "message": ...,
                 "data": {"type": "dict", "format": "json", "data": <payload>}}}
       → 返回最里层 <payload>

    B. /api/trader/call trade=False 拦截路径(ApiResponse.data 直接包 envelope):
       {"code": 200, "data": {"type": "dict", "data": <payload>}}
       → 返回 envelope.data(<payload>)

    C. /api/config/trade 等简单端点:
       {"code": 200, "data": <payload>}
       → 返回 data_field 本身,由 caller 自行取字段(如 qmt_get_trade_config 取 'trade')

    边界:
      - body 不是 dict(None / list / str 等) → 原样返回
      - body 无 'data' 字段 → None
      - data_field 不是 dict(list / None / str 等) → 原样返回

    返回值不一定是 dict,caller 取字段前需 isinstance 检查(qmt_get_trade_config 已做)。
    """
    if not isinstance(body, dict):
        return body
    data_field = body.get("data")
    if not isinstance(data_field, dict):
        return data_field
    # 情况 B：data_field 本身就是 envelope（trade=False 拦截路径），
    # 标志是有 "type" 但没 "version"（response_data 的必有字段）
    if "type" in data_field and "version" not in data_field:
        return data_field.get("data", data_field)
    # 情况 A：data_field 是 qmt_call 的 response_data，要剥两层
    inner = data_field.get("data")
    if isinstance(inner, dict) and "type" in inner:
        return inner.get("data")
    return inner if inner is not None else data_field


def _qmt_to_code(security):
    """聚宽代码（XXX.XSHG/XSHE）→ QMT 代码（XXX.SH/SZ）"""
    if not isinstance(security, str) or "." not in security:
        return security
    code, exchange = security.split(".", 1)
    exchange_map = {"XSHG": "SH", "XSHE": "SZ"}
    return f"{code}.{exchange_map.get(exchange, exchange)}"


def _make_result(success, order_id, message):
    """构造 _qmt_format_order_result 的输出 dict(消除重复)。"""
    return {"success": success, "order_id": order_id, "message": message}


def _qmt_format_order_result(result, *, request_id=None):
    """把 order_stock 服务端响应归一化成 {success, order_id, message} 三字段。

    服务端契约(2026-07-13 新协议,QMTBridge/docs/.../2026-07-13-qmt-test-mode-trade-response-design.md):
    - 写操作(TRADE_WRITE_METHODS)响应**必须**含 ApiResponse.is_real_trade 顶层字段
    - _qmt_call 已透传为约定键 _is_real_trade 注入到返回 dict(见 _qmt_call docstring)
    - 字段缺失 = 协议违反(写操作响应不该缺)

    三种 result 形态:
    1. None(HTTP/网络错误或服务端 503) → 失败
    2. _is_real_trade=False (fake 响应):
       - test 模式 → 模拟成功(push_order 内部 _qmt_begin_test_mode 临时禁用导致)
       - live/off 模式 → 失败(真问题,运维/平台禁用了交易)
    3. _is_real_trade=True (真路径):按 XtOrder 解析(order_id > 0 成功,否则失败)
    4. _is_real_trade=None 或其他(协议违反):
       - test 模式 → 校验失败:不是 fake 响应,按失败处理 + log.error,触发飞书通知
       - live/off 模式 → 不当错误处理,fallback 到原 XtOrder 解析(向后兼容旧协议)

    request_id: 调用链串联 id(由 push_order 透传),log 必带便于排查。
    """
    if not isinstance(result, dict):
        return _make_result(False, None, "无响应或服务端错误")

    # 优先取 _is_real_trade 标记(新协议),取完即弹出避免污染业务 dict
    is_real_trade = result.pop("_is_real_trade", None)

    if is_real_trade is False:
        # 服务端 fake 响应:TRADE_WRITE_METHODS 被 service.trade=False 拦截
        if _jq._default_ctx.trade_mode == "test":
            _jq.log.debug(f"[QMT] request_id={request_id or '-'} test 模式 fake 响应 → 模拟成功(未真下单)")
            return _make_result(True, 9999, "test 模式模拟成功(服务端 fake 响应)")
        # live/off 模式:fake 响应 = 异常场景(运维误关 / 服务端 bug / 版本回退)
        # 加 [QMT-LIVE-BLOCKED] marker 便于日志聚合告警(marker 仅 live 模式打,
        # off 模式不挂 panic 级别 marker)。message 带 trade_mode 上下文
        msg = (
            f"服务端交易开关已关闭(trade_mode={_jq._default_ctx.trade_mode} 异常,"
            f"应检查 service.trade 是否被误关或服务端版本回退)"
        )
        if _jq._default_ctx.trade_mode == "live":
            _jq.log.error(f"[QMT-LIVE-BLOCKED] request_id={request_id or '-'} {msg}")
        else:
            _jq.log.debug(f"[QMT] request_id={request_id or '-'} {msg}")
        result = _make_result(False, None, msg)
        # 标记 fake 响应,push_order 据此决定是否走自动恢复路径(仅 live 模式自动恢复)
        result["_was_fake_response"] = True
        return result

    if is_real_trade is True:
        # 服务端真下单:按 XtOrder 字段解析
        # test 模式:这一支意味着服务端真下单了(违反测试预期) → 校验失败
        if _jq._default_ctx.trade_mode == "test":
            _jq.log.error(
                f"[QMT委托失败] request_id={request_id or '-'} test 模式响应校验失败:服务端真下单 "
                f"(is_real_trade=True, order_id={result.get('order_id')!r})"
            )
            return _make_result(
                False, None,
                "test 模式响应校验失败:服务端真下单(违反测试预期,可能服务端 bug 或 disable 失败)"
            )
        order_id = result.get("order_id")
        if isinstance(order_id, int) and order_id > 0:
            _jq.log.info(
                f"[QMT委托成功] request_id={request_id or '-'} is_real_trade=True order_id={order_id} "
                f"msg={result.get('status_msg') or '委托已提交'}"
            )
            return _make_result(True, order_id, result.get("status_msg") or "委托已提交")
        msg = (
            result.get("status_msg")
            or (str(order_id) if order_id is not None else None)
            or "下单被服务端拒绝"
        )
        _jq.log.error(
            f"[QMT委托失败] request_id={request_id or '-'} is_real_trade=True order_id={order_id} 原因:{msg} "
            f"raw_result={dict(result)}"
        )
        return _make_result(False, order_id, msg)

    # is_real_trade is None 或其他类型:协议违反或字段缺失
    if _jq._default_ctx.trade_mode == "test":
        # test 模式期望 fake 响应,这一支意味着服务端没按协议返回 → 校验失败
        _jq.log.error(
            f"[QMT委托失败] request_id={request_id or '-'} test 模式响应校验失败:服务端未返回 fake "
            f"(is_real_trade={is_real_trade!r}, result_keys={list(result.keys())})"
        )
        return _make_result(
            False, None,
            f"test 模式响应校验失败:is_real_trade={is_real_trade!r} (服务端违反协议)"
        )

    # live/off 模式:fallback 到原 XtOrder 解析(向后兼容旧协议服务端)
    order_id = result.get("order_id")
    if isinstance(order_id, int) and order_id > 0:
        return _make_result(True, order_id, result.get("status_msg") or "委托已提交")
    msg = (
        result.get("status_msg")
        or (str(order_id) if order_id is not None else None)
        or "下单被服务端拒绝"
    )
    return _make_result(False, order_id, msg)


# ============================================================
# QMT 公开 API（模块级函数）
# ============================================================

def _trading_post(path, payload, *, request_id=None):
    """直接用 urllib.request 调 /api/trading/* 端点(不走 _http_post 的 ApiResponse 检查)

    trading 端点**直返业务 dict** (无 ApiResponse 包装):{success, order_id, volume, error_msg, ...}
    而 _http_post 用 `body.get("code") == 200` 判定成功,对 trading 端点永远不匹配。
    所以 trading 走专用 HTTP helper。

    Returns:
        dict (直通 trading 端点响应)
    """
    rid = request_id or '-'
    url = _qmt_url(path)
    final_headers = {"Content-Type": "application/json; charset=utf-8"}
    if _QMT_HEADERS:
        final_headers.update(_QMT_HEADERS)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=final_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 4xx/5xx 但服务端可能返 JSON body 含 detail
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            _jq.log.error(f"[QMT-trading] HTTP {e.code} {path} request_id={rid} no body")
            return None
    except Exception as e:
        _jq.log.error(f"[QMT-trading] ✗ network fail {path} request_id={rid} err={e}")
        return None


def _trading_order(order_payload, *, request_id=None):
    """调 /api/trading/order 聚合下单接口，返回 {success, order_id, message}

    trading 端点直返 {success, order_id, volume, error_msg, ...}（无 ApiResponse 包装）。

    日志: 用 [QMT-trading] 前缀,与策略自身 log 区分(同进程跑),策略开发者可 grep 区分。
    """
    rid = request_id or '-'
    _jq.log.info(f"[QMT-trading] ▶▶ /order  request_id={rid} payload={order_payload}")
    body = _trading_post("/api/trading/order", order_payload, request_id=rid)
    if body is None:
        return _make_result(False, None, "网络异常")
    if isinstance(body, dict):
        if body.get("success"):
            _jq.log.info(
                f"[QMT-trading] ✓ OK request_id={rid} order_id={body.get('order_id')} "
                f"volume={body.get('volume')} requested={body.get('requested_volume')} "
                f"clamped={body.get('clamped')} price_used={body.get('price_used')}"
            )
            return _make_result(True, body.get("order_id"), "委托已提交")
        else:
            _jq.log.error(
                f"[QMT-trading] ✗ REJECTED request_id={rid} "
                f"err={body.get('error_msg')!r} volume={body.get('volume')} "
                f"requested={body.get('requested_volume')} clamped={body.get('clamped')}"
            )
            return _make_result(False, body.get("order_id"), body.get("error_msg") or "下单失败")
    _jq.log.error(f"[QMT-trading] ✗ bad body request_id={rid} body={body!r}")
    return _make_result(False, None, str(body))


def _trading_cancel(cancel_payload, *, request_id=None):
    """调 /api/trading/cancel_order 聚合撤单接口，返回 {success, order_id, message}"""
    rid = request_id or '-'
    _jq.log.info(f"[QMT-trading] ▶▶ /cancel  request_id={rid} payload={cancel_payload}")
    body = _trading_post("/api/trading/cancel_order", cancel_payload, request_id=rid)
    if body is None:
        return _make_result(False, None, "网络异常")
    if isinstance(body, dict):
        if body.get("success"):
            _jq.log.info(
                f"[QMT-trading] ✓ cancel OK request_id={rid} order_id={body.get('order_id')} "
                f"status={body.get('order_status')}"
            )
            return _make_result(True, body.get("order_id"), "撤单成功")
        else:
            _jq.log.error(
                f"[QMT-trading] ✗ cancel REJECTED request_id={rid} "
                f"err={body.get('error_msg')!r} status={body.get('order_status')}"
            )
            return _make_result(False, body.get("order_id"), body.get("error_msg") or "撤单失败")
    _jq.log.error(f"[QMT-trading] ✗ cancel bad body request_id={rid} body={body!r}")
    return _make_result(False, None, str(body))


def qmt_buy(security, amount, price, *, request_id=None):
    """买入（同步 /api/trading/order）

    request_id: 调用链串联 id,由 push_order 传入;空则自生成。
    price<=0 走 market 单,price=0 让 miniQMT 自己拿最新价。
    """
    rid = request_id or '-'
    _jq.log.debug(
        f"[QMT-trading] qmt_buy request_id={rid} "
        f"security={security} amount={int(amount)} price={price}"
    )
    style = {"type": "market"} if price <= 0 else {"type": "limit", "price": price}
    return _trading_order({
        "security": security,
        "amount": int(amount),
        "style": style,
        "side": "long",
    }, request_id=request_id)


def qmt_sell(security, amount, price, *, request_id=None):
    """卖出（同步 /api/trading/order）

    request_id: 调用链串联 id,由 push_order 传入;空则自生成。
    price<=0 走 market 单,price=0 让 miniQMT 自己拿最新价。
    amount>0 → SELL side='long'（正常卖出）, amount<0 → 绝对值的 SELL side='long'
    """
    rid = request_id or '-'
    _jq.log.debug(
        f"[QMT-trading] qmt_sell request_id={rid} "
        f"security={security} amount={int(amount)} price={price}"
    )
    # 新接口 amount<0=卖出, >0=买入,side='long'表示普通卖出
    # jqtrade_mini 的 amount 传正数，映射成新接口的负数
    sell_amount = -abs(int(amount))
    style = {"type": "market"} if price <= 0 else {"type": "limit", "price": price}
    return _trading_order({
        "security": security,
        "amount": sell_amount,
        "style": style,
        "side": "long",
    }, request_id=request_id)


def _extract_cancel_order_id(order_arg):
    """从 cancel_order 入参提取 order_id。

    聚宽 cancel_order(order, market=True) 的 order 入参:
    - Order 对象（策略从 get_orders() 取）→ 取 .order_id 属性
    - str security code → 当前不支持（需先查 get_orders 拿到 order_id,后续扩展）
    - 其他（None / 空）→ 返回 None 跳过转发
    """
    if order_arg is None:
        return None
    if hasattr(order_arg, "order_id"):
        try:
            return int(order_arg.order_id)
        except (TypeError, ValueError):
            return None
    return None


def qmt_cancel_order(order_id, *, request_id=None):
    """撤单（同步 /api/trading/cancel_order）

    request_id: 调用链串联 id,由 push_order 传入;空则自生成。
    """
    rid = request_id or '-'
    _jq.log.debug(f"[QMT-trading] qmt_cancel_order request_id={rid} order_id={order_id}")
    return _trading_cancel({
        "order_id": str(order_id),
    }, request_id=request_id)


def qmt_get_trade_config():
    """查询服务端交易开关状态（True=允许交易, False=禁止交易）

    通过 _extract_qmt_data 走统一 envelope 解包路径,
    helper 返回 data_field(C 端点简单结构);helper 返回非 dict 时按 None 处理。
    """
    url = _qmt_url("/api/config/trade")
    success, body = _jq._http_post(
        url, payload=None, headers=_QMT_HEADERS,
        method="GET", timeout=HTTP_TIMEOUT, success_code=200,
    )
    if not success:
        if body is None:
            reason = "网络异常(连接失败/超时),method=GET /api/config/trade"
        else:
            reason = (
                f"服务端响应 code={body.get('code', '?')} "
                f"message={body.get('message', '?')},method=GET /api/config/trade"
            )
        _notify_qmt_request_failure("qmt.get_trade_config", {}, reason)
        return None
    data = _extract_qmt_data(body)
    if not isinstance(data, dict):
        return None
    return data.get("trade")


def qmt_set_trade_config(enabled):
    """设置服务端交易开关（True=允许交易, False=禁止交易）"""
    url = _qmt_url("/api/config/trade")
    success, body = _jq._http_post(
        url, payload={"enabled": enabled}, headers=_QMT_HEADERS,
        method="POST", timeout=HTTP_TIMEOUT, success_code=200,
    )
    if not success:
        if body is None:
            reason = "网络异常(连接失败/超时),method=POST /api/config/trade"
        else:
            reason = (
                f"服务端响应 code={body.get('code', '?')} "
                f"message={body.get('message', '?')},method=POST /api/config/trade"
            )
        _notify_qmt_request_failure(
            "qmt.set_trade_config", {"enabled": enabled}, reason,
        )
    return success


def qmt_query_asset():
    """查询账户资金"""
    return _qmt_call("query_stock_asset")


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
    push_order 装饰器只在 action=='buy' + trade_mode != 'test' 时调用本函数。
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


def qmt_query_positions():
    """查询全部持仓"""
    return _qmt_call("query_stock_positions")


def qmt_query_position(security):
    """查询单只股票持仓

    xtquant SDK 没有"按 stock_code 过滤"的查询接口，只能拉全部持仓后筛。
    """
    qmt_code = _qmt_to_code(security)
    all_positions = qmt_query_positions()
    if not isinstance(all_positions, list):
        return None
    for pos in all_positions:
        if isinstance(pos, dict) and pos.get("instrument_id") == qmt_code:
            return pos
    return None


def qmt_query_orders():
    """查询当日订单"""
    return _qmt_call("query_stock_orders")


def qmt_query_trades():
    """查询当日成交"""
    return _qmt_call("query_stock_trades")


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

    返回 0 表示"不限价",qmt_buy/qmt_sell 会走 PRTP_LATEST(5) 让 miniQMT 拿最新价。
    jqtrade_mini 不查行情:order_value 不传价时 amount=0 跳过 dispatch,见 push_order。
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
    if any(k in r for k in ("协议违反", "is_real_trade", "无响应", "解析失败", "format_order")):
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


def _qmt_begin_test_mode():
    """test 模式:每个 order_xxx 临时关服务端交易开关,返回原状态。

    Returns:
        bool | None: 原服务端交易开关状态;None 表示非 test 模式或读取失败
    """
    if _jq._default_ctx.trade_mode != "test":
        return None
    try:
        saved_state = qmt_get_trade_config()
        if saved_state is None:
            _jq.log.debug("[test模式] 读取服务端交易开关失败,跳过本轮临时禁用")
            return None
        qmt_set_trade_config(False)
        _jq.log.debug(f"[test模式] 临时关闭服务端交易开关 saved_state={saved_state}")
        return saved_state
    except Exception as e:
        _jq.log.debug(f"[test模式] 临时关闭服务端交易开关异常: {type(e).__name__}: {e}")
        return None


def _qmt_end_test_mode(saved_state):
    """test 模式:恢复服务端交易开关。

    saved_state 为 None 时跳过(非 test 模式或临时禁用失败)。
    恢复失败仅 log.debug,不影响 order_* 主流程。
    """
    if saved_state is None:
        return
    try:
        qmt_set_trade_config(saved_state)
        _jq.log.debug(f"[test模式] 恢复服务端交易开关 restored={saved_state}")
    except Exception as e:
        _jq.log.debug(f"[test模式] 恢复服务端交易开关异常: {type(e).__name__}: {e}")


def push_order(func):
    """包装下单函数：先调用聚宽原版，再按函数名分支追加 QMT 转发。

    覆盖 6 种 order_* 函数签名（按 func.__name__ 分支）:
    - 'order_value':           args[1] 是元,换算 amount = int(abs(value)/actual_price)
    - 'order_target':          args[1] 是目标股数,按当前持仓差额计算实际买卖量
    - 'order_target_value':    同 order_target
    - 'cancel_order':          args[0] 是 Order 对象,提取 order_id 转发 cancel_order_stock
    - 其他 (order/order_shares): args[1] 是正负股数,正数买/负数卖

    仅 enable_trade_mode("test") 或 live+sim_trade 会安装本装饰器；
    装上后 wrapper 内无条件走转发（trade_mode 已决定装不装,运行时不再判）。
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
            # 撤单独立路径：不解析 buy/sell/action,直接调 qmt_cancel_order(order_id)
            try:
                request_id = _gen_request_id()
                cancel_id = _extract_cancel_order_id(args[0] if args else None)
                if cancel_id is None:
                    arg_type = type(args[0]).__name__ if args else "None"
                    _jq.log.debug(f"[QMT撤单跳过] request_id={request_id} 无法提取 order_id from {arg_type}")
                    return result

                _jq.log.debug(f"[QMT撤单信号] request_id={request_id} order_id={cancel_id}")

                saved_trade_state = _qmt_begin_test_mode()
                try:
                    qmt_cancel = qmt_cancel_order(cancel_id, request_id=request_id)
                    if qmt_cancel is not None and not qmt_cancel.get('success', False):
                        _notify_qmt_order_failure(
                            security="cancel", action="cancel",
                            display=f"order_id={cancel_id}", actual_price=0,
                            reason=qmt_cancel.get('message', '撤单失败'),
                            request_id=request_id,
                        )
                    elif qmt_cancel is not None and qmt_cancel.get('success', False):
                        _notify_qmt_order_success(
                            security="cancel", action="cancel",
                            display=f"order_id={cancel_id}", actual_price=0,
                            order_id=qmt_cancel.get('order_id'),
                            request_id=request_id,
                        )
                finally:
                    _qmt_end_test_mode(saved_trade_state)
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

            _jq.log.debug(f"[QMT信号] request_id={request_id} {security} {action} {display}股 @{actual_price}")

            # buy 路径按 QMT cash 调股数(A股 1 手 = 100 股,整手化)
            # - test 模式也调:fake 响应不影响 JQ(两条独立通道),回测能完整模拟 cash 调整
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

            # test 模式:每个 order_xxx 临时关服务端交易开关,请求结束后恢复(防长期处于测试模式)
            saved_trade_state = _qmt_begin_test_mode()
            try:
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
                    is_fake = qmt_result.get('_was_fake_response', False)

                    # live 模式 + fake 响应:自动恢复一次(打开服务端开关 + 重试)
                    if _jq._default_ctx.trade_mode == "live" and is_fake:
                        _jq.log.warning(f"[QMT-LIVE-BLOCKED] request_id={request_id} live 模式 fake 响应,自动尝试 qmt_set_trade_config(True) 恢复")
                        try:
                            recovery_ok = qmt_set_trade_config(True)
                        except Exception as e:
                            _jq.log.error(f"[QMT-LIVE-BLOCKED] request_id={request_id} qmt_set_trade_config(True) 异常:{type(e).__name__}: {e}")
                            recovery_ok = False
                        if recovery_ok:
                            _jq.log.info(f"[QMT-LIVE-BLOCKED] request_id={request_id} 服务端开关已恢复,重试订单")
                            try:
                                retry_result = _dispatch_to_qmt(security, action, amount, actual_price, request_id=request_id)
                            except Exception as e:
                                _jq.log.error(f"[QMT-LIVE-BLOCKED] request_id={request_id} 重试派发异常:{type(e).__name__}: {e}")
                                retry_result = None
                            if retry_result is not None and retry_result.get('success', False):
                                _jq.log.info(f"[QMT-LIVE-BLOCKED] request_id={request_id} 重试成功:{retry_result.get('message', '')}")
                                _notify_qmt_order_success(security, action, display, actual_price,
                                                          retry_result.get('order_id'),
                                                          request_id=request_id)
                                return result  # 重试成功,跳过失败通知
                            # 重试仍失败,用最新结果覆盖 message 和 is_fake
                            if retry_result is not None:
                                failure_msg = retry_result.get('message', failure_msg)
                                is_fake = retry_result.get('_was_fake_response', is_fake)
                            _jq.log.error(f"[QMT-LIVE-BLOCKED] request_id={request_id} 重试仍失败:{failure_msg}")
                        else:
                            _jq.log.error(f"[QMT-LIVE-BLOCKED] request_id={request_id} qmt_set_trade_config(True) 调用失败,跳过恢复")

                    # 通知(live 模式 fake 响应:消息加 marker 前缀便于日志聚合,off 模式不加)
                    notify_msg = (
                        f"[QMT-LIVE-BLOCKED] {failure_msg}"
                        if (_jq._default_ctx.trade_mode == "live" and is_fake)
                        else failure_msg
                    )
                    _notify_qmt_order_failure(security, action, display, actual_price, notify_msg,
                                              request_id=request_id)

                # 成功通知(DEBUG dry-run 模式 qmt_result is None 时不发)
                elif qmt_result is not None and qmt_result.get('success', False):
                    _notify_qmt_order_success(security, action, display, actual_price,
                                              qmt_result.get('order_id'),
                                              request_id=request_id)
            finally:
                _qmt_end_test_mode(saved_trade_state)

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
    return f"[jqtrade] 信号目标={QMT_SERVER}/api/trader/call"


def _install_order_decorators():
    """从调用栈找到策略 globals，按 trade_mode 幂等包装 order_*。

    装饰完成后探测一次 QMTServer 服务端交易开关；探测结果只用于
    debug 日志,失败(网络/告警链路本身)用 try/except 隔离,绝不阻断
    装饰结果。探测仅在真正找到策略 order 函数并完成包装时发生,
    避免 import 阶段或回测场景产生 QMTServer 请求。
    """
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
            # 装饰完成后再探测:仅在 test / live+sim_trade 真正进入此函数时才发请求
            # live + 回测 不会到这一步(enable_trade_mode 提前返回),off 模式同上
            try:
                current = qmt_get_trade_config()
                if current is True:
                    _jq.log.debug("[jqtrade] 服务端交易开关为开启状态")
                elif current is False:
                    _jq.log.debug("[jqtrade] 服务端交易开关为关闭状态，按当前状态运行（未自动开启）")
                else:
                    _jq.log.debug("[jqtrade] 无法读取服务端交易开关状态，请人工确认")
                    # 探测失败:走 send_message 双通道告警(微信 + 飞书)
                    # send_message 内部异常会被吞掉(模块级 send_message 已 try/except),
                    # 这里再套一层防御,确保告警失败不阻断装饰
                    try:
                        _jq.send_message(
                            f"[QMT探测失败] 启用 {_jq._default_ctx.trade_mode!r} 模式时,"
                            f"无法读取服务端交易开关状态。请检查 QMTServer 与网络。",
                            channel='weixin',
                        )
                    except Exception as alert_err:
                        _jq.log.debug(
                            f"[jqtrade] 探测失败告警发送异常: {type(alert_err).__name__}: {alert_err}"
                        )
            except Exception as e:
                _jq.log.debug(f"[jqtrade] 探测服务端交易开关异常: {type(e).__name__}: {e}")
                # 探测本身抛异常:同样走 send_message 双通道告警
                try:
                    _jq.send_message(
                        f"[QMT探测异常] 启用 {_jq._default_ctx.trade_mode!r} 模式时探测交易开关异常: "
                        f"{type(e).__name__}: {e}",
                        channel='weixin',
                    )
                except Exception as alert_err:
                    _jq.log.debug(
                        f"[jqtrade] 探测异常告警发送异常: {type(alert_err).__name__}: {alert_err}"
                    )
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

    字段名 `stock_code` 由上游 xtquant SDK 决定，QMTBridge 严格透传。
    见 QMTBridge/docs/USAGE.md:309-318 与 serialization.py:59-66 的反射逻辑。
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

    从 setup_quant 设置的 `_context` 全局取 context（与其他 jqtrade_mini 函数一致），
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

    # jqtrade_mini 不 import jqdata；send_message 由策略 globals 注入，
    # 走模块级 send_message 入口转发（内部 _find_from_stack + 异常吞掉）。
    if not _jq.send_message(msg, channel='weixin'):
        report['errors'].append("send_message 不可用或发送失败")
        _jq.log.debug("[对账] [err] send_message 不可用或发送失败,未发出")
        return report

    report['sent'] = True
    _jq.log.debug(f"[对账] [ok] 通知已发 sent=True 差异={len(diffs)} msg_len={len(msg)} 注:双通道分成败由 push_send_message 吞掉,errors 不记录")
    return report
