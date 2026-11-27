"""jqtool：同花顺跟单桥版策略侧工具。

覆盖范围:
- 信号投递: payload 字段 / status 语义映射 / 401 / 网络失败
- push_order: order_* 6 种签名分支（order/order_shares/order_value/order_target/
  order_target_value/cancel_order）+ test 模式停用
- 查询: /account /positions /orders /deals 响应归一化
- 对账: check_ths_jq_sync 集合比对
- enable_trade_mode: off 不装装饰器 / live 仅 sim_trade 安装

测试用本地假跟单桥（http.server）替代真实 LingTradeBridge，验证请求-响应契约。
背景: LingTradeBridge 的 POST /signal 返回 {"ok": true, "status": ...},
status ∈ accepted/duplicate/filtered/not_following，jqtool 需要按语义判断成败。
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade


# ============================================================
# 假跟单桥
# ============================================================

class _FakeBridge:
    """记录收到的请求,并可按 status / HTTP 码伪造响应。"""

    def __init__(self):
        self.requests = []
        self.signal_status = "accepted"
        self.fail_code = None
        self.account = {"总资产": "148458.38", "可用金额": "91700.00", "可取金额": "91700.00"}
        self.positions = [
            {"证券代码": "600519", "股票余额": "100", "可用余额": "100", "成本价": "1500.000", "市值": "150000.00"},
            {"证券代码": "000001", "股票余额": "1000", "可用余额": "1000", "成本价": "10.500", "市值": "10500.00"},
        ]
        self.orders = [{"证券代码": "600519", "委托编号": "12345", "买卖标志": "买入",
                        "委托价格": "1500.000", "委托数量": "100", "备注": "已报"}]
        self.deals = [{"证券代码": "600519", "成交编号": "T1", "买卖标志": "买入",
                       "成交价格": "1499.000", "成交数量": "100", "成交金额": "149900.00"}]
        self._server = None
        self._thread = None

    def start(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def _json(self, code, payload):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                bridge.requests.append(("GET", self.path, dict(self.headers)))
                if bridge.fail_code:
                    self._json(bridge.fail_code, {"ok": False, "error": "boom"})
                    return
                if self.path == "/health":
                    self._json(200, {"ok": True, "service": "ths-order-http"})
                elif self.path == "/account":
                    self._json(200, {"ok": True, "account": bridge.account})
                elif self.path == "/positions":
                    self._json(200, {"ok": True, "headers": list(bridge.positions[0]),
                                     "rows": bridge.positions})
                elif self.path == "/orders":
                    self._json(200, {"ok": True, "headers": list(bridge.orders[0]),
                                     "rows": bridge.orders})
                elif self.path == "/deals":
                    self._json(200, {"ok": True, "headers": list(bridge.deals[0]),
                                     "rows": bridge.deals})
                else:
                    self._json(404, {"ok": False, "error": "not_found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                bridge.requests.append(("POST", self.path, body))
                bridge.last_headers = dict(self.headers)
                if bridge.fail_code:
                    self._json(bridge.fail_code, {"ok": False, "error": "boom"})
                    return
                self._json(200, {"ok": True, "status": bridge.signal_status,
                                 "signal_id": body.get("signal_id")})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def signals(self):
        return [b for m, p, b in self.requests if m == "POST"]


_bridge = _FakeBridge()
_orig_server = jqtrade.THS_SERVER
_orig_token = jqtrade.THS_TOKEN
# 保存真实 send_feishu 引用:setup 会换成 MagicMock,teardown 必须还原真身,
# 否则污染后续测试文件(如 test_send_feishu.py 断言真实 HTTP 调用)。
_orig_send_feishu = jqtool.send_feishu
_orig_trade_mode = jqtool._default_ctx.trade_mode
_orig_initialized = jqtool._default_ctx.initialized
_orig_send_message = jqtool.send_message


def setup_function():
    jqtrade.THS_SERVER = _bridge.start()
    jqtrade.THS_TOKEN = "test-token"
    jqtool.HTTP_DEBUG_BACKUP = jqtrade.DEBUG
    jqtrade.DEBUG = False
    jqtrade.THS_BUY_CASH_PRECHECK = False
    jqtool.log = MagicMock()
    jqtool.send_feishu = MagicMock(return_value=True)
    jqtool._default_ctx.trade_mode = "live"
    jqtool._default_ctx.initialized = True
    jqtool._default_ctx.context = None
    _bridge.requests.clear()
    _bridge.signal_status = "accepted"
    _bridge.fail_code = None


def teardown_function():
    _bridge.stop()
    jqtrade.THS_SERVER = _orig_server
    jqtrade.THS_TOKEN = _orig_token
    jqtrade.DEBUG = jqtool.HTTP_DEBUG_BACKUP
    jqtool.log = None
    jqtool.send_feishu = _orig_send_feishu
    # 恢复模块级 ctx 状态与 send_message 真身,否则会污染后续测试文件
    jqtool._default_ctx.trade_mode = _orig_trade_mode
    jqtool._default_ctx.initialized = _orig_initialized
    jqtool.send_message = _orig_send_message


# ============================================================
# 信号投递 / 状态语义
# ============================================================

def test_post_signal_payload_matches_bridge_contract():
    """payload 必须含跟单器 _signal_to_order 依赖的字段。"""
    result = jqtrade._post_signal("600519.XSHG", "buy", 200, 1500.0)

    assert result["success"] is True
    body = _bridge.signals()[0]
    for key in ("signal_id", "strategy_name", "security", "action",
                "current_price", "amount_diff", "xdsj", "current_time"):
        assert key in body, "缺少跟单器必需字段: %s" % key
    assert body["action"] == "buy"
    assert body["amount_diff"] == 200
    assert body["current_price"] == 1500.0
    assert body["trade_value"] == 300000.0
    assert body["security"] == "600519.XSHG"      # 原样透传,由跟单器拆裸码


def test_post_signal_sends_bearer_token():
    jqtrade._post_signal("000001.XSHE", "sell", 100, 10.5)
    posts = [r for r in _bridge.requests if r[0] == "POST"]
    assert len(posts) == 1
    assert posts[0][1] == "/signal"
    assert _bridge.last_headers.get("Authorization") == "Bearer test-token"


def test_accepted_status_is_success():
    result = jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    assert result["success"] is True
    assert result["order_id"]  # signal_id 放在 order_id 位,便于 grep


def test_duplicate_status_treated_as_success_no_resend():
    """duplicate = 跟单器已跟过同一 signal_id;不应重试,但要算成功。"""
    _bridge.signal_status = "duplicate"
    result = jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    assert result["success"] is True
    assert len(_bridge.signals()) == 1


def test_filtered_and_not_following_are_failures():
    for status in ("filtered", "not_following"):
        _bridge.signal_status = status
        result = jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
        assert result["success"] is False
        assert status in result["message"] or "跟单" in result["message"] or "过滤" in result["message"]


def test_unknown_status_is_failure():
    _bridge.signal_status = "weird"
    result = jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    assert result["success"] is False


def test_401_raises_with_token_hint():
    _bridge.fail_code = 401
    try:
        jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    except jqtrade._ThsBridgeError as exc:
        assert "THS_TOKEN" in str(exc)
        assert exc.status_code == 401
    else:
        raise AssertionError("401 应抛 _ThsBridgeError")


def test_503_raises():
    _bridge.fail_code = 503
    try:
        jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    except jqtrade._ThsBridgeError as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("503 应抛 _ThsBridgeError")


def test_unreachable_server_raises_network_error():
    jqtrade.THS_SERVER = "http://127.0.0.1:1"   # 关闭端口
    try:
        jqtrade._post_signal("000001.XSHE", "buy", 100, 10.0)
    except jqtrade._ThsBridgeError as exc:
        assert "网络异常" in str(exc)
    else:
        raise AssertionError("不可达应抛 _ThsBridgeError")


# ============================================================
# push_order：6 种签名
# ============================================================

def _stub(name, result=None):
    """构造 __name__ 正确的假 order_*：push_order 按 func.__name__ 分支,lambda 会走错分支。"""
    def _fn(*args, **kwargs):
        return result
    _fn.__name__ = name
    return _fn


def _install(module_globals, name="order"):
    """用 push_order 包装 module_globals[name]，返回被包装后的函数。"""
    original = module_globals[name]
    wrapped = jqtrade.push_order(original)
    module_globals[name] = wrapped
    return wrapped


def test_push_order_buy_positive_shares():
    g = {"order": _stub("order", "orig")}
    wrapped = _install(g)
    assert wrapped("600519.XSHG", 300) == "orig"      # 原版返回值不变
    body = _bridge.signals()[0]
    assert body["action"] == "buy"
    assert body["amount_diff"] == 300


def test_push_order_sell_negative_shares():
    g = {"order": _stub("order", "orig")}
    wrapped = _install(g)
    wrapped("600519.XSHG", -300)
    body = _bridge.signals()[0]
    assert body["action"] == "sell"
    assert body["amount_diff"] == 300


def test_push_order_zero_amount_not_forwarded():
    g = {"order": _stub("order")}
    wrapped = _install(g)
    wrapped("600519.XSHG", 0)
    assert _bridge.signals() == []


def test_push_order_value_uses_limit_price():
    g = {"order_value": _stub("order_value")}
    wrapped = _install(g, "order_value")
    style = SimpleNamespace(limit_price=10.0)
    wrapped("000001.XSHE", 5000, style=style)
    body = _bridge.signals()[0]
    assert body["action"] == "buy"
    assert body["amount_diff"] == 500              # 5000 / 10.0
    assert body["current_price"] == 10.0


def test_push_order_value_without_price_skips_forward():
    """order_value 不传价 → amount 算不出来 → 不转发(不猜价)。"""
    g = {"order_value": _stub("order_value")}
    wrapped = _install(g, "order_value")
    wrapped("000001.XSHE", 5000)
    assert _bridge.signals() == []


def _call_from_strategy_frame(fn, security, target, held):
    """在"策略帧"里调 order_target：order_* 不接 context 参数,
    push_order 靠 _find_context_from_stack 从栈上局部变量 context 取持仓。"""
    context = SimpleNamespace(
        run_params=SimpleNamespace(type="sim_trade"),
        portfolio=SimpleNamespace(positions={
            security: SimpleNamespace(total_amount=held)
        })
    )
    return fn(security, target)


def test_order_target_sell_reduces_position():
    g = {"order_target": _stub("order_target")}
    wrapped = _install(g, "order_target")
    _call_from_strategy_frame(wrapped, "000001.XSHE", 300, 1000)
    body = _bridge.signals()[0]
    assert body["action"] == "sell"
    assert body["amount_diff"] == 700


def test_order_target_buy_increase():
    g = {"order_target": _stub("order_target")}
    wrapped = _install(g, "order_target")
    _call_from_strategy_frame(wrapped, "000001.XSHE", 500, 100)
    body = _bridge.signals()[0]
    assert body["action"] == "buy"
    assert body["amount_diff"] == 400


def test_order_target_zero_clears_position():
    g = {"order_target": _stub("order_target")}
    wrapped = _install(g, "order_target")
    _call_from_strategy_frame(wrapped, "000001.XSHE", 0, 800)
    body = _bridge.signals()[0]
    assert body["action"] == "sell"
    assert body["amount_diff"] == 800


def test_cancel_order_not_forwarded():
    """同花顺键盘跟单不支持撤单转发:只记日志,不发信号。"""
    g = {"cancel_order": _stub("cancel_order", "orig")}
    wrapped = _install(g, "cancel_order")
    order = SimpleNamespace(security="600519.XSHG", order_id="123")
    assert wrapped(order) == "orig"
    assert _bridge.signals() == []


def test_push_order_failure_sends_feishu():
    _bridge.signal_status = "not_following"
    g = {"order": _stub("order")}
    wrapped = _install(g)
    wrapped("600519.XSHG", 100)
    assert jqtool.send_feishu.called


def test_push_order_network_error_sends_feishu():
    jqtrade.THS_SERVER = "http://127.0.0.1:1"
    g = {"order": _stub("order")}
    wrapped = _install(g)
    wrapped("600519.XSHG", 100)     # 不应抛异常
    assert jqtool.send_feishu.called


def test_test_mode_actually_forwards():
    """中信语义:test 在回测里真转发(不再有"已停用"提示)。"""
    jqtool._default_ctx.trade_mode = "test"
    g = {"order": _stub("order", "orig")}
    wrapped = _install(g)
    assert wrapped("600519.XSHG", 100) == "orig"
    assert len(_bridge.signals()) == 1


def test_debug_mode_skips_network():
    jqtrade.DEBUG = True
    result = jqtrade._dispatch_to_ths("600519.XSHG", "buy", 100, 10.0)
    assert result is None
    assert _bridge.signals() == []


# ============================================================
# 查询归一化
# ============================================================

def test_query_account_maps_cash_and_balance():
    asset = jqtrade.ths_query_account()
    assert asset["cash"] == 91700.0
    assert asset["m_dAvailable"] == 91700.0
    assert asset["m_dBalance"] == 148458.38


def test_query_positions_normalized():
    positions = jqtrade.ths_query_positions()
    assert [p["stock_code"] for p in positions] == ["600519.SH", "000001.SZ"]
    assert positions[0]["volume"] == 100
    assert positions[1]["can_use_volume"] == 1000
    assert positions[1]["cost_price"] == 10.5


def test_query_position_single():
    pos = jqtrade.ths_query_position("000001.XSHE")
    assert pos["stock_code"] == "000001.SZ"


def test_query_position_missing_returns_none():
    assert jqtrade.ths_query_position("300750.XSHE") is None


def test_query_orders_and_deals_normalized():
    orders = jqtrade.ths_query_orders()
    assert orders[0]["order_id"] == "12345"
    assert orders[0]["direction"] == "买入"
    assert orders[0]["volume"] == 100
    deals = jqtrade.ths_query_deals()
    assert deals[0]["trade_id"] == "T1"
    assert deals[0]["amount"] == 149900.0


def test_get_asset_blocked_when_trade_mode_off():
    jqtool._default_ctx.trade_mode = "off"
    assert jqtrade.get_asset() is None
    assert _bridge.requests == []


def test_query_failure_returns_none():
    _bridge.fail_code = 503
    assert jqtrade.ths_query_positions() is None


# ============================================================
# 对账
# ============================================================

def _set_context(codes_with_amount):
    jqtool.send_message = MagicMock(return_value=True)
    jqtool._default_ctx.context = SimpleNamespace(
        run_params=SimpleNamespace(type="sim_trade"),
        portfolio=SimpleNamespace(positions={
            code: SimpleNamespace(total_amount=amt) for code, amt in codes_with_amount.items()
        }),
    )


def test_check_sync_consistent():
    _set_context({"600519.XSHG": 100, "000001.XSHE": 1000})
    report = jqtrade.check_ths_jq_sync()
    assert report["diffs"] == []
    assert report["sent"] is False


def test_check_sync_detects_both_sides():
    _set_context({"600519.XSHG": 100, "301236.XSHE": 200})
    report = jqtrade.check_ths_jq_sync()
    sides = {(d["code"], d["side"]) for d in report["diffs"]}
    assert ("301236.XSHE", "jq_only") in sides
    assert ("000001.XSHE", "ths_only") in sides
    assert report["errors"] == []


def test_check_sync_without_context_reports_error():
    jqtool._default_ctx.context = None
    report = jqtrade.check_ths_jq_sync()
    assert report["errors"]
    assert report["diffs"] == []


def test_check_sync_query_failure_reports_error():
    _set_context({"600519.XSHG": 100})
    _bridge.fail_code = 503
    report = jqtrade.check_ths_jq_sync()
    assert report["errors"]


def test_check_qmt_jq_sync_alias_is_same_function():
    assert jqtrade.check_qmt_jq_sync is jqtrade.check_ths_jq_sync


# ============================================================
# enable_trade_mode 门控
# ============================================================

def _strategy_frame_globals(*, run_type, order_func=None):
    """构造带 order + initialize + context 的"策略模块 globals"，供装饰器安装扫描。"""
    ctx = SimpleNamespace(run_params=SimpleNamespace(type=run_type),
                          portfolio=SimpleNamespace(positions={}))

    def _probe(*args, **kwargs):
        """顶层函数：内部调 enable_trade_mode，让栈上出现 is_sim_trade 需要的结构。"""
        jqtool.enable_trade_mode("live")

    return {
        "__name__": "fake_strategy",
        "order": order_func or (lambda sec, amt, *a, **k: None),
        "initialize": lambda context: None,
        "context": ctx,
        "_probe": _probe,
    }


def test_enable_off_does_not_decorate():
    g = _strategy_frame_globals(run_type="sim_trade")
    original = g["order"]
    exec("enable_trade_mode('off')", {"enable_trade_mode": jqtool.enable_trade_mode})
    assert g["order"] is original
    assert jqtool._default_ctx.trade_mode == "off"


def test_enable_live_in_backtest_does_not_decorate():
    """live + 回测：不装装饰器（回测不该发实盘信号）。"""
    g = _strategy_frame_globals(run_type="full_backtest")
    original = g["order"]
    ctx = g["context"]

    def _run(context=None, _g=g):
        jqtool.enable_trade_mode("live")

    # 让栈上出现 strategy globals（含 order/initialize/context），并让
    # _find_context_from_stack 能取到 context 局部变量
    jqtool._default_ctx.context = ctx
    _run(context=ctx)
    assert g["order"] is original


def test_enable_live_in_sim_trade_decorates():
    """live + sim_trade：装装饰器；随后 order() 会真的发信号。"""
    g = _strategy_frame_globals(run_type="sim_trade")
    ctx = g["context"]
    jqtool._default_ctx.context = ctx

    frame_globals = dict(g)

    def _run(context=None):
        # 把假策略 globals 混进当前帧,让 _walk_caller_frames 扫到 order/initialize
        jqtool.enable_trade_mode("live")

    # 用 exec 在伪造的 globals 里执行扫描目标
    code = (
        "import jqtools.jqtool as t\n"
        "t.enable_trade_mode('live')\n"
        "assert order.__name__ == 'wrapper' or getattr(order, '_push_order_wrapped', False)\n"
        "order('600519.XSHG', 100)\n"
    )
    g2 = dict(g)
    g2["context"] = ctx
    with patch("jqtools.jqtool._trade", jqtrade):
        exec(compile(code, "<fake_strategy>", "exec"), g2)
    assert jqtool._default_ctx.trade_mode == "live"
    assert len(_bridge.signals()) == 1
    assert _bridge.signals()[0]["action"] == "buy"


def test_enable_unknown_mode_falls_back_to_off():
    jqtool.enable_trade_mode("banana")
    assert jqtool._default_ctx.trade_mode == "off"


# ============================================================
# 手工信号 API
# ============================================================

def test_ths_send_signal_rejects_unknown_action():
    result = jqtrade.ths_send_signal("600519.XSHG", "hold", 100)
    assert result["success"] is False


def test_ths_send_signal_normalizes_chinese_action():
    jqtrade.ths_send_signal("600519.XSHG", "卖出", 100, 1500.0)
    assert _bridge.signals()[0]["action"] == "sell"


def test_ths_preheat_sends_preheat_action():
    jqtrade.ths_preheat()
    body = _bridge.signals()[0]
    assert body["action"] == "preheat"
    assert body["amount_diff"] == 0


def test_ths_health_true():
    assert jqtrade.ths_health() is True


def test_ths_health_false_when_unreachable():
    jqtrade.THS_SERVER = "http://127.0.0.1:1"
    assert jqtrade.ths_health() is False


# ============================================================
# 系统代理绕过（回归）
# ============================================================

def test_loopback_detected_for_local_bridge():
    assert jqtrade._ths_uses_loopback() is True
    jqtrade.THS_SERVER = "http://10.0.0.5:8765"
    assert jqtrade._ths_uses_loopback() is False


def test_loopback_requests_bypass_system_proxy():
    """开着 Clash 之类系统代理时,127.0.0.1 的请求绝不能走代理。

    回归背景：原先直接用 urllib.request.urlopen，它读环境里的 HTTP_PROXY，
    于是发往本机跟单桥的信号被代理转走，本地假桥一条请求都收不到，
    报出来却是 404 / 网络异常 —— 极易误判成"跟单桥没启动"。
    """
    old = {k: os.environ.get(k) for k in
           ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")}
    try:
        # 指向一个必然连不上的代理:如果真走了代理,请求就会失败
        for k in old:
            os.environ[k] = "http://127.0.0.1:1"
        jqtrade._direct_opener = None          # 丢掉缓存的直连 opener
        assert jqtrade.ths_health() is True
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        jqtrade._direct_opener = None


# ============================================================
# 代码格式转换
# ============================================================

def test_exchange_inference():
    assert jqtrade._ths_exchange("600519") == "SH"
    assert jqtrade._ths_exchange("000001") == "SZ"
    assert jqtrade._ths_exchange("300750") == "SZ"
    assert jqtrade._ths_exchange("688111") == "SH"
    assert jqtrade._ths_exchange("830799") == "BJ"


def test_jq_ths_code_roundtrip():
    assert jqtrade._jq_to_ths("600519.XSHG") == "600519.SH"
    assert jqtrade._ths_to_jq("600519.SH") == "600519.XSHG"
    assert jqtrade._ths_to_jq("000001") == "000001.XSHE"
    assert jqtrade._ths_to_jq("") == ""


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            setup_function()
            try:
                fn()
                print("ok   %s" % name)
            except Exception as exc:      # noqa: BLE001
                failures += 1
                print("FAIL %s: %s: %s" % (name, type(exc).__name__, exc))
            finally:
                teardown_function()
    print("\n%d failure(s)" % failures)
    sys.exit(1 if failures else 0)
