"""聚宽策略交易桥 —— 中信证券跟单(ZX_SERVER)。

本模块不能单独运行:必须与同目录的 jqtool.py 一起上传,且聚宽侧改名为
jqtrade.py。jqtool 在 import 阶段 `import jqtrade`,成功后把本模块 __all__
里的公开名字注入自己,策略侧仍然只 `from jqtool import *`。

test 模式语义:**回测专用**。只在回测环境装装饰器并真转发,用来验证整条链路;
模拟交易里一条都不发(那是 live 的地盘),并且模式会降级回 off ——
忘了把 test 改回 live 的后果是模拟盘静默不发单(安全侧)。

账户:信号里不带账户,走哪个账户由服务端按策略名去白名单里查。
要让策略走信用账户,去服务端改配置,不要改策略代码。
"""

import atexit
import collections
import hashlib
import json
import re
import sys
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from functools import wraps
try:
    from jqtools import jqtool as _jq   # 仓库内:与测试/调用方共用同一个模块实例
except ImportError:                     # 上传到聚宽后是同目录顶层模块
    import jqtool as _jq

__all__ = [
    "get_asset", "get_positions", "get_orders", "get_trades",
    "check_jq_sync", "check_qmt_jq_sync",
    "send_signal", "health", "health_detail",
    "follow_status", "version", "set_config", "set_strategy_name",
]



# ============================================================
# 中信证券跟单桥配置（LingTradeBridge 中信版 HTTP 信号服务）
# ============================================================
# 跟单器默认监听 127.0.0.1:8899（见 LingTradeBridge core/src/config.rs 的 def_http_port）。
# 注意：策略跑在聚宽云端时，"127.0.0.1" 指的是聚宽那台机器，收不到你本机的信号 ——
#       要么把 ZX_SERVER 指向能访问到跟单器的地址（需自行做内网穿透/端口映射,
#       且 HTTP 是明文，务必先改掉默认 Token），要么换通道。
#       顺带一提：同花顺版跟单器默认是 8765，端口填错会连到另一套桥，
#       health() 会校验 service 名来挡住这种串台。
ZX_SERVER = "http://127.0.0.1:8899"
# 鉴权 Token，必须与跟单器配置项 http_api_token 完全一致（请求头 Authorization: Bearer <token>）。
# 明文写在这里是有意的：策略文件要整份贴进聚宽云端，那边读不到外部配置，
# 只有文件自带的值能生效。要公开这份文件，先把 Token 换掉。
ZX_TOKEN = "zx_bridge_token_placeholder"

# 账户不在这里配。
#
# normal（普通交易）和 credit（信用交易）是**平行的两套界面**：账户号、股东代码、
# 持仓、委托各不相通。但**用哪一套不归本模块决定** —— 服务端按策略名去它的白名单
# 里查这个策略该走哪个账户，本模块只把信号发出去。
#
# 为什么这么分：账户决定真钱落在哪套户上。让跑在聚宽云端的脚本自己选，等于把
# 这件事交给它；而写在服务端配置里，改一次只影响某一个策略，看得见、改得准。
# 要换账户就去服务端改白名单，不要改策略代码。
#
# 早先这里有个 ZX_DEFAULT_ACCOUNT 常量，会把账户拼进 URL（/credit/signal）。
# 那些带账户的路径服务端仍保留（本机工具在用），但本模块**一律不调**。

# 信号超时：跟单器在 HTTP 线程里同步跑完整下单流程（切页签/填单/AX 点击/等回报，
# 必要时还要先解锁客户端），一笔单几秒很正常，这里给足 60s。超时不代表没下单 ——
# 跟单器可能仍在执行，且它会按 signal_id 去重，所以本模块**不自动重试**，只报失败让人工核对。
SIGNAL_TIMEOUT = 60
# 查询超时：/account /positions 等要切页签 + 截图 + OCR，不是纯内存查询。
# 实测（8899 真桥，本机）：positions/orders/deals 亚秒级，account 约 4.7s，
# 撤单列表约 6.8s —— 原来给 8s 只剩一点余量，客户端一忙就会误判超时。给 20s。
QUERY_TIMEOUT = 20

# 买入现金预检：True 时 buy 前先读中信证券「资金明细」可用金额，按可用资金整手化调股数。
# 默认 False —— 读账户要先切页签(会瞬时借前台),盘中高频查反而添乱；跟单器本身有
# 买入价格上限/比例控制，资金不足时客户端会自己拒单。
ZX_BUY_CASH_PRECHECK = False

# 买入金额预检：留 0.5% 现金当手续费/价格波动 buffer（仅 ZX_BUY_CASH_PRECHECK=True 生效）
BUY_CASH_BUFFER = 0.005

# 换算参考价能不能从跟单桥的持仓表里取。
#
# order_value / order_target_value / order_percent 这类「按金额下单」的接口，
# 必须先把金额换成本次要下的**股数** —— 中信证券的委托单只认价格和数量，
# 数量绝不能省。而换算离不开一个价格。
#
# 取价优先级见 _resolve_ref_price：限价 > 聚宽成交均价 > 聚宽行情现价 > 桥持仓现价。
# 最后那一档要读客户端的持仓页（切页签 + 截图 + OCR，约一秒且会短暂借走前台），
# 所以默认关闭：正常路径上聚宽自己的行情就够用，不必为此动客户端。
ZX_REF_PRICE_FROM_BRIDGE = False

# 桥持仓价的缓存秒数。同一根 bar 里对同一只票可能连下好几单（分批建仓），
# 每单都去切一次页签纯属自找麻烦；一秒内复用足够新鲜，A股最小变动价位下
# 一秒的漂移影响不到「买几手」这个粒度。
REF_PRICE_CACHE_TTL = 3.0
# A股 1 手 = 100 股（主板/创业板通用；科创板 688xxx 是 200，需要时自行扩展）
LOT_SIZE = 100

DEBUG = False  # True = dry-run，只打 [DEBUG] 日志不发信号（不会碰跟单器/中信证券）


# ------------------------------------------------------------
# 关于 Token 明文
# ------------------------------------------------------------
# Token 就写在上面的常量里，明文，没有环境变量也没有外部文件。
# 理由不是「懒得外置」，而是这个模块的使用方式决定的：
#   策略文件是要整份贴进聚宽云端编辑器的。云端没有可读的文件系统，
#   也读不到你本机的任何配置，只有策略文件自己带的常量能生效。
#   任何「从外部读密钥」的写法在那边都等于没写。
# 因此 set_config() 保留，但只作为**可选**的覆盖手段
# （比如同一份策略要连不同地址的桥），不是必需的。

# health() 的告警去重状态：记住上次说过的不可用原因，同一原因只说一次。
_health_state = {"last_reason": ""}


# 策略名：只收 ASCII 标识符
#
# 为什么限死 ASCII —— 策略名要进 HTTP 头，而 HTTP 头只能是 latin-1。
# 实测 `双均线` 这种名字会让 urllib 抛 UnicodeEncodeError，那个异常会被
# _zx_request 的兜底 except 接住，报成「网络异常: ...」，排查时根本想不到
# 是名字的问题，会去查网络和端口。在源头拦下，比让它在传输层炸成误导性
# 错误好。用拼音/英文当名字即可。
#
# 冒号也排除：signal_id 是 `名:代码:方向:数量:时间戳` 拼出来的，名字带冒号
# 会让服务端按冒号切分时整体错位。同理排除换行等控制字符（能拆开 HTTP 头）。
_STRATEGY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_STRATEGY_NAME_FALLBACK = "unnamed"
_strategy_name_cache = None


def _normalize_strategy_name(name):
    """策略名归一化：合法返回 (规范名, "")，不合法返回 (None, 人话原因)。

    不合法**不阻断**：阻断会让所有还没补常量的策略一单都发不出去，
    而策略名本身只做标识、不参与下单决策。降级成 unnamed 继续跑，
    把一个「标识缺失」的小问题升级成「交易停摆」不划算。
    """
    if name is None:
        return None, "未设置策略名"
    text = str(name).strip()
    if not text:
        return None, "策略名为空"
    if _STRATEGY_NAME_RE.match(text):
        return text, ""
    # 用 encode 判 ASCII 而不是 str.isascii() —— 后者是 Python 3.7 才有的，
    # 聚宽环境版本更低，照写会 AttributeError（2026-11-05 在真回测里炸过）。
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        return None, f"策略名 {text!r} 含非 ASCII 字符(HTTP 头只收 latin-1,请用英文/拼音)"
    if ":" in text:
        return None, f"策略名 {text!r} 含冒号(会打乱 signal_id 的冒号分段)"
    return None, (f"策略名 {text!r} 不合法(只允许字母数字和 _ . -,"
                  f"且须字母数字开头,长度 1-64)")


def _get_strategy_name():
    """策略名：所有出站请求都会带上它，供服务端区分是哪个策略在请求。

    来源优先级：set_strategy_name() 显式设置 → 调用栈上策略模块的
    STRATEGY_NAME 常量 → "unnamed"。

    只在**首次**查到时缓存：回测里几万次 order_* 若每次都扫 20 层栈，
    纯为拿一个不变的名字付出这个开销不值得。策略名是启动期常量，
    运行中不会变，缓存没有一致性风险。

    没设也没关系 —— 降级成 unnamed 继续发，不阻断下单。
    """
    global _strategy_name_cache
    if _strategy_name_cache is not None:
        return _strategy_name_cache

    raw = None
    for globals_dict, _module_name in _jq._walk_caller_frames():
        if globals_dict.get('__name__') == __name__:
            continue        # 跳过本模块自身，免得命中自己的常量
        if globals_dict.get('STRATEGY_NAME'):
            raw = globals_dict.get('STRATEGY_NAME')
            break

    name, err = _normalize_strategy_name(raw)
    if name is None:
        _jq.log.debug(f"[jq_zx] 策略名取不到({err})，本次请求标识用 {_STRATEGY_NAME_FALLBACK!r}")
        return _STRATEGY_NAME_FALLBACK
    _strategy_name_cache = name
    return name


def set_strategy_name(name):
    """显式设置策略名（覆盖策略模块里的 STRATEGY_NAME 常量）。

    给「一个模块被多个策略共用、常量不好改」的场景。正常情况直接在策略里
    写 `STRATEGY_NAME = "xxx"` 就够了，不必调这个。

    Returns:
        str: 实际生效的名字；非法输入会降级成 unnamed 并返回它。
    """
    global _strategy_name_cache
    norm, err = _normalize_strategy_name(name)
    if norm is None:
        _jq.log.error(f"[jq_zx] set_strategy_name 收到非法策略名: {err}; 降级为 unnamed")
        _strategy_name_cache = None
        return _STRATEGY_NAME_FALLBACK
    _strategy_name_cache = norm
    _jq.log.debug(f"[jq_zx] 策略名已设为 {norm!r}")
    return norm


# ============================================================
# HTTP 通用层（信号投递 + 查询）
# ============================================================

class _ZxBridgeError(Exception):
    """跟单桥传输/协议/服务端错误（非"下单失败"业务结果本身）。

    status_code: HTTP 码（网络异常时为 None），401/501/503 会被单独翻译成人话。
    body: 服务端返回的完整 JSON（业务失败时 caller 可从里面取 status/reason）。
    payload: 网络层异常的类型/消息，便于日志里区分 DNS/超时/拒绝连接。
    """

    def __init__(self, message, status_code=None, payload=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}
        self.body = body or {}


def _zx_url(path):
    """构造跟单桥完整 URL；ZX_SERVER 自动补 http:// 前缀。"""
    base = ZX_SERVER
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    return f"{base}{path}"


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0")
_direct_opener = None


def _zx_uses_loopback():
    """ZX_SERVER 是否指向本机（决定要不要绕开系统代理）。"""
    host = urllib.parse.urlsplit(_zx_url("/")).hostname or ""
    return host in _LOOPBACK_HOSTS


def _zx_open(req, timeout):
    """发请求。

    本机地址**必须绕开系统代理**：开着 Clash/Surge 之类的机器上，系统代理
    会把 http://127.0.0.1:8899 也当成外网请求转发出去，于是跟单桥收不到任何
    东西，报出来的却是 404 / 网络异常 —— 排查时特别容易误判成"桥没启动"。
    urllib 默认读环境里的代理设置，这里对回环地址显式用空 ProxyHandler。
    """
    global _direct_opener
    if _zx_uses_loopback():
        if _direct_opener is None:
            _direct_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
        return _direct_opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _zx_headers():
    """按当前 ZX_TOKEN 动态构造请求头（便于测试改 Token）。

    **所有出站请求都从这里取头**，所以策略名只在这一处注入就覆盖了全部接口
    （信号、健康检查、版本、跟单状态、资金、持仓/委托/成交）。将来加新接口
    也自动带上，不会漏。

    飞书那条链路不走这里 —— 它是发到 open.feishu.cn 的，不该把券商侧的策略名
    带出去。
    """
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Authorization": "Bearer " + ZX_TOKEN,
        "X-Strategy-Name": _get_strategy_name(),
    }


def _gen_request_id() -> str:
    """生成 8 字符 request_id(短 uuid 十六进制),用于串联同一调用的多条 log。"""
    return uuid.uuid4().hex[:8]


def _zx_request(method, path, *, payload=None, timeout=None, request_id=None,
                allow_not_ok=False):
    """调跟单桥 HTTP 接口（JSON）。

    Args:
        allow_not_ok: True 时把 `ok=false` 的响应当**正常回包**返回,不抛异常。
            投信号必须打开 —— 服务端即使拒收也多半回 HTTP 200,把理由放在 body 里。
            对信号而言「回包到了」就是送达成功,body 里 ok 是什么值由服务端决定,
            模块不据此判成败。查询接口保持默认(ok=false 一律当错误)。

    Returns:
        dict: 响应 JSON

    Raises:
        _ZxBridgeError: 网络异常 / 4xx-5xx / 响应非 JSON / ok=false（且未放行）
    """
    rid = request_id or '-'
    url = _zx_url(path)
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=_zx_headers(), method=method)
    try:
        with _zx_open(req, timeout or QUERY_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        try:
            body = json.loads(raw.decode("utf-8")) or {}
        except Exception:
            body = {}
        detail = str((body or {}).get("error") or "") or raw.decode("utf-8", "replace")[:120]
        if e.code == 401:
            msg = "HTTP 401 unauthorized: ZX_TOKEN 与跟单器配置 http_api_token 不一致"
        elif e.code == 501:
            msg = f"HTTP 501 未实现: {detail or '信用账户该动作在桥侧尚未实现'}"
        elif e.code == 503:
            msg = f"跟单桥暂时不可用(503): {detail or '中信证券客户端未就绪/未停在交易面板'}"
        else:
            msg = f"HTTP {e.code}: {detail or 'no body'}"
        _jq.log.error(f"[ZX] ✗ {method} {path} request_id={rid} {msg}")
        raise _ZxBridgeError(
            msg, status_code=e.code, body=body if isinstance(body, dict) else {})
    except Exception as e:
        _jq.log.error(f"[ZX] ✗ network fail {method} {path} request_id={rid} err={e}")
        raise _ZxBridgeError(f"网络异常: {e}", payload={"type": type(e).__name__, "message": str(e)})

    try:
        body = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception as e:
        _jq.log.error(f"[ZX] ✗ json parse fail {method} {path} request_id={rid} err={e}")
        raise _ZxBridgeError(f"响应解析失败: {e}")

    if not isinstance(body, dict):
        return {}
    if body.get("ok") is False and not allow_not_ok:
        raise _ZxBridgeError(
            str(body.get("error") or body.get("reason") or "服务端返回 ok=false"), body=body)
    return body


# ============================================================
# 代码格式转换（聚宽 / 中信证券）
# ============================================================

def _zx_exchange(code):
    """6 位裸码 → 交易所后缀 'SH' / 'SZ' / 'BJ'。

    规则(和中信证券界面习惯一致,不查行情表):
      920 开头    → BJ(北交所新代码段)
      6/9/5 开头  → SH(沪市主板/科创板/沪基金/沪B)
      4/8 开头    → BJ(北交所)
      其余(0/1/2/3) → SZ(深市主板/创业板/深基金/深B)
    """
    c = str(code or "").strip().upper()
    # 920 必须排在 9 前面判断，否则北交所新代码段会被认成沪市 B 股。
    if c.startswith("920"):
        return "BJ"
    if c.startswith(("6", "9", "5")):
        return "SH"
    if c.startswith(("4", "8")):
        return "BJ"
    return "SZ"


# 交易所后缀的中信写法 → 聚宽写法。北交所两边不一样(BJ / BJSE)，
# 集中放这里，别在函数里各写一份映射。
_EXCH_TO_JQ = {"SH": "XSHG", "SZ": "XSHE", "BJ": "BJSE"}


def _zx_to_jq(code):
    """中信证券代码（600519 / 600519.SH / 000001）→ 聚宽代码（600519.XSHG / 000001.XSHE）。

    无法识别的返回 ""（调用方跳过,不猜）。

    北交所的中信后缀是 `BJ`，聚宽那边是 `BJSE` —— 两边**不一样**，
    必须转换，否则产出的代码在聚宽侧不存在，对账时只能整个跳过北交所。
    """
    c = str(code or "").strip().upper()
    if not c:
        return ""
    if "." in c:
        base, _, suffix = c.partition(".")
        if not base.isdigit():
            return ""
        suffix_map = {"SH": "XSHG", "SZ": "XSHE", "BJ": "BJSE",
                      "XSHG": "XSHG", "XSHE": "XSHE", "BJSE": "BJSE"}
        return f"{base}.{suffix_map.get(suffix, suffix)}"
    if not c.isdigit():
        return ""
    exch = _zx_exchange(c)
    return f"{c}.{_EXCH_TO_JQ.get(exch, 'XSHE')}"


def _jq_to_zx(code):
    """聚宽代码（600519.XSHG）→ 中信证券风格（600519.SH）；裸码按规则补后缀。"""
    c = str(code or "").strip().upper()
    if not c:
        return ""
    if "." in c:
        base, _, suffix = c.partition(".")
        suffix_map = {"XSHG": "SH", "XSHE": "SZ", "BJSE": "BJ"}
        return f"{base}.{suffix_map.get(suffix, suffix)}"
    if not c.isdigit():
        return c
    return f"{c}.{_zx_exchange(c)}"


def _zx_bare_code(code):
    """任意格式 → 6 位裸码（中信证券客户端的填单格只认裸码）。"""
    return str(code or "").strip().upper().split(".")[0]


# ============================================================
# 结果构造 / 信号投递
# ============================================================

def _make_result(success, order_id, message):
    """构造 {success, order_id, message} 结果。

    `success` 只有一个含义：**这条信号有没有送到服务端**。
    送不到 = 本地参数不合法 / 连不上 / 回包解析不了，这几种模块自己知道。

    送到之后服务端怎么处理它（下没下单、记没记账、为什么没下），模块不知道
    也不去猜 —— 它只把服务端回的原话记进 message，不加解释、不改口径。

    Args:
        success: 是否成功送达服务端
        order_id: signal_id，便于到服务端台账里 grep
        message: 送达时=服务端回的原话；未送达时=模块自己给的原因
    """
    return {"success": success, "order_id": order_id, "message": message}


# 中文买卖方向 → 协议值。只在这里翻译一次，_post_signal 只认 buy/sell。
_ACTION_ALIASES = {"买入": "buy", "卖出": "sell"}


# `extra` 不许覆盖的字段：这些决定了「买什么、多少、哪个方向、什么价」。
# 让调用方补字段（股票名、自定义标记）是合理的，改写买卖方向不是。
_SIGNAL_RESERVED_FIELDS = frozenset({
    "security", "code",
    "action", "direction",
    "amount_diff", "amount",
    "price", "current_price",
    "signal_id",
    # strategy_name 也锁死：它是服务端区分「哪个策略在请求」的依据，
    # 允许 extra 覆盖就会出现 payload 写 A、signal_id 里写 B 的自相矛盾。
    "strategy_name",
})


def _coerce_amount(amount):
    """股数归一化成正整数；不合法返回 (None, 人话原因)。

    这里的每一条都是在挡**静默发错单**，不是洁癖：

    - `None`/`"abc"`/`""`：`int()` 会直接抛 TypeError/ValueError。本模块对外
      承诺「失败返回 success=False」，抛异常会把策略的 handle_bar 整个打断，
      当天剩下的逻辑一条都不跑。所以必须在这里拦成返回值。
    - **负数**：绝不能取绝对值了事。`("buy", -100)` 若把负号吃掉就会变成
      「买入 100 股」—— 想卖反成买。方向只由 action 决定，数量只表大小；
      符号有歧义就让调用方改，绝不替他猜。
    - 超出 i64：Rust 侧 `as_i64()` 读不出来会 `unwrap_or(0)`，桥报「数量为0或缺失」
      被过滤，真实原因（数量太大）在对面完全看不出来。
    """
    if amount is None:
        return None, "信号缺少数量"
    if isinstance(amount, bool):
        return None, f"数量不合法: {amount!r}(布尔值不是股数)"
    # int 走精确路径：先 float 再取整会丢精度，2**63-1 会变成 2**63 而被误判超范围。
    if isinstance(amount, int):
        num = amount
    else:
        try:
            n = float(amount)
        except (TypeError, ValueError):
            return None, f"数量不合法: {amount!r}(无法解析成数字)"
        if n != n:  # NaN
            return None, f"数量不合法: {amount!r}(NaN)"
        if n != int(n):
            return None, f"数量不合法: {amount!r}(必须是整数股)"
        num = int(n)
    if num < 0:
        return None, (
            f"数量不合法: {amount!r}(必须是正数；"
            f"买卖方向由 action 决定,不要用负数数量表达卖出)"
        )
    if num == 0:
        return None, "数量为0,不发送"
    if num > 2**63 - 1:
        return None, f"数量不合法: {amount!r}(超出范围,桥侧会读成0)"
    return num, ""


def _coerce_price(price, *, allow_zero=True):
    """信号价归一化；不合法返回 (None, 人话原因)。

    **无价不是错误，是无价单。** 聚宽的 order_* 本来就不要求带价 —— 策略不传价
    时那是一笔市价/对手价委托，券商侧怎么报由服务端决定。本模块的职责只是把
    「策略到底想下什么」如实转过去，不是替它判断能不能下。所以 `<=0` / `None`
    一律放行，原样带上 0，让服务端去处理。

    早先这里对 `<=0` 直接拒发并回一句「必须有明确价格，不能替用户猜」：那是把
    服务端的一个实现限制抄到了本地，代价是**清仓这类根本不需要价格的信号被误杀**
    —— 目标持仓归零时卖多少股由持仓决定，价格只影响委托价，凭它拒单等于凭一个
    跟本单无关的条件拒单。2026-11-06 早上 512690 那条就是这么丢的。

    仍然要拦的只有「算错了」这一类，它们才真的不该发出去：

    - **NaN / Inf**：`json.dumps` 会把 NaN 写成裸的 `NaN`，那不是合法 JSON，
      Rust 的 serde_json 直接拒收，回 `HTTP 400: JSON 解析失败: NaN` ——
      调用方看到的是「解析失败」，根本猜不到是自己的价格算出了 NaN。
    - 非数字 / 布尔：同样不是「没给价」，是给了一个没法当价用的东西。

    allow_zero=False 留给调用方显式要求「这次必须有价」的场合；默认不设这道闸。
    """
    if price is None:
        if allow_zero:
            return 0.0, ""
        return None, "调用方要求必须带价，但信号里没有价格"
    if isinstance(price, bool):
        return None, f"价格不合法: {price!r}(布尔值不是价格)"
    try:
        p = float(price)
    except (TypeError, ValueError):
        return None, f"价格不合法: {price!r}(无法解析成数字)"
    if p != p:
        return None, f"价格不合法: {price!r}(NaN,算出NaN通常是上游数据缺失或除零)"
    if p in (float("inf"), float("-inf")):
        return None, f"价格不合法: {price!r}(无穷大)"
    if p <= 0:
        if allow_zero:
            return 0.0, ""
        return None, "调用方要求必须带价，但信号里的价格是 0"
    return p, ""


def _post_signal(security, action, amount, price, *, request_id=None,
                 extra=None, allow_zero_price=True):
    """把一条信号 POST 到跟单器 /signal，返回 {success, order_id, message}。

    Args:
        security: 聚宽代码（000001.XSHE）或裸码
        action: "buy" / "sell"
        amount: 股数（**正整数**；负数不当卖出，见 _coerce_amount）
        price: 信号价。**不传/传 0 表示这是一笔无价（市价）委托**，原样发给服务端，
            由服务端决定怎么报；本模块不做「必须有价」的本地拦截（见 _coerce_price）。
        extra: 额外字段，并入请求体
        allow_zero_price: 是否允许无价。默认 True —— 与 trade_mode 无关：回测、
            模拟、实盘都可能是无价委托，判据不该是「在哪个环境跑」。

    Returns:
        dict: {success, order_id, message} —— **参数不合法也是返回**，
            不抛异常。抛异常会打断调用方的 handle_bar，而一条信号发不出去
            不该让整个策略停摆。success 只表示「送达服务端」，message 里是
            服务端回的原话。

    Raises:
        _ZxBridgeError: 传输层失败（caller 决定是否告警）
    """
    rid = request_id or '-'
    act = str(action or "").strip().lower()
    if act not in ("buy", "sell"):
        return _make_result(False, None, f"不支持的动作: {action!r}(只支持 buy/sell)")

    amt, amt_err = _coerce_amount(amount)
    if amt is None:
        return _make_result(False, None, amt_err)
    px, px_err = _coerce_price(price, allow_zero=allow_zero_price)
    if px is None:
        return _make_result(False, None, px_err)

    code = _zx_bare_code(security)
    # 代码为空/非数字：桥侧 signal_to_order 会回 status=filtered（「代码不合法」），
    # 但那之前解锁客户端、切页签这些动作已经白跑一遍。本地拦下来更省事，
    # 也给得出「你到底传了什么」这么具体的上下文。
    if not code or not code.isdigit():
        return _make_result(False, None, f"证券代码不合法: {security!r}(需要 6 位数字或聚宽代码)")

    strategy_name = _get_strategy_name()
    ts = _jq._get_timestamp()
    signal_id = f"{strategy_name}:{code}:{act}:{amt}:{int(time.time() * 1000)}"

    payload = {
        "msg_version": "1.0",
        "signal_id": signal_id,
        "strategy_name": strategy_name,
        "security": str(security or code),
        "action": act,
        "current_price": px,
        "amount_diff": amt,
        "trade_value": round(px * amt, 2),
        "xdsj": ts,
        "current_time": time.time(),
    }
    if extra:
        # extra 只能补字段，不能覆盖上面这些决定「买什么、买多少、什么方向」的字段。
        clash = sorted(set(extra) & _SIGNAL_RESERVED_FIELDS)
        if clash:
            _jq.log.warning(
                f"[ZX信号] request_id={rid} extra 里的 {clash} 与信号关键字段重名，"
                f"已忽略(这些字段必须由本模块决定)"
            )
        payload.update({k: v for k, v in extra.items() if k not in _SIGNAL_RESERVED_FIELDS})

    _jq.log.debug(
        f"[ZX信号] request_id={rid} {code} {act} "
        f"{amt}股 {_fmt_price(px)} signal_id={signal_id}"
    )
    # 路径里不带账户：走哪个账户由服务端按策略名查它的白名单决定。
    body = _zx_request("POST", "/signal", payload=payload,
                       timeout=SIGNAL_TIMEOUT, request_id=rid, allow_not_ok=True)

    # 回包内容原样转述，不做任何解读。
    #
    # 这里曾经有一张 status → (成功与否 / 人话 / 有没有真下单) 的对照表，会把
    # `recorded_not_placed` 翻成「跟单闸门关着，没点开始跟单」。那是**替服务端
    # 解释原因**：模块只知道对方说没下单，不知道为什么。2026-11-05 一次本地测试
    # 用假服务器回了同样的字段，飞书上就凭空出现了「闸门关着」这个结论。
    #
    # 现在只做一件事：把服务端回的 status / reason 原样写进日志和通知。
    # 是不是失败、要不要重发、单子到底出去没出去 —— 都是服务端的地盘。
    status = str(body.get("status") or "")
    reason = str(body.get("reason") or body.get("detail") or body.get("error") or "")
    text = f"status={status or '(空)'}"
    if reason:
        text = f"{text} reason={reason}"
    # 服务端会在回包里带上它实际用的账户。原样转述 —— 这是策略侧唯一能看见
    # 「这笔单落到哪个户」的地方，尤其是本模块不再自己指定账户之后。
    acct = str(body.get("account") or "")
    # 这条是「传输层收工」，不是给用户看的结论 —— 上层会再发一条带展示串和
    # 飞书通知的。同一件事打两行 INFO，日志里得靠对 request_id 才分得清谁是谁。
    _jq.log.debug(
        f"[ZX回包] request_id={rid} account={acct or '(服务端未回)'} {code} {act} "
        f"{amt}股 {_fmt_price(px)} signal_id={signal_id} {text}"
    )
    return _make_result(True, signal_id, text)


def send_signal(security, action, amount, price=0):
    """手工发一条信号（不经过 order_* 装饰器）。

    适用场景:策略在非 order_* 路径上自己算出了要下的单（比如按目标仓位表直接下单）。
    注意本函数**不受 trade_mode 控制**，调用即发。

    Args:
        security: 聚宽代码或裸码
        action: "buy" / "sell"（中信版没有 preheat，也没有撤单转发）
        amount: 股数（**必填**；券商委托单可以没有价格，但绝不能没有数量）
        price: 委托价，可省。不传或传 0 = 无价（市价）委托，原样转发给服务端，
            由服务端决定怎么报；本地不做「必须有价」的拦截。

    用哪个账户由服务端按策略名决定，本函数**不接受**账户参数 —— 要让某个策略
    走信用账户，去服务端把它配进白名单，别在这里传。

    Returns:
        dict: {success, order_id(signal_id), message}
    """
    rid = _gen_request_id()
    # 中文买卖方向在这里翻成 buy/sell；方向的合法性由 _post_signal 统一校验，
    # 不在这里再判一遍，省得两处规则各自漂移。
    act = _ACTION_ALIASES.get(str(action or "").strip().lower(),
                              str(action or "").strip().lower())
    if DEBUG:
        _jq.log.debug(
            f"[DEBUG] request_id={rid} 跳过发送: {security} {act} {amount}股 @{price}")
        return _make_result(True, None, "DEBUG 模式未发送")
    try:
        return _post_signal(security, act, amount, price, request_id=rid)
    except _ZxBridgeError as e:
        return _make_result(False, None, str(e))
    except Exception as e:
        # 兜底：本函数对外承诺「失败返回 success=False」，任何漏网的异常
        # （参数类型怪、被 monkeypatch 的依赖抛错…）都不能打断调用方的 handle_bar。
        # 参数校验已在 _coerce_amount / _coerce_price 里做，这里是最后一道网。
        _jq.log.error(
            f"[ZX信号] request_id={rid} 发送时抛异常 {type(e).__name__}: {e} "
            f"({security} {act} {amount}股 @{price})"
        )
        return _make_result(False, None, f"发送异常: {type(e).__name__}: {e}")


def health():
    """健康检查（GET /health，免鉴权）。True=桥能干活，不代表此刻有信号可下。

    判的是**内核能不能干活**，不是「端口通不通」：窗口没了、解锁失败、
    上次界面操作失败后还没恢复，都回 False —— 哪怕进程活着、/signal 也收得到。
    没做过任何界面操作时桥回 unknown 且 ok=true，按「不知道 ≠ 坏了」放行。
    同时校验 service 名，用来挡住连到同花顺版桥（8765）这种串台。

    只回 bool 是为了让 `if not health(): 告警` 这种写法不用改；
    False 的具体原因会打进日志（按原因去重，同一原因只说一次）。
    要结构化的原因用 health_detail()。
    """
    detail = health_detail()
    if detail["ok"]:
        if _health_state["last_reason"]:
            _jq.log.info(f"[ZX] 跟单桥已恢复({_health_state['last_reason']} → 正常)")
            _health_state["last_reason"] = ""
        return True

    # 同样的原因只说一次。
    # health() 常被放在每轮 handle_bar 里做前置检查，桥要是降级十分钟，
    # 每轮一条 warning 就是几百条重复日志，把真正有用的信息冲掉；
    # 但完全不说，调用方只拿到 False，连「权限被关了」和「Token 不对」都分不清。
    # 所以按原因文本去重：变了才说，没变降到 debug（留痕又不吵）。
    reason = detail["reason"]
    if reason != _health_state["last_reason"]:
        _health_state["last_reason"] = reason
        if reason:
            _jq.log.warning(f"[ZX] 跟单桥不可用: {reason}")
    elif reason:
        _jq.log.debug(f"[ZX] 跟单桥仍不可用: {reason}")
    return False


def health_detail():
    """健康检查的完整结果，包含「为什么不行」。

    health() 只回 True/False，排查时不够用：桥在 /health 里带着
    `state` / `last_ok_op` / `ok_secs_ago` / `last_error` / `error_secs_ago` /
    `busy_count`，其中 `last_error` 是唯一能直接照做的信息 ——
    「解锁失败：辅助功能权限被系统关掉了」和「Token 不一致」都表现为
    health() 返回 False，但处理方式完全相反，光看 False 只能瞎猜。

    Returns:
        dict: {
            ok: bool                 —— 桥能不能干活
            reason: str              —— 不可用的原因（能干活时为空串）
            reachable: bool          —— 端口通不通（区分「连不上」和「连上了但降级」）
            state, last_ok_op, last_error, ok_secs_ago, error_secs_ago, busy_count
        }
    """
    out = {"ok": False, "reason": "", "reachable": False,
           "state": None, "last_ok_op": None, "last_error": None,
           "ok_secs_ago": None, "error_secs_ago": None, "busy_count": None}
    try:
        # allow_not_ok=True 是必须的：桥降级时回的是 **HTTP 200 + ok=false**
        # （「我现在不能干活」是个正常应答，不是传输故障）。默认行为会把它当
        # 错误抛掉，于是 last_error 里那句能直接照做的原因就跟着丢了 ——
        # 调用方只看到 False，不知道是权限被关了还是 Token 不对。
        body = _zx_request("GET", "/health", timeout=3, allow_not_ok=True)
    except _ZxBridgeError as e:
        out["reason"] = f"连不上跟单桥({ZX_SERVER}): {e}"
        return out
    out["reachable"] = True
    for key in ("state", "last_ok_op", "last_error", "ok_secs_ago",
                "error_secs_ago", "busy_count"):
        out[key] = body.get(key)

    service = body.get("service")
    if service != "citics-order-http":
        # 端口填错时很容易连到同花顺版（8765），两边都可能回 ok=true
        out["reason"] = (f"连到了别的桥(service={service!r})，"
                         f"本模块要的是 citics-order-http，检查 ZX_SERVER={ZX_SERVER}")
        return out

    out["ok"] = bool(body.get("ok"))
    if not out["ok"]:
        bridge_err = body.get("last_error") or ""
        state = body.get("state") or "unknown"
        if bridge_err:
            busy = body.get("busy_count")
            extra = f"，当前排队 {busy} 个" if busy else ""
            out["reason"] = f"跟单桥降级(state={state}): {bridge_err}{extra}"
        else:
            out["reason"] = f"跟单桥降级(state={state})，桥没给出原因"
    return out


def version():
    """跟单器版本信息（GET /version，免鉴权）。读不到返回 None。

    返回值里 `commit` + `up_to_date` 能回答「现在跑的是不是最新编出来的二进制」——
    这个信息在鉴权出问题时也拿得到（桥刻意把 /version 做成免鉴权），
    所以排查「明明改了代码行为却没变」时先看它。
    """
    try:
        body = _zx_request("GET", "/version", timeout=5)
    except _ZxBridgeError as e:
        _jq.log.error(f"[ZX] version 失败: {e}")
        return None
    return {
        "commit": body.get("commit"),
        "build_time": body.get("build_time"),
        "up_to_date": bool(body.get("up_to_date")),
        "pid": body.get("pid"),
        "status": body.get("status"),
    }


def set_config(server=None, token=None,
                  feishu_app_id=None, feishu_app_secret=None, feishu_receive_id=None):
    """运行期改配置，返回实际生效的值（密钥打码）。

    常量不在 `__all__` 里，策略里写 `ZX_TOKEN = "..."` 只是建了个同名变量，
    模块读的仍是旧值，所以要改配置必须走这个函数，在 process_initialize 里调：

        set_config(token="...", server="http://你的地址:8899")

    聚宽云端的 "127.0.0.1" 是聚宽那台机器，收不到本机信号；跨网络访问时
    server 要填能到达跟单器的地址，且 HTTP 是明文，务必换掉默认 Token。
    """
    g = globals()
    if server is not None:
        g["ZX_SERVER"] = str(server).rstrip("/")
    if token is not None:
        g["ZX_TOKEN"] = str(token)
    if feishu_app_id is not None:
        g["FEISHU_APP_ID"] = str(feishu_app_id)
    if feishu_app_secret is not None:
        g["FEISHU_APP_SECRET"] = str(feishu_app_secret)
    if feishu_receive_id is not None:
        g["FEISHU_RECEIVE_ID"] = str(feishu_receive_id)

    def mask(v):
        s = str(v or "")
        return (s[:4] + "…" + s[-2:]) if len(s) > 8 else ("**" if s else "")

    applied = {
        "server": g["ZX_SERVER"],
        "token": mask(g["ZX_TOKEN"]),
        "feishu_app_id": g["FEISHU_APP_ID"],
        "feishu_app_secret": mask(g["FEISHU_APP_SECRET"]),
        "feishu_receive_id": g["FEISHU_RECEIVE_ID"],
    }
    _jq.log.info(f"[ZX] 配置已更新: server={applied['server']} token={applied['token'] or '(空)'}")
    return applied


def follow_status():
    """把「问一下跟单状态」这个请求转给服务端（GET /follow_status）。

    模块只负责转发和把回包字段搬出来，**不解释这些字段对下单意味着什么** ——
    那是服务端的规则，会变，也不该由本模块替它写成文案。

    Returns:
        dict: {running, count, skipped, addr, detail}；桥不可达返回 None
    """
    try:
        body = _zx_request("GET", "/follow_status", timeout=QUERY_TIMEOUT)
    except _ZxBridgeError as e:
        _jq.log.error(f"[ZX] follow_status 失败: {e}")
        return None
    return {
        "running": bool(body.get("follow_running")),
        "count": body.get("follow_count"),
        "skipped": body.get("follow_skipped"),
        "addr": body.get("follow_addr"),
        "detail": body.get("detail"),
    }


# ============================================================
# 查询结果归一化（中信证券界面表格 → 结构化 dict）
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


def _row_code(row):
    """表格行 → 6 位裸码；取不到返回 ""（该行会被跳过并告警）。

    三张表的表头叫法不同，列名候选集放一处，别再各写一遍。
    """
    return _zx_bare_code(_pick(row, "证券代码", "股票代码", "代码", default="") or "")


def _normalize_position_row(row):
    """持仓表一行 → {stock_code, code, volume, can_use_volume, ...}。

    列名按中信客户端实测表头：证券代码 / 股份余额(或股票余额) / 可用余额 /
    成本价 / 当前价 / 最新市值。stock_code 用中信风格（600519.SH），
    与 jqtool_qmt 的 stock_code 语义对齐，对账时统一转聚宽代码再比。
    """
    code = _row_code(row)
    if not code:
        return None
    return {
        "stock_code": _jq_to_zx(code),
        "code": code,
        "volume": _as_int(_pick(row, "股份余额", "股票余额", "证券数量", "持股数量", "数量")),
        "can_use_volume": _as_int(_pick(row, "可用余额", "可用股份", "可用数量", "可卖数量", "可用")),
        "cost_price": _as_float(_pick(row, "成本价", "参考持股成本价", "当前成本", "成本价格")),
        "price": _as_float(_pick(row, "当前价", "最新价", "市价", "现价")),
        "market_value": _as_float(_pick(row, "最新市值", "证券市值", "市值", "参考市值")),
    }


def _normalize_order_row(row):
    """委托表一行 → {stock_code, order_id, status, direction, price, volume, ...}。

    列名兼容普通区（委托编号/委托价格/买卖标志/委托数量）和信用区
    （申请编号/成交价格/委托状态/委托类型），两套表结构不一样但语义一一对应。
    """
    code = _row_code(row)
    if not code:
        return None
    return {
        "stock_code": _jq_to_zx(code),
        "code": code,
        "order_id": str(_pick(row, "委托编号", "申请编号", "合同编号", "委托序号", default="") or ""),
        "direction": str(_pick(row, "买卖标志", "操作", "买卖方向", "委托类别", default="") or ""),
        "status": str(_pick(row, "委托状态", "委托类型", "备注", "状态", "处理结果", default="") or ""),
        "price": _as_float(_pick(row, "委托价格", "成交价格", "委托价", "价格")),
        "volume": _as_int(_pick(row, "委托数量", "委托量")),
        "traded_volume": _as_int(_pick(row, "成交数量", "已成交数量", "今买成交数量")),
        "cancelled_volume": _as_int(_pick(row, "已撤数量", "撤单数量", "撤销数量")),
        "time": str(_pick(row, "委托时间", "时间", default="") or ""),
        "date": str(_pick(row, "委托日期", "日期", default="") or ""),
    }


def _normalize_deal_row(row):
    """成交表一行 → {stock_code, trade_id, direction, price, volume, amount, ...}"""
    code = _row_code(row)
    if not code:
        return None
    return {
        "stock_code": _jq_to_zx(code),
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


def _check_rows_complete(body, what):
    """核对「界面声称的条数」和「实际拿到的行数」，不一致就报警。

    桥会回三个数：`total`（本次解析出的行数）、`screen_total`（界面自己说的
    「共N条」，OCR 读不到时为 None）、`rows`。**`total` 恒等于 `len(rows)`，
    所以它俩比是永远相等的，发现不了漏读** —— 真正能暴露问题的是
    `screen_total != len(rows)`。

    不靠 `detail` 那句中文：机器不会解析中文。漏读若只写在提示语里，
    函数照样返回 9 行、看着完整，调用方不知道少了 3 行 ——
    按持仓算目标仓位的策略会把「已持有」当「没持有」，重复买入。

    `screen_total` 缺失（None）表示界面没显示总数，这次**无法校验**，
    不报警 —— 那不代表数据有问题，只代表校验不了。

    只报警、不改变返回值：`get_positions()` 该返回 list 还是返回 list。
    少给几条数据比抛异常打断整个 handle_bar 要好，但必须留下痕迹。
    """
    rows = _rows_of(body)
    screen_total = body.get("screen_total")
    if screen_total is None:
        _jq.log.debug(f"[ZX] {what}: 界面未显示总数，无法校验是否读全（拿到 {len(rows)} 行）")
        return rows
    try:
        expect = int(screen_total)
    except (TypeError, ValueError):
        return rows
    if expect != len(rows):
        _jq.log.warning(
            f"[ZX] {what} 读漏了: 界面显示共{expect}条, 实际只解析出{len(rows)}条"
            f"(OCR 可能漏读行; 用到这份数据前请人工核对)"
        )
    return rows


def _normalize_rows(body, normalize, what):
    """把桥返回的行批量归一化，并盯住两个「静默丢数据」的口子。

    两个口子都在这一层，桥完全不知情：

    1. **界面条数对不上**：桥的 `screen_total` 说共 12 条，只解析出 9 行。
       桥会在 `detail` 里写一句中文，但机器读不到 —— 这里用 `screen_total`
       这个字段来判，而不是去解析那句话。

    2. **归一化失败的行**：某行取不到证券代码（OCR 把「证券代码」认成别的字，
       或这一行本来就残缺），`normalize` 返回 None。这里必须留痕：
       悄悄跳过会让调用方拿到一个看着完整的 list，按持仓算目标仓位的策略
       会把「已持有」当「没持有」，重复买入。

    只报警、不抛异常：盘中打断 handle_bar 比少给几条数据更糟。但必须留痕。
    """
    rows = _check_rows_complete(body, what)
    out = []
    skipped = 0
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            skipped += 1
            continue
        item = normalize(row)
        if item is None:
            skipped += 1
            # 把这一行的前几个字段打出来，事后能反查是哪种 OCR 错误
            brief = ", ".join(f"{k}={v!r}" for k, v in list(row.items())[:3])
            _jq.log.warning(
                f"[ZX] {what} 第{idx + 1}行取不到证券代码,已跳过(该行前几列: {brief})"
            )
            continue
        out.append(item)
    if skipped and out:
        _jq.log.warning(
            f"[ZX] {what}: 桥给了 {len(rows)} 行, 只成功解析出 {len(out)} 行, 跳过 {skipped} 行"
        )
    return out


# ============================================================
# 中信证券查询（模块级）
# ============================================================

def query_account():
    """资金明细 → {cash, available_money, m_dAvailable, m_dBalance}（字段名对齐 QMT 版）。

    中信版的 /account 返回的不是一个 dict,而是资金表的行：
        [{"字段": "可用资金", "值": "91700.00"}, {"字段": "总资产", "值": "148458.38"}, ...]
    「可用资金」当 cash,「总资产」当 balance。

    读的是哪个账户由服务端按策略名决定，回包里的 `account` 字段会告诉你是哪个。
    读不到返回 None（客户端没开/不在交易面板/无辅助功能权限时 → 503）。
    """
    algo = "query_account"
    try:
        body = _zx_request("GET", "/account", timeout=QUERY_TIMEOUT)
    except _ZxBridgeError as e:
        _jq.log.error(f"[ZX] query_account 失败: {e}")
        return None
    acct = str(body.get("account") or "")

    funds = {}
    for row in _rows_of(body):
        if not isinstance(row, dict):
            continue
        key = str(_pick(row, "字段", "字段名", "名称", default="") or "").strip()
        val = _pick(row, "值", "数值", "值域")
        if key and val is not None:
            funds[key] = val
    if not funds:
        _jq.log.error(f"[ZX] query_account({acct or '?'}) 响应里没有资金字段: {str(body)[:120]}")
        return None

    cash_key = next((k for k in ("可用资金", "可用金额", "可用余额", "资金可用金额") if k in funds), None)
    balance_key = next((k for k in ("总资产", "资产总值", "总市值", "资金余额") if k in funds), None)
    # 字段缺失时 _as_float 会给 0，而 0 元可用资金会让策略以为「没钱了」并跳过买入。
    # 这和「读漏行」是同一类问题：数据没到手，却返回了一个看着正常的数字。
    if cash_key is None:
        _jq.log.warning(
            f"[ZX] query_account({acct or '?'}) 没读到「可用资金」字段, cash 将返回 0"
            f"(读到的字段: {list(funds) or '无'})"
        )
    if balance_key is None:
        _jq.log.warning(
            f"[ZX] query_account({acct or '?'}) 没读到「总资产」字段, balance 将返回 0"
            f"(读到的字段: {list(funds) or '无'})"
        )
    cash = _as_float(funds.get(cash_key)) if cash_key else 0.0
    balance = _as_float(funds.get(balance_key)) if balance_key else 0.0
    return {
        "account": acct,
        "cash": cash,
        "available_money": cash,
        "m_dAvailable": cash,
        "m_dBalance": balance,
        "raw": funds,
    }


def _query_table(kind, normalize):
    """取一张界面表格并归一化；读不到返回 None。

    持仓/委托/成交三个入口除了「取哪张表、怎么整理行」之外完全一样，
    统一走这里，省掉三份逐字重复的取数+报错样板。

    读哪个账户由服务端按策略名决定；回包里的 `account` 字段说明实际读的是哪个。
    """
    algo = f"query_{kind}"
    try:
        body = _zx_request("GET", f"/{kind}", timeout=QUERY_TIMEOUT)
    except _ZxBridgeError as e:
        _jq.log.error(f"[ZX] {algo} 失败: {e}")
        return None
    acct = str(body.get("account") or "")
    return _normalize_rows(body, normalize, f"{algo}({acct or '?'})")


def query_positions():
    """持仓表 → list[{stock_code, code, volume, can_use_volume, ...}]；读不到返回 None。"""
    return _query_table("positions", _normalize_position_row)


def query_position(security):
    """查单只持仓（全量拉取后按裸码过滤）。"""
    code = _zx_bare_code(security)
    positions = query_positions()
    if positions is None:
        return None
    for p in positions:
        if p.get("code") == code:
            return p
    return None


def query_orders():
    """委托表 → list[dict]；读不到返回 None。

    普通区和信用区的委托表**列名不一样**：普通区有「委托价格」，
    信用区换成「成交价格」「委托状态」「申请编号」。归一化时这些列名都认 ——
    这也意味着同一份代码在两种账户下都能读，不用先知道读的是哪个户。
    """
    return _query_table("orders", _normalize_order_row)


def query_deals():
    """成交表 → list[dict]；读不到返回 None。"""
    return _query_table("deals", _normalize_deal_row)


def _strip_injected_price(args):
    """检测并剥离 ensure_price 追加到末尾的 price 参数"""
    if len(args) >= 3 and isinstance(args[-1], (int, float)):
        price = float(args[-1])
        return args[:-1], price
    return args, 0


# 各 order_* 前两个形参的名字。用于把「关键字调用」补成位置参数，
# 见 _positionalize 的说明。
_ORDER_ARG_NAMES = {
    "order": ("security", "amount"),
    "order_shares": ("security", "amount"),
    "order_value": ("security", "value"),
    "order_target": ("security", "amount"),
    "order_target_value": ("security", "value"),
    # 按比例下单的两个接口：第二个参数是占总资产的比例（0.1 = 一成），
    # 同样要换成股数才能发给券商，见 _percent_to_shares。
    "order_percent": ("security", "percent"),
    "order_target_percent": ("security", "percent"),
}


def _positionalize(name, args, kwargs):
    """把关键字形式的调用补成位置参数，返回 (args, kwargs)。

    转发逻辑按位置取「买什么、买多少」，而聚宽同样允许
    `order_value(security="000001.XSHE", value=10000)` 这种按名字传参的写法。
    关键字传进来时位置参数是空的 → 数量读成 0 → 判定「数量为 0」直接跳过，
    **订单在聚宽那边照常记了，信号一笔都没发出去，而且不报错**。

    只补「前面位置参数都已填满」的那一格：缺了代码却把数量补到第一格，
    会把股数当成证券代码发出去，比不补更糟。
    """
    names = _ORDER_ARG_NAMES.get(name)
    if not names:
        return args, kwargs
    args, kwargs = list(args), dict(kwargs)
    for idx, pname in enumerate(names):
        if len(args) > idx:
            continue
        if pname not in kwargs:
            break
        args.append(kwargs.pop(pname))
    return tuple(args), kwargs


def _resolve_actual_price(args, kwargs, security):
    """从 order_* 的 args/kwargs 解析**委托价**；0 表示策略没给价（市价委托）。

    优先级: style.limit_price > 位置参数末尾注入的价格。
    0 不是错误，也不用补 —— 无价委托原样转发，怎么报由服务端决定。
    按金额/比例下单还需要一个价来换算股数，那是另一件事，见 `_resolve_ref_price`。
    """
    real_args, injected_price = _strip_injected_price(args)
    style = kwargs.get('style')
    if not style and len(real_args) >= 3 and hasattr(real_args[2], 'limit_price'):
        style = real_args[2]
    if style is not None and hasattr(style, 'limit_price') and style.limit_price > 0:
        return style.limit_price
    return injected_price if injected_price > 0 else 0


def _target_value_to_shares(value, actual_price):
    """目标市值（元）→ 目标股数（整手向下取整）；算不出返回 None。

    聚宽里这两个函数只差一个词，含义差一个量级：order_target 的第二个参数是
    **目标股数**，order_target_value 的是**目标市值（元）**。混用会让仓位按
    价格倍数放大，等于直接把钱砸进去。

    向下取整：换算难免带零头，向上取整会因资金不足被券商拒单，
    向下最多差不到一手。返回 None 表示没有限价、算不出来，调用方应跳过转发。

    返回 0 有两种含义，必须分开：`value <= 0` 是用户要清仓；
    `0 < value < 一手市值` 是一手都买不起，不能当清仓去卖光持仓。
    """
    value = float(value)
    if value <= 0:
        return 0
    if actual_price <= 0:
        return None
    return (int(value / actual_price) // LOT_SIZE) * LOT_SIZE


def _portfolio_total_value():
    """策略账户总资产；拿不到返回 0。

    只有按比例下单需要它：`order_percent(security, 0.1)` 的意思是「拿总资产的
    一成交给这只票」，不知道总资产就换算不出金额、更换算不出股数。
    """
    ctx = _jq._resolve_runtime_context() or _jq._find_context_from_stack()
    if ctx is None:
        return 0.0
    try:
        tv = float(getattr(ctx.portfolio, 'total_value', 0) or 0)
    except Exception:
        return 0.0
    if tv != tv or tv in (float("inf"), float("-inf")) or tv <= 0:
        return 0.0
    return tv


def _percent_to_shares(percent, price):
    """占总资产的比例 + 价格 → 股数（整手向下取整）；算不出返回 None。

    对应 order_percent：聚宽按**当前总资产**的百分之几下单，正数买入、负数卖出。
    券商侧只认股数，所以这里必须把金额算出来再换成股数。
    """
    if price <= 0:
        return None
    total = _portfolio_total_value()
    if total <= 0:
        return None
    money = total * abs(float(percent))
    return (int(money / price) // LOT_SIZE) * LOT_SIZE


def _target_percent_to_shares(percent, price):
    """目标仓位比例 + 价格 → 目标股数（整手向下取整）；算不出返回 None。

    对应 order_target_percent。`percent == 0` 是清仓意图，直接回 0、**不经过价格**；
    `percent < 0` 是目标空头，A 股融券不在这条链路上，返回 None 由调用方跳过
    —— 悄悄当 0 处理会变成「想开空仓，结果把多头全卖了」，方向反了。
    """
    pct = float(percent)
    if pct == 0:
        return 0
    if pct < 0:
        return None
    if price <= 0:
        return None
    total = _portfolio_total_value()
    if total <= 0:
        return None
    return (int(total * pct / price) // LOT_SIZE) * LOT_SIZE


def _fill_price(result):
    """从聚宽原版 order_* 的返回值取成交均价；取不到返回 0。

    **只在「金额 → 股数」的换算里用，绝不拿它当委托价。** 策略没给价时那是
    一笔市价委托，替它填个价发出去等于改了它的意思。

    回测里的 order_* 通常不带价（只有显式 LimitOrderStyle 才有），可
    order_value / order_target_value 的参数是**金额**，不除以价格根本不知道
    要下多少股 —— 这时用聚宽自己算出的成交均价做参考，是在还原参数语义，
    不是猜价。它只决定买多少股，不决定报什么价。
    模拟交易里 result 是异步委托，price 可能是 0，那就返回 0 由调用方决定。
    """
    price = getattr(result, 'price', None)
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 0.0
    if p != p or p in (float('inf'), float('-inf')) or p <= 0:
        return 0.0
    return p


def _jq_current_price(security):
    """聚宽行情现价（`get_current_data()[code].last_price`）；拿不到返回 0。

    `get_current_data` 只在策略运行时存在，且**必须从策略 globals 里取**：
    本模块被 import 进策略文件，直接 `from jqdata import get_current_data` 在
    聚宽云端能过，但本地测试/研究环境会炸，而这条路径只是「换算股数」的参考，
    不该成为模块的硬依赖。取不到就当没有，让后面的档位接手。

    返回值可能为 0（停牌、集合竞价前、数据还没来），一律当「取不到」。
    """
    fn = _jq._find_from_stack('get_current_data')
    if fn is None:
        # 聚宽把 get_current_data 注入到策略模块的 **builtins** 里，不一定是
        # 模块 globals。只查 globals 会漏掉最常见的那种情况。
        fn = _find_from_builtins('get_current_data')
    if fn is None:
        return 0.0
    # get_current_data 只认聚宽代码（600519.XSHG），裸码查不到，先补后缀。
    jq_code = security if "." in str(security or "") else _zx_to_jq(security)
    try:
        data = fn()
        item = data[jq_code]
        for attr in ("last_price", "current_price"):
            p = getattr(item, attr, None)
            if p:
                p = float(p)
                if p == p and p not in (float("inf"), float("-inf")) and p > 0:
                    return p
    except Exception as e:
        _jq.log.debug(f"[ZX取价] 聚宽行情取价失败 {security}: {type(e).__name__}: {e}")
    return 0.0


_ref_price_cache = {}


def _bridge_position_price(security):
    """跟单桥持仓表里这只票的当前价；关闭或读不到返回 0。

    这是最后一道兜底，代价是切页签读表（约一秒，会瞬时借走前台），
    所以由 ZX_REF_PRICE_FROM_BRIDGE 控制，默认不开。
    按 REF_PRICE_CACHE_TTL 缓存，避免同一根 bar 里分批建仓连读好几次。
    """
    if not ZX_REF_PRICE_FROM_BRIDGE:
        return 0.0
    code = _zx_bare_code(security)
    now = time.time()
    hit = _ref_price_cache.get(code)
    if hit and now - hit[0] <= REF_PRICE_CACHE_TTL:
        return hit[1]
    price = 0.0
    try:
        row = query_position(security)
        if row:
            p = float(row.get("price") or 0)
            if p == p and p not in (float("inf"), float("-inf")) and p > 0:
                price = p
    except Exception as e:
        _jq.log.debug(f"[ZX取价] 桥持仓价读取失败 {code}: {type(e).__name__}: {e}")
    _ref_price_cache[code] = (now, price)
    return price


def _resolve_ref_price(security, limit_price, result):
    """算出「把金额换成股数」用的参考价，返回 (price, 来源说明)。

    **这个价只用于换算股数，绝不作为委托价发给服务端。** 委托价要么是策略
    显式给的限价，要么就是空（= 市价委托，由券商按对手价报）。

    为什么必须分开：中信证券的委托单只认「价格 + 数量」，价格可以省、数量
    绝不能省，所以按金额下单（order_value / order_target_value / order_percent）
    在本地就必须把股数算出来。算股数要用价，可这跟「报什么价」是两件事 ——
    早先把两者混成一个变量，结果是为了算股数补出来的价被当委托价发了出去，
    等于替策略改了价。

    取价优先级（从最权威到最兜底）：
      1. 策略给的限价     —— 策略自己认定的价，语义上最该用它换算
      2. 聚宽成交均价     —— 聚宽自己算的，只在回测立即成交时有值
      3. 聚宽行情现价     —— 模拟/实盘的主要来源，本地免费
      4. 桥持仓表当前价   —— 前三档都拿不到时的兜底，要读客户端，默认关闭

    全拿不到就返回 (0, 原因)，调用方跳过这一单并说明原因 ——
    数量算不出来，硬发一个猜的数量比不发危险得多。
    """
    if limit_price and limit_price > 0:
        return float(limit_price), "策略限价"

    p = _fill_price(result)
    if p > 0:
        return p, "聚宽成交均价"

    p = _jq_current_price(security)
    if p > 0:
        return p, "聚宽行情现价"

    p = _bridge_position_price(security)
    if p > 0:
        return p, "桥持仓现价"

    tried = "限价/成交均价/行情现价"
    if not ZX_REF_PRICE_FROM_BRIDGE:
        tried += "（桥持仓价未启用）"
    else:
        tried += "/桥持仓现价"
    return 0.0, f"这四个价源都没拿到（{tried}）"


def _current_position_amount(security):
    """当前持仓股数；拿不到返回 0。

    先看已缓存的 context 再看调用栈：两条路取到的是同一个 context，但缓存那条
    不依赖「此刻栈里正好有 context」这个巧合，策略把 order_* 包在辅助函数里调用
    时也能读到持仓。
    """
    if not security:
        return 0
    ctx = _jq._resolve_runtime_context() or _jq._find_context_from_stack()
    if not ctx:
        return 0
    try:
        pos = ctx.portfolio.positions.get(security)
    except Exception:
        return 0
    return int(getattr(pos, 'total_amount', 0) or 0) if pos else 0


_skip_state = {"last": "", "count": 0}


def _log_skip(request_id, msg):
    """跳过不转发时的说明。

    live 下**同一种原因连续出现只说一次，攒够 20 次补一条汇总**：
    一个算不出数量的价源问题会让每一根 bar 都跳一次，逐条 info 刷屏之后
    真正有用的那行就被冲掉了。原因变了立刻再说 —— 变的那个才是新信息。

    test 模式照旧逐条 info：回测里跳过一条信号正是测试最需要看见的东西。
    """
    if _jq._default_ctx.trade_mode == "test":
        _jq.log.info(f"[ZX跳过] request_id={request_id} {msg}")
        return
    # 去重键取「哪只票 + 哪个下单函数」，不取整句 —— 整句里带着每次都不一样的
    # 金额，拿它当键等于每条都算新原因，去重形同虚设。
    prefix = " ".join(msg.split()[:2])
    if prefix != _skip_state["last"]:
        _skip_state["last"] = prefix
        _skip_state["count"] = 1
        _jq.log.info(f"[ZX跳过] request_id={request_id} {msg}")
        return
    _skip_state["count"] += 1
    if _skip_state["count"] % 20 == 0:
        _jq.log.info(f"[ZX跳过] 同一原因已连续跳过 {_skip_state['count']} 次: {msg}")
    else:
        _jq.log.debug(f"[ZX跳过] request_id={request_id} {msg}")


def _adjust_buy_to_cash(security, amount, actual_price):
    """buy 时按中信证券可用资金调股数（默认关闭,见 ZX_BUY_CASH_PRECHECK）。

    逻辑:
      - 开关关闭 / amount<=0 / price<=0 → 原样返回 (amount, False)
      - 查不到账户（界面没开等）→ 不动 (amount, False)，让客户端自己拒单
      - affordable = int(cash × (1-buffer) / price)，向下整手化

    读资金和发信号走同一个账户 —— 都由服务端按策略名决定，所以这里不会出现
    「拿普通户的现金去限制信用户买入」那种算错。

    Returns:
        (adjusted_amount, was_adjusted)
    """
    if not ZX_BUY_CASH_PRECHECK:
        return amount, False
    if amount <= 0 or actual_price <= 0:
        return amount, False
    asset = query_account()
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

def _dispatch_to_zx(security, action, amount, actual_price, *, request_id=None):
    """把一笔买卖转成信号发给跟单器，返回 {success, order_id, message}。

    用哪个账户由服务端按策略名决定，这里不指定。

    - DEBUG=True: 只写一行日志，不真发，返回 None
    """
    if DEBUG:
        _jq.log.debug(
            f"[DEBUG] request_id={request_id or '-'} {security} {action} {amount}股 "
            f"{_fmt_price(actual_price)} (跳过)"
        )
        return None
    # 不在这里 abs(int(amount))：数量校验统一交给 _post_signal 的 _coerce_amount，
    # 那里会把负数/None/超范围都拦成 success=False。此处再 abs 一次，
    # 既重复、又会在 amount 是 None 时直接抛 TypeError 跳出装饰器。
    result = _post_signal(security, action, amount, actual_price,
                          request_id=request_id)
    # 口径必须跟着 result 走：失败也打「已推送」的话，这行日志与真实结果
    # 正好相反，事后按日志排查会得出反向结论。
    if result.get("success"):
        _jq.log.debug(
            f"[已推送] request_id={request_id or '-'} {security} {action} {amount}股 "
            f"{_fmt_price(actual_price)} status={result.get('message')}"
        )
    else:
        _jq.log.debug(
            f"[未推送] request_id={request_id or '-'} {security} {action} {amount}股 "
            f"{_fmt_price(actual_price)} 原因={result.get('message')}"
        )
    return result


def _fmt_price(actual_price):
    """价格在消息里的写法。

    `@0` 会被读成「报 0 元」，而 0 在本模块里的真实含义是**策略没给价**——
    两者排查方向完全不同：前者要去查价格算错，后者要去看无价单怎么报。
    所以这里不打印裸 0。
    """
    try:
        p = float(actual_price)
    except (TypeError, ValueError):
        return "未指定价格"
    if p != p or p in (float("inf"), float("-inf")) or p <= 0:
        return "未指定价格(市价)"
    return f"@{p}"


def _format_zx_failure_message(security, action, display, actual_price, reason,
                               max_len=180, where="本地拦截,未发出"):
    """构造失败消息，聚宽 send_message 200 字符硬上限，留 20 字符缓冲。

    `where` 说明**这条信号死在哪一步**，是这行文案里最要紧的信息：
      - 本地拦截,未发出   —— 参数就过不去，服务端根本没收到，去查策略侧
      - 已发出,服务端拒绝 —— 收到了但没下，去查跟单器台账和界面状态
      - 网络异常          —— 连都没连上，去查进程、端口、Token
    三种情况的排查动作完全不同，混成一句「失败」等于把排查线索扔掉。
    """
    prefix = (f"中信证券信号失败: {security} {action} {display} "
              f"{_fmt_price(actual_price)}\n{where}\n原因: ")
    available = max_len - len(prefix) - 3
    if available > 0 and len(reason) > available:
        return prefix + reason[:available] + "..."
    return prefix + reason


def _format_zx_success_message(security, action, display, actual_price, signal_id,
                               max_len=180, server_reply=""):
    """构造送达通知：只说「发出去了」，服务端怎么处理原样附上。

    措辞刻意用「已送达」而不是「已受理」/「未下单」——
    送达是模块唯一能确定的事。服务端之后做了什么，模块没资格替它说。
    """
    msg = (f"中信证券信号已送达: {security} {action} {display} "
           f"{_fmt_price(actual_price)}\nsignal: {signal_id}")
    if server_reply:
        msg = f"{msg}\n{server_reply}"
    if len(msg) > max_len:
        return msg[:max_len - 3] + "..."
    return msg


def _notify_zx_order_failure(security, action, display, actual_price, reason, *,
                            request_id=None, where="本地拦截,未发出"):
    """信号失败: log.error + send_feishu（直发,不走 send_message,避免通道自身失败漏告）。

    `where` 会原样出现在飞书消息里，见 _format_zx_failure_message 的说明。
    """
    _jq.log.error(f"[ZX信号失败] request_id={request_id or '-'} {security} {action} "
              f"{display} {_fmt_price(actual_price)} {where} 原因: {reason}")
    _jq.send_feishu(_format_zx_failure_message(security, action, display, actual_price,
                                           reason, where=where))


def _notify_zx_order_success(security, action, display, actual_price, signal_id, *,
                             request_id=None, server_reply=""):
    """信号送达: log.info + send_feishu。

    不再按服务端状态分级 —— 送达就是送达，一个级别、一条口径。
    """
    _jq.log.info(f"[ZX信号已送达] request_id={request_id or '-'} {security} {action} {display} "
             f"{_fmt_price(actual_price)} signal={signal_id} {server_reply}")
    _jq.send_feishu(_format_zx_success_message(security, action, display, actual_price, signal_id,
                                           server_reply=server_reply))


# ============================================================
# push_order 装饰器
# ============================================================

def push_order(func):
    """包装下单函数：先调用聚宽原版，再按函数名分支追加信号转发。

    覆盖 8 种 order_* 签名（按 func.__name__ 分支）。**共同的硬约束**：
    券商委托单只认「价格 + 数量」，价格可省、**数量绝不能省**。所以凡是参数
    给的是「钱」或「比例」的接口，都必须先在本地换成股数才能发出去。

    - 'order' / 'order_shares': args[1] 是正负股数,正数买/负数卖（不用换算）
    - 'order_value':        args[1] 是元,股数 = abs(value) / 换算价
    - 'order_percent':      args[1] 是占总资产的比例,股数 = 总资产 × |比例| / 换算价
    - 'order_target':       args[1] 是目标股数,按当前持仓差额计算实际买卖量
    - 'order_target_value': args[1] 是**目标市值（元）**,先 ÷ 换算价再整手化换成目标
                            股数,再按当前持仓差额计算（见 `_target_value_to_shares`）
    - 'order_target_percent': args[1] 是目标占比,同样先换目标股数再算差额；
                            **0 是清仓、负数直接跳过**（A股现货没有对应动作,
                            当 0 处理会把多头清掉,方向反了）
    - 'cancel_order':       桥侧 /cancel 支持按委托编号精确撤,但本模块尚未接入 → 只打日志

    「换算价」不是委托价,只是把金额/比例换成股数的参考,取自
    `_resolve_ref_price`（限价 > 成交均价 > 行情现价 > 桥持仓价）。
    委托价始终是策略给的那个价,没给就是空（市价委托）,绝不拿换算价顶替。

    仅 enable_trade_mode("test") 或 live+sim_trade 会安装本装饰器，两者转发路径
    完全一致 —— **都不替策略补价**。策略不传价，就是一笔无价（市价）委托，
    原样转发；价格只在一个地方被用到：把「金额」换算成「股数」，那里用聚宽的
    成交均价做参考，不改变发出去的委托价。

    Args:
        func: 聚宽原版 order_* 函数。

    用哪个账户下单不归这里管：信号里不带账户，服务端按策略名查白名单决定。
    """
    if getattr(func, '_push_order_wrapped', False):
        # 已包过就原样返回，幂等 —— process_initialize 会重复调用，
        # 层层套娃会让一条信号被转发多次。
        return func

    is_value_func = func.__name__ == 'order_value'
    is_percent_func = func.__name__ == 'order_percent'
    is_target_func = func.__name__ in ('order_target', 'order_target_value',
                                       'order_target_percent')
    is_target_value_func = func.__name__ == 'order_target_value'
    is_target_percent_func = func.__name__ == 'order_target_percent'
    is_cancel_func = func.__name__ == 'cancel_order'
    # 参数是「钱」而不是「股数」的那几个：都要先换算成股数，且换算离不开价格。
    needs_share_conversion = (is_value_func or is_percent_func
                              or is_target_value_func or is_target_percent_func)

    @wraps(func)
    def wrapper(*args, **kwargs):
        # order_target* 要「目标 − 当前」的差额，必须取**原版执行之前**的持仓。
        # 回测里原版是立即成交的，执行完持仓已经等于目标，再读差额恒为 0 ——
        # 信号一条都发不出去。模拟交易里委托是异步的，持仓暂时没变，所以这个
        # 顺序问题只在回测暴露；但正确做法对两种环境都对，统一按执行前读。
        prev_amount = None
        if is_target_func:
            try:
                _pre_args, _ = _positionalize(func.__name__, args, kwargs)
                prev_amount = _current_position_amount(_pre_args[0] if _pre_args else "")
            except Exception:
                prev_amount = None

        result = func(*args, **kwargs)

        if is_cancel_func:
            # 撤单：桥侧的 /cancel 能按委托编号精确撤，但本模块还没接（先只记日志），
            # 需要撤单请调跟单器界面或直接用它的 IPC/HTTP 接口。
            request_id = _gen_request_id()
            order_arg = args[0] if args else kwargs.get("order")
            order_id = getattr(order_arg, "order_id", None)
            _jq.log.info(
                f"[ZX撤单] request_id={request_id} 已调用聚宽原版 cancel_order(order_id={order_id});"
                f"本模块未实现撤单转发,请在跟单器或客户端撤单"
            )
            return result

        try:
            request_id = _gen_request_id()
            args, kwargs = _positionalize(func.__name__, args, kwargs)
            security = args[0] if args else ""
            param = args[1] if len(args) >= 2 else 0
            actual_price = _resolve_actual_price(args, kwargs, security)

            # 委托价（actual_price）和换算参考价（ref_price）必须分开 —— 见
            # _resolve_ref_price 的说明：换算股数要用价，但那个价不许当委托价发出去。
            # 只有「按金额下单」才真的需要换算价，按股数下的单直接跳过这一步，
            # 免得白读一次行情。
            # 清仓不需要换算：目标为 0 时卖多少股由持仓决定，价格一点用没有。
            # 这种单子若还去查一次行情，等于为一个用不上的数字白花一次开销。
            cash_out_target = ((is_target_value_func or is_target_percent_func)
                               and float(param) <= 0)

            ref_price, ref_src = 0.0, ""
            if needs_share_conversion and not cash_out_target:
                ref_price, ref_src = _resolve_ref_price(security, actual_price, result)
                if ref_price > 0 and ref_src != "策略限价":
                    _jq.log.debug(
                        f"[ZX换算] request_id={request_id} {security} 用{ref_src} "
                        f"{ref_price} 换算股数(委托价仍按无价=市价发)"
                    )

            # 股数定稿后再统一生成展示串：以前每个分支各拼各的，清仓那条会拼出
            # 「0元(目标0股)」这种自相矛盾的东西 —— 参数是市值,股数却是持仓量。
            display = ""
            liquidate = False
            # 策略原始意图（金额/比例），只用于消息里给人看：
            # 「500股」告诉你要下多少，但没说清这 500 股是从「12345元」算来的。
            origin = ""

            if is_value_func:
                value = float(param)
                if ref_price > 0:
                    # 整手化：券商买入必须是 100 股整数倍，零股会被直接拒单。
                    # 向下取整 —— 向上会因资金不足被拒，向下最多差不到一手。
                    amount = (int(abs(value) / ref_price) // LOT_SIZE) * LOT_SIZE
                else:
                    _log_skip(
                        request_id,
                        f"{security} order_value {value}元: {ref_src},换算不出股数,不转发"
                    )
                    return result
                action = "buy" if value > 0 else "sell"
                origin = f"{value:g}元"
            elif is_percent_func:
                # order_percent：按总资产的百分比下单，同样只有金额没有股数。
                amount = _percent_to_shares(param, ref_price)
                if amount is None:
                    _log_skip(
                        request_id,
                        f"{security} order_percent {param}: {ref_src or '拿不到总资产'},"
                        f"换算不出股数,不转发"
                    )
                    return result
                action = "buy" if float(param) > 0 else "sell"
                origin = f"总资产的{float(param):g}"
            elif is_target_func:
                # 目标持仓：先把第二个参数归一成「目标股数」。
                # order_target 的第二个参数本来就是股数；order_target_value 的是
                # 目标市值（元），必须 ÷ 价格再整手化换过来 —— 混用会把仓位按
                # 价格倍数放大（10.5 元的票差 10 倍多），实盘就是直接把钱砸进去。
                if is_target_value_func:
                    # value <= 0 是清仓意图，_target_value_to_shares 直接回 0，
                    # **不经过价格** —— 卖多少股由持仓决定，跟价格无关。
                    target_amount = _target_value_to_shares(param, ref_price)
                    origin = f"目标{float(param):g}元"
                    if target_amount is None:
                        _log_skip(
                            request_id,
                            f"{security} order_target_value {param}元: 拿不到价格,"
                            f"换算不出目标股数,不转发"
                        )
                        return result
                    # 目标市值是正数却换算成 0 股 = 连一手都买不起，不是清仓意图。
                    # 必须在这里拦住：下面「目标 0 股 → 卖光持仓」那条是给
                    # order_target_value(x, 0) 准备的，混进来会莫名其妙砸掉全部持仓。
                    if target_amount == 0 and float(param) > 0:
                        _log_skip(
                            request_id,
                            f"{security} order_target_value {param}元 ÷ {ref_price} "
                            f"不足一手({LOT_SIZE}股),不转发"
                        )
                        return result
                elif is_target_percent_func:
                    # order_target_percent：目标是「占总资产的百分之几」。
                    # 0 是清仓（回 0，不经过价格）；负数在 A 股这条链路上没有
                    # 对应动作，宁可跳过也不能当成 0 —— 那会变成清空多头。
                    target_amount = _target_percent_to_shares(param, ref_price)
                    origin = f"目标总资产的{float(param):g}"
                    if target_amount is None:
                        reason = ("目标比例为负，A股现货只支持多头" if float(param) < 0
                                  else f"{ref_src or '拿不到总资产'},换算不出目标股数")
                        _log_skip(
                            request_id,
                            f"{security} order_target_percent {param}: {reason},不转发"
                        )
                        return result
                    if target_amount == 0 and float(param) > 0:
                        _log_skip(
                            request_id,
                            f"{security} order_target_percent {param} ÷ {ref_price} "
                            f"不足一手({LOT_SIZE}股),不转发"
                        )
                        return result
                else:
                    target_amount = abs(int(param))
                if prev_amount is None:
                    current_amount = _current_position_amount(security)
                else:
                    current_amount = prev_amount
                if target_amount == 0:
                    # 清仓：卖多少股由持仓决定，跟价格无关。价格缺不缺都不影响这里。
                    action = "sell"
                    amount = current_amount
                    liquidate = True
                elif target_amount > current_amount:
                    action = "buy"
                    amount = target_amount - current_amount
                else:
                    action = "sell"
                    amount = current_amount - target_amount
            else:
                amount = abs(param)
                action = "buy" if param > 0 else "sell"

            if amount <= 0:
                # 两种零要分开说：策略明说「下 0 股」，和「参数换算出 0 股」，
                # 排查方向完全相反 —— 前者多半是策略条件没满足，后者要去看
                # 金额是不是太小、参考价是不是离谱。混成一句「数量为0」，
                # 读的人会先去怀疑策略算错了。
                if needs_share_conversion:
                    # 用 origin（"1元"/"总资产的0.1"）而不是裸参数：裸的 1 会被
                    # 读成 1 股，正好是这条文案要排除的误解。
                    _log_skip(
                        request_id,
                        f"{security} {func.__name__} {origin or param} ÷ 换算价 "
                        f"{ref_price} 不足一手({LOT_SIZE}股),不转发"
                    )
                else:
                    _log_skip(request_id, f"{security} {action} 数量为0,不转发")
                return result

            # 股数定稿之后才拼展示串，且**只写实际要发的股数**。
            # 以前每个分支各拼各的：清仓那条把市值参数当股数拼进去，于是飞书上
            # 出现「sell 0元(目标0股)」—— 读的人既不知道要卖多少，也分不清
            # 那个 0 是金额还是股数。展示层的数字必须和真正发出去的数字同源。
            display = f"{amount}股"
            if liquidate:
                display += "(清仓)"
            elif origin:
                # 把原始参数和换算结果并排放，读的人才能核对换算对不对。
                display += f"(按{origin}换算)"

            if action == "buy" and actual_price > 0:
                adjusted_amount, was_adjusted = _adjust_buy_to_cash(
                    security, amount, actual_price)
                if adjusted_amount == 0 and amount > 0:
                    _jq.log.warning(
                        f"[ZX金额预检] request_id={request_id} {security} 可用资金不足1手"
                        f"({actual_price}),跳过本次 buy({amount}股)"
                    )
                    return result
                if was_adjusted:
                    _jq.log.info(
                        f"[ZX金额预检] request_id={request_id} {security} {action} {amount}股 → "
                        f"调整为 {adjusted_amount}股 (资金不足,整手化)"
                    )
                amount = adjusted_amount

            _jq.log.debug(
                f"[ZX最终下单] request_id={request_id} {security} {action} {amount}股 {_fmt_price(actual_price)}"
            )

            try:
                signal_result = _dispatch_to_zx(security, action, amount, actual_price,
                                                request_id=request_id)

            except _ZxBridgeError as e:
                # 传输层失败：桥的回包里已经给了人话原因，直接用，别再包一层。
                _jq.log.debug(f"[ZX网络异常] request_id={request_id} {e}")
                _notify_zx_order_failure(security, action, display, actual_price,
                                          str(e), request_id=request_id,
                                          where="网络异常,未确认送达(去查跟单器进程/端口/Token)")
                return result
            except Exception as e:
                _jq.log.debug(f"[ZX派发异常] request_id={request_id} {type(e).__name__}: {e}")
                _notify_zx_order_failure(security, action, display, actual_price,
                                          f"派发异常: {type(e).__name__}: {e}",
                                          request_id=request_id,
                                          where="本地派发异常,未确认送达")
                return result

            if signal_result is not None and not signal_result.get('success', False):
                _notify_zx_order_failure(security, action, display, actual_price,
                                          signal_result.get('message', '未知失败'),
                                          request_id=request_id)
            elif signal_result is not None and signal_result.get('success', False):
                _notify_zx_order_success(security, action, display, actual_price,
                                          signal_result.get('order_id'), request_id=request_id,
                                          server_reply=signal_result.get('message', ''))

        except ValueError as e:
            _jq.log.debug(f"[参数异常] request_id={request_id} {type(e).__name__}: {e}")
        except Exception as e:
            _jq.log.debug(f"[ZX信号解析异常] request_id={request_id} {type(e).__name__}: {e}")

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

def _warn_strategy_name_if_missing(mode):
    """转发模式下策略名没设就报一次，别等服务端收到一堆 unnamed 才发现。

    只对 test / live 报 —— off 一个请求都不发，报它是噪音。

    **不阻断**：降级成 unnamed 继续跑。策略名只做标识，不参与下单决策，
    为它拦住整条交易链路不划算。
    """
    name = _get_strategy_name()
    if name != _STRATEGY_NAME_FALLBACK:
        _jq.log.debug(f"[jq_zx] 策略名 = {name!r}（将随每个请求发给跟单器）")
        return
    _jq.log.error(
        f"[jq_zx] 策略名为空(trade_mode={mode})：所有请求都会以 "
        f"{_STRATEGY_NAME_FALLBACK!r} 发给跟单器，服务端分不出是哪个策略。"
        f"请在策略文件里加 `STRATEGY_NAME = \"拼音或英文名\"`（常量须在策略模块顶层，"
        f"非 ASCII 会被拒），或调用 set_strategy_name(...)"
    )


def _announce_to_bridge(mode, run_type=""):
    """给跟单器发一条启动通知：让策略名早一点出现在策略名单里。

    存在的理由：服务端那张策略名单是从「来过请求的策略名」统计出来的。策略
    刚启动、还没到下单时点时，它一条信号都没推过，名单里也就没有它 —— 用户
    想放行都不知道该填什么名字，只能靠猜。这条通知把「名字出现」提前到启动
    时刻，除此之外没有任何别的含义。

    **通知 ≠ 授权**：服务端只把这条请求当成一次「该策略来过」，记一笔台账。
    它不会把自己塞进白名单，白名单还是得用户手动加。否则一个策略只要肯启动
    就能给自己开权限。

    什么时候发：只在 `test` / `live` **真的生效**时发（也就是调用方那边装饰器
    装上了的时刻）。off 不发；「模拟盘里的 test」「回测里的 live」也不发 ——
    那两种情况下这个策略一个信号都不会转发，通知只会让名单里多出一个其实
    不在干活的幽灵名字。

    **绝不阻断、绝不抛异常**：通知失败最多让服务端少一条记录，而 enable_trade_mode
    是在 initialize 里被调的，抛异常会让整场策略起不来。所以这里全吞，只留日志。

    Args:
        mode: 实际生效的模式（`test` / `live`）
        run_type: 聚宽给的运行环境（`sim_trade` / `backtest` / None）
    """
    name = _get_strategy_name()
    if name == _STRATEGY_NAME_FALLBACK:
        # 服务端收到 unnamed 也分不出是谁，记下来只是在名单里多一行废名字。
        # 上面 _warn_strategy_name_if_missing 已经把该说的话说了。
        _jq.log.debug("[jq_zx] 策略名为空，跳过启动通知")
        return
    payload = {
        "mode": str(mode or ""),
        "run_type": str(run_type or ""),
        "strategy_name": name,
    }
    try:
        # 超时给 5s：这是启动期的附带动作，不该把 initialize 拖住。
        body = _zx_request("POST", "/announce", payload=payload, timeout=5,
                           request_id=_gen_request_id(), allow_not_ok=True)
    except _ZxBridgeError as e:
        _jq.log.warning(f"[jq_zx] 启动通知未送达（不影响下单）：{e}")
        return
    except Exception as e:  # 兜底：这条通知绝不能把 initialize 打断
        _jq.log.warning(f"[jq_zx] 启动通知异常（已忽略）：{type(e).__name__}: {e}")
        return
    detail = str((body or {}).get("detail") or (body or {}).get("error") or "")
    _jq.log.debug(f"[jq_zx] 已发启动通知 mode={mode} run_type={run_type or '-'} {detail}")


def _install_order_decorators():
    """从调用栈找到策略 globals，按 trade_mode 幂等包装 order_*。"""
    order_funcs = ['order', 'order_target', 'order_shares',
                   'order_target_value', 'order_value', 'cancel_order',
                   'order_percent', 'order_target_percent']

    for globals_dict, module_name in _jq._walk_caller_frames():
        if 'order' in globals_dict:
            replaced_names = []
            for name in order_funcs:
                if name in globals_dict:
                    original = globals_dict[name]
                    globals_dict[name] = push_order(original)
                    replaced_names.append(name)
            _jq.log.debug(
                f"[jq_zx] order_* 已包装(trade_mode={_jq._default_ctx.trade_mode}),"
                f"模块={module_name},替换: {replaced_names}"
            )
            break
    else:
        _jq.log.debug("[jq_zx] 未找到策略模块的 order 函数")


# ============================================================
# 公开查询入口（与 jqtool_qmt 同名对齐）
# ============================================================

def _require_ready(name):
    """四个公开查询入口共用的前置判断：没初始化、或交易模式关闭时返回 False。

    这些入口是策略侧唯一的推荐用法，所以「为什么查不了」必须说清楚，
    而不是回一个 None 让人猜。
    """
    if not _jq._default_ctx.initialized:
        _jq.log.debug(f"[ZX错误] {name} 调用前未执行 setup_quant（auto-setup 未触发？）")
        return False
    if _jq._default_ctx.trade_mode == "off":
        _jq.log.debug(f"[ZX错误] {name} 在 trade_mode=off 下不可用")
        return False
    return True


def get_asset():
    """查询中信证券账户资金（读界面「资金明细」）。

    读哪个账户由服务端按策略名决定，返回值里的 `account` 说明是哪个户。
    """
    if not _require_ready("get_asset"):
        return None
    return query_account()


def get_positions(security=None):
    """查询中信证券持仓；security 为聚宽代码或裸码，不传返回全部。

    账户同上，由服务端决定 —— 不再有 account 参数。
    """
    if not _require_ready("get_positions"):
        return None
    if security:
        return query_position(security)
    return query_positions()


def get_orders():
    """查询中信证券当日委托（读界面「当日委托」）。"""
    if not _require_ready("get_orders"):
        return None
    return query_orders()


def get_trades():
    """查询中信证券当日成交（读界面「当日成交」）。"""
    if not _require_ready("get_trades"):
        return None
    return query_deals()


# ============================================================
# 持仓对账通知（check_jq_sync / check_qmt_jq_sync 别名）
# ============================================================

# send_message 由调用方策略（`from jqdata import *` 后）通过 _find_from_stack 注入；
# 本模块不主动 import jqdata，避免触发其内嵌的 Redis 连接逻辑。

_SECTION_MAX_LEN = 150   # 单 section（"中信证券持仓：..."）超长退化为摘要


def _normalize_zx_positions(raw):
    """[{stock_code:'600519.SH', volume:n}, ...] → {jq_code: volume}。

    北交所一并纳入比对（`430047.BJ` → `430047.BJSE`）。
    跳过北交所会让它**既不算差异也不告警**，账永远不会报不一致。
    """
    out = {}
    for p in raw or []:
        if not isinstance(p, dict):
            continue
        zx_code = p.get("stock_code", "")
        if not zx_code:
            continue
        jq_code = _zx_to_jq(zx_code)
        if not jq_code:
            continue
        out[jq_code] = int(p.get("volume", 0) or 0)
    return out


def _build_diff_message(diffs):
    """diff 列表拼成多行分组通知；单 section 超长退化为 `...等N只` 摘要。

    格式（仅在有差异时输出）：
        警告：中信证券持仓与JQ不一致
        中信证券持仓：600519.XSHG、000001.XSHE（共2只）
        JQ持仓：301236.XSHE
    """
    if not diffs:
        return ""

    zx_only = [d['code'] for d in diffs if d['side'] == 'zx_only']
    jq_only = [d['code'] for d in diffs if d['side'] == 'jq_only']
    title = '警告：中信证券持仓与JQ不一致'

    def section(label, codes):
        if not codes:
            return None
        body = '、'.join(codes)
        full_section = f"{label}：{body}（共{len(codes)}只）"
        if len(full_section) <= _SECTION_MAX_LEN:
            return full_section
        return f"{label}：...等{len(codes)}只"

    sections = [s for s in (section('中信证券持仓', zx_only), section('JQ持仓', jq_only)) if s]
    return '\n'.join([title] + sections)


def check_jq_sync():
    """对比 JQ 与中信证券持仓股票集合，集合不一致时通过 send_message + send_feishu 双通道通知。

    从 _default_ctx.context（setup_quant / _resolve_runtime_context 缓存）取 context，
    **不接 context 参数**；为 None 时直接返回错误报告。

    只比对持仓股票代码（set 比对），不比对数量 —— 数量差异属正常调仓副作用。
    支持所有 run_params.type：回测场景下 JQ portfolio 是模拟持仓、中信证券是真实账户，
    两者天然不一致，调用方可借此核对回测 vs 实盘的偏差。
    单条 ≤ 200 字符，超长截断为 `...共N只`；只检测 + 通知，**不做自动对冲**。

    读哪个账户由服务端按策略名决定 —— 和下单用的是同一个户，所以比出来的差异
    不会因为「查了另一套账户」而全是假的。

    Returns:
        dict: {'diffs': [{code, side}], 'sent': bool, 'errors': [str]}
              side: 'jq_only' / 'zx_only'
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

    raw = query_positions()
    if raw is None:
        report['errors'].append("query_positions 返回 None（跟单桥/中信证券不可达）")
        _jq.log.debug("[对账] [err] query_positions 返回 None,跟单桥或中信证券不可达")
        return report

    zx_positions = _normalize_zx_positions(raw)
    jq_keys = set(jq_positions.keys())
    zx_keys = set(zx_positions.keys())

    diffs = [{'code': c, 'side': 'jq_only'} for c in jq_keys - zx_keys]
    diffs += [{'code': c, 'side': 'zx_only'} for c in zx_keys - jq_keys]
    report['diffs'] = diffs

    if not diffs:
        _jq.log.debug(f"[对账] [ok] 持仓一致 run_type={run_type} jq={len(jq_keys)} zx={len(zx_keys)}")
        return report

    msg = _build_diff_message(diffs)
    if not _jq.send_message(msg, channel='weixin'):
        report['errors'].append("send_message 不可用或发送失败")
        _jq.log.debug("[对账] [err] send_message 不可用或发送失败,未发出")
        return report

    report['sent'] = True
    _jq.log.debug(f"[对账] [ok] 通知已发 sent=True 差异={len(diffs)} msg_len={len(msg)}")
    return report


# 同名别名：从 jqtool_qmt 迁移过来的策略改名 import 就能跑，不必改函数名
check_qmt_jq_sync = check_jq_sync


# ============================================================
# 基础库钩子（可选，没实现就走基础层默认行为）
# ============================================================

def enable_trade_mode(mode):
    """切换交易模式。语义与基础库统一：回测里 test 真转发，模拟盘里 test 降级 off。

    本桥只提供两个动作：装装饰器、生效后通知（策略名检查 + /announce）。
    模式判断本身在基础库 `_apply_trade_mode` 里，四套桥共享同一份语义。
    """
    return _jq._apply_trade_mode(
        mode,
        install_order_decorators=_install_order_decorators,
        after_apply=_after_trade_mode_applied,
    )


def _after_trade_mode_applied(mode, context):
    """模式生效 + 装饰器装好之后:策略名检查与跟单器侧 announce。

    必须排在装饰器之后 —— 装饰器装上了才说明这次模式真的生效,这条通知才代表
    「我真的会转发信号」。
    """
    run_type = getattr(getattr(context, 'run_params', None), 'type', None)
    _warn_strategy_name_if_missing(mode)
    _announce_to_bridge(mode, run_type)


def _setup_hint():
    """setup_quant 补的一句提示:信号目标地址（基础层自己打印 trade_mode）。"""
    return f"[jqtrade] 信号目标={ZX_SERVER}/signal（账户由服务端按策略名决定）"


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
