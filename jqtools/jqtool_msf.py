# -*- coding: utf-8 -*-
"""
jqmsf —— 聚宽策略侧「多策略资金容器」自定义库。

研究环境导入名固定为 ``jqmsf.py``（本地仓库文件 ``jqtools/jqtool_msf.py``）::

    from jqtool import *    # 回测必备（日志同步）
    from jqmsf import *     # 需要多策略时

平台兼容（硬约束）
------------------
聚宽研究环境/回测引擎是 **Python 3.6**，因此本文件禁止出现：

- ``from __future__ import annotations``（3.7+，3.6 直接 ``SyntaxError``）
- 海象运算符 ``:=``（3.8+）、``dataclasses``（3.7+）
- 3.9+ 内置泛型注解（``list[int]`` / ``dict[str, int]``）

注解在 3.6 下**定义时即求值**，只能引用已导入的 typing 名或内置类型，不能写前向引用字符串以外的自定义类。
（2026-09-22 踩坑：平台回测报 ``future feature annotations is not defined``，定位到本文件曾有的 ``from __future__ import annotations``）

设计目标
--------
在一个共享账户（聚宽 ``context.portfolio``）上运行多个子策略（下称「腿」）：

- 注册腿：``sid`` + 名义比例 ``ratio`` + 优先级 ``priority``
- 空闲资金池：``idle = 总资产 − Σ(各腿持仓市值)``（推导量，不记借贷账）
- 可互相借用：``usable = 自己名义 + 其他腿未花完的名义``
- 跨级抢占：``msf_preempt`` 清掉所有优先级严格更低的腿（同级不抢）
- 下单收口：``msf_buy / msf_buy_amount / msf_sell / msf_close``，成交即登记归属；
  账本口径的腿（优先级开了同级并行）由这些接口自动记账/销账，策略只发信号
- 持仓查询：``msf_ask``（该不该跑 + 持仓代码）、``msf_position`` / ``msf_positions``
  （按腿配置返回持仓内容：账本口径含账本记录），策略不直接读 ``context.portfolio.positions``
- 归属唯一事实来源：``_ctx.owner[security] = sid``（不再靠代码前缀猜）
- 收益归因：``msf_record`` 按归属拆到各腿
- 状态自愈：配置持久化到 ``g``，进程重启/reload 后 ``msf_rebind`` 完整重建

生命周期（务必按此接线）
------------------------
1. ``initialize(context)``：``msf_init(context, strategies=[(sid, ratio, priority), ...])``
2. ``process_initialize(context)``：``msf_rebind(context)``   ← 模拟盘/实盘每次进程重启必做
3. 每个 ``run_daily`` 入口：``msf_rebind(context)``
4. 买卖只走 ``msf_buy / msf_buy_amount / msf_sell / msf_close``
5. 盘后可选：``msf_record(context)``

为什么 ``msf_rebind`` 必须能重建
-------------------------------
聚宽回测在单进程内运行，模块级状态天然跨日保留；但**模拟盘/实盘的进程重启（含策略文件被编辑后
reload）会重新 import 本库**，模块级 ``_ctx`` 随之清空，而 ``initialize`` **在整个模拟盘生命周期里
只执行一次**（官方文档：重启后不再执行 initialize），所以重启后容器必须靠自己从 ``g`` 里恢复。
因此 ``msf_init`` 把配置（纯数据）持久化到 ``g``（随策略 pickle 存活），``msf_rebind`` 发现
``_ctx`` 为空时从 ``g`` 恢复，再按真实持仓回填归属。

两个必须踩准的坑（2026-09-23 模拟盘实测）：
1. **g 的持久化槽位名不能以 ``__`` 开头** —— 聚宽序列化规则：「g 中以 ``__`` 开头的变量在
   pickle 时被忽略」。原键名 ``__msf_spec__`` 因此永远落不了盘，重启后必然恢复失败
   （症状：每根分钟 bar 刷 ``[自愈] 未找到持久化配置``，容器全程不可用）。
2. **``g`` 不是可 import 的模块** —— 它是平台注入策略 globals 的对象；本库通过调用栈向上找
   ``g``（与 ``_log`` / ``_find_order_fn`` 同款兜底），``import g`` 只作次选。

归属兜底规则 ``sid_rules``
--------------------------
进程重启后持仓仍在账户里，但归属表丢了。判定顺序：

1. 已有归属（``owner``）→ 保留
2. ``sid_resolver`` 可调用（本地测试/复杂场景）→ 用它
   ⚠ 只在**当前进程**有效：``sid_resolver`` 不进持久化（函数不可 pickle），重启后恒为 None。
   要跨重启生效的规则必须写进 ``sid_rules``。
3. ``sid_rules``，内部三段依次判：

   a. ``by_code`` 精确代码 → 腿，**优先级最高**
      ``{"512890.XSHG": "MACRO"}``；键可带后缀，也可只写纯代码（``"512890"`` 同样认得）
   b. ``by_prefix`` 前缀最长匹配 ``{"51": "BOTTOM", ...}``
   c. ``default`` 默认腿 ``"DABAN"``

4. ``default_rebuild_sid``
5. 兜底：优先级最高的腿（**打 warn**；多腿策略请显式配 3 或 4，否则可能错记归属）

**为什么 ``by_code`` 必须排在 ``by_prefix`` 之前**（2026-11-05 模拟盘事故根因）：
前缀规则只能表达「一类代码 → 一条腿」。多腿策略里若两条腿的标的**前缀完全重叠**
（典型：宏观腿和抄底腿买的都是 ETF），先判前缀就必然把其中一条腿的持仓判给另一条。
三腿版实测后果：宏观持仓被判成「抄底持仓」→ 抄底门控挡住打板、宏观避让门挡住自己，
三条腿全停；且抄底的卖出评估要求有建仓价，重建出来的假持仓没有 → 既不卖也不换的僵尸仓，
账户卡死。**回测单进程不停机不会踩到，只有模拟盘每天重启才复现。**

策略必须遵守的规则
------------------
1. 禁止绕过容器裸调 ``order_target_value`` / ``order_value`` / ``order``
2. 每个 ``run_daily`` 入口先 ``msf_rebind(context)``
3. 不要给 ``sid_resolver`` 传 lambda 后指望跨进程恢复——lambda 不可 pickle，请改用 ``sid_rules``
4. 高优先级腿抢占前，先 ``msf_close`` 低优先级持仓，并检查剩余持仓

算法来源
--------
LingQuant CapitalAllocator 多策略容器：
  - strategies_good/wufu/org_jq_wufu_guaili_fansheji_v43.py（规范）
  - v3 优化（现金夹紧 / 冲突 / 借入上限）已内联到本文件；原独立框架
    multi_strategy_framework/ 已于 2026-09-22 清理（本文件即唯一实现）

日志标签（便于 jqcli / grep）
--------------------------
``[容器] [挤占] [冲突] [买入放弃] [买入未成交] [卖出部分] [自愈] [归因] [模式]``
"""

import inspect
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

__version__ = "0.5.5"
MSF_VERSION = __version__

# 公开 API 白名单：from jqmsf import *
__all__ = [
    "msf_init",
    "msf_rebind",
    "msf_get",
    "msf_buy",
    "msf_buy_amount",
    "msf_sell",
    "msf_close",
    "msf_filled",
    "msf_fill_result",
    "msf_holdings",
    "msf_position",
    "msf_positions",
    "msf_owner",
    "msf_vbook_add",
    "msf_vbook_del",
    "msf_vbook_codes",
    "msf_vbook_has",
    "msf_vbook_meta",
    "msf_vbook_all",
    "msf_snapshot",
    "msf_record",
    "msf_register",
    "msf_enabled",
    "msf_set_enabled",
    "msf_set_ratios",
    "msf_set_sid_rules",
    "msf_audit_owner",
    "msf_sec_tradable_now",
    "msf_reserve",
    "msf_reserved",
    "msf_clear_reserve",
    "msf_holds",
    "msf_occupied",
    "msf_occupied_legs",
    "msf_same_priority",
    "msf_parallel",
    "msf_can_open",
    "msf_ask",
    "msf_close_all",
    "msf_preempt",
    "msf_last_preempt",
    "msf_next_free_sid",
    "msf_router_init",
    "msf_router_mode",
    "msf_router_request",
    "msf_router_release",
    "msf_is_mode",
    "MSF_VERSION",
]

# 模块级日志引用：策略环境由 jqdata 注入 log；本地测试可 set
log = None  # type: ignore

DEFAULT_EPS = 1e-9
# 持久化到 g 的槽位名。
# ⚠ 绝不能用 ``__`` 开头：聚宽模拟盘用 pickle 序列化 g，**以 ``__`` 开头的变量会被忽略**，
#    槽位名一旦带 ``__``，重启后读回来必然是空的（2026-09-23 事故根因）。
_G_SPEC_KEY = "msf_spec"
_G_SPEC_KEY_LEGACY = "__msf_spec__"  # 旧键名，仅作向下读取兼容


# ============================================================
# 日志
# ============================================================
def _log(level: str, msg: str) -> None:
    """打到聚宽 log（若可用），否则 print。level: info/warn/error/debug"""
    line = msg if msg.startswith("[") else f"[容器] {msg}"
    glog = log
    if glog is None:
        try:
            frame = inspect.currentframe()
            while frame is not None:
                gl = frame.f_globals.get("log")
                if gl is not None and hasattr(gl, "info"):
                    glog = gl
                    break
                frame = frame.f_back
        except Exception:
            glog = None
    try:
        if glog is not None:
            fn = getattr(glog, level, None) or getattr(glog, "info", None)
            if fn:
                fn(line)
                return
    except Exception:
        pass
    print(line)


# ============================================================
# 平台适配层：只读 context / 反射调用聚宽下单函数
# ============================================================
def _portfolio():
    c = _ctx.context
    return getattr(c, "portfolio", None) if c is not None else None


def _total_value() -> float:
    p = _portfolio()
    return float(getattr(p, "total_value", 0.0) or 0.0) if p is not None else 0.0


def _available_cash() -> float:
    p = _portfolio()
    return float(getattr(p, "available_cash", 0.0) or 0.0) if p is not None else 0.0


def _starting_cash() -> float:
    p = _portfolio()
    if p is None:
        return 0.0
    return float(getattr(p, "starting_cash", getattr(p, "total_value", 0.0)) or 0.0)


def _positions() -> Dict[Any, Any]:
    p = _portfolio()
    return dict(getattr(p, "positions", {}) or {}) if p is not None else {}


def _get_position(security: Any):
    p = _portfolio()
    if p is None:
        return None
    return getattr(p, "positions", {}).get(security)


def _amount_of(pos: Any) -> float:
    return float(getattr(pos, "total_amount", 0.0) or 0.0) if pos is not None else 0.0


def _pos_value(security: Any) -> float:
    pos = _get_position(security)
    return float(getattr(pos, "value", 0.0) or 0.0) if pos is not None else 0.0


def _pos_amount(security: Any) -> float:
    return _amount_of(_get_position(security))


def _pos_closeable(security: Any) -> float:
    pos = _get_position(security)
    return float(getattr(pos, "closeable_amount", 0.0) or 0.0) if pos is not None else 0.0


def _find_order_fn(name: str):
    """聚宽把下单函数注入策略 globals；按调用栈向上找，找不到再退回 jqdata。"""
    try:
        frame = inspect.currentframe()
        while frame is not None:
            fn = frame.f_globals.get(name)
            if callable(fn):
                return fn
            frame = frame.f_back
    except Exception:
        pass
    # 只在 jqdata 已被 import 时走它（聚宽环境里它本来就在 sys.modules）。
    # 不能用 `from jqdata import __dict__`：本地回测没有 jqdata 或不打算用它，
    # 这句会触发一次真实导入，而 jqdata 导入过程要连聚宽 Redis
    # （be.mmszxc.xin:61767 / 124.71.193.108:60020），连不上就卡二十秒。
    # 2026-11-30 实测：1410 个交易日的回测被这条兜底拖到每笔交易卡一次超时。
    _jq = sys.modules.get("jqdata")
    if _jq is None:
        return None
    fn = getattr(_jq, name, None)
    return fn if callable(fn) else None


def _find_platform_fn(name: str):
    """按调用栈向上找平台注入的函数（get_current_data / attribute_history 等）。

    与 ``_find_order_fn`` 同款兜底思路：聚宽把这些函数注入策略 globals，
    不在模块里，所以只能沿栈向上取。
    """
    try:
        frame = inspect.currentframe()
        while frame is not None:
            fn = frame.f_globals.get(name)
            if callable(fn):
                return fn
            frame = frame.f_back
    except Exception:
        pass
    # 只在 jqdata 已被 import 时走它（聚宽环境里它本来就在 sys.modules）。
    # 不能用 `from jqdata import __dict__`：本地回测没有 jqdata 或不打算用它，
    # 这句会触发一次真实导入，而 jqdata 导入过程要连聚宽 Redis
    # （be.mmszxc.xin:61767 / 124.71.193.108:60020），连不上就卡二十秒。
    # 2026-11-30 实测：1410 个交易日的回测被这条兜底拖到每笔交易卡一次超时。
    _jq = sys.modules.get("jqdata")
    if _jq is None:
        return None
    fn = getattr(_jq, name, None)
    return fn if callable(fn) else None


def _bar_date_of(t):
    """分钟 bar 的索引 → date；索引可能是 Timestamp 也可能是字符串。"""
    d = getattr(t, "date", None)
    if callable(d):
        try:
            return d()
        except Exception:
            return None
    try:
        import datetime as _d
        return _d.datetime.strptime(str(t)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _call_order(name: str, security: Any, value: float, style: Any = None):
    fn = _find_order_fn(name)
    if fn is None:
        _log("error", f"[容器] {name} 不可用，无法下单 {security}")
        return None
    return fn(security, value, style) if style is not None else fn(security, value)


def _order_target_value(security: Any, value: float, style: Any = None):
    """目标市值下单（策略侧默认收口原语）。测试可整体替换本函数。"""
    return _call_order("order_target_value", security, value, style)


def _order_value(security: Any, amount: float, style: Any = None):
    """增量金额下单（每只固定金额的多持仓腿用）。测试可整体替换本函数。"""
    return _call_order("order_value", security, amount, style)


def _order_filled(order) -> float:
    if order is None:
        return 0.0
    return float(getattr(order, "filled", 0) or 0)


def _order_price(order) -> float:
    """订单成交均价；取不到或有单无价时返回 0。"""
    if order is None:
        return 0.0
    try:
        return float(getattr(order, "price", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _reset_proceeds_if_new_day() -> None:
    """跨日清零当天卖出回款（T+0 回款只在当天用于买入夹紧）。"""
    day = _today_str()
    if not day:
        return
    if _ctx.proceeds_day != day:
        _ctx.proceeds_day = day
        _ctx.sell_proceeds = {}


# ============================================================
# 运行时状态（模块级单例；聚宽策略每进程单线程，无需锁）
# ============================================================
class _MsfContext:
    """容器状态：``accounts``/``owner`` 是运行时真相，其余是配置。"""

    def __init__(self):
        self.context = None
        # --- 配置（msf_init 写入，可持久化到 g）---
        self.allow_shared = False
        self.default_rebuild_sid = None
        self.sid_rules = None                # {"by_code": {..}, "by_prefix": {..}, "default": sid}（纯数据，可 pickle）
        # --- 配置（不持久化）---
        self.sid_resolver: Optional[Callable[[Any], Optional[str]]] = None
        # --- 模式路由 ---
        self.router_mode = None
        self.router_default = None
        self.router_priority: Dict[str, int] = {}
        # --- 运行时 ---
        self.accounts: Dict[str, Dict[str, Any]] = {}  # sid -> {ratio,priority,enabled,...,holdings}
        self.owner: Dict[Any, str] = {}                # security -> sid（唯一事实来源）
        self.reserves: Dict[str, Dict[str, Any]] = {}   # sid -> {"payload":…, "date":…}（腿的待执行信号）
        # 虚拟账本：腿自己的「已下单」记录，与真实持仓解耦。
        # sid -> code -> {"buy_date": "YYYYMMDD", "buy_price": float}
        # 用途：两条腿按总资产各算各的信号与金额时，真实资金谁先成交谁占，
        # 但「我这条腿有没有这只票」必须各记各的，否则后下单的腿永远看不到自己的仓。
        self.vbook: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # 同级并行的优先级值（组属性，一个优先级值一份开关，不在腿上各带一份）
        self.parallel_groups: List[int] = []
        # 抢占失效标记：被高优先级腿清过仓的腿，当天不再执行。
        # sid -> {"date": "YYYYMMDD", "by": 抢占方 sid, "reason": str}
        # 按天自动失效（读时比日期），不写清理任务；随配置一起持久化 ——
        # 模拟盘每天重启，标记丢了，被抢的腿当天会重新跑起来。
        self.detain: Dict[str, Dict[str, Any]] = {}
        # 占用腿：**全局唯一的资金占用身份**，与「某条腿有没有持仓」是两回事。
        # {"sid": str, "priority": int, "date": "YYYYMMDD"}
        # 规则（2026-12-04 用户口径 + 2026-12-08 修正）：
        #   1) 某腿买入成交后它成为占用腿，容器记下来；
        #   2) 之后优先级更低的腿看到占用腿就直接跳过；
        #   3) 同级腿（并行组）触发后只发自己的交易请求，**不改变占用腿**；
        #   4) 只有两种事件能解除占用：被更高优先级抢占、该腿自己清空。
        #      **不允许按时间清除** —— 高优先级腿只要还持有仓位，低优先级腿就永远
        #      进不来，哪怕它只剩 100 股（用户 2026-12-08：这是优先级关系的定义）。
        # 为什么必须有它：旧判据只问「这条腿非空吗」，890 元的残余持仓会把
        # 优先级更低的整条腿挡住两天（2021-06-09/06-10 实测），而资金明明闲置着。
        # 2026-12-04 曾用「跨日即失效」来对付那个残留，结果把真持仓跨日也清了
        # （2026-12-08 模拟盘 561980 隔夜持仓不挡宏观，弱势期上午宏观建仓）——
        # 现已删除该分支。
        self.occupier: Optional[Dict[str, Any]] = None
        # 本 bar 卖出回款：同一 bar 内「先卖后买」时，引擎的 available_cash
        # 未必已经反映卖出所得（2026-11-28 实测：2021-11-01 宏观调仓换出 159949
        # 后买第二个标的，available_cash 只剩 1547.80，40% 仓位被迫变成现金，
        # 一直闲置到下次调仓）。这里把当天卖出的成交金额记下来，买入夹紧时补上。
        self.sell_proceeds: Dict[str, float] = {}
        self.proceeds_day = ""
        # 最近一次抢占的强平明细：victim_sid -> [{
        #   "security","filled","price","amount","remaining","ok","vbook_only",
        #   "by": 抢占方 sid, "reason": str, "date": "YYYYMMDD"}]
        # 用途：策略侧在 msf_buy 之后读出来补写 [交易] 卖出行 —— 抢占发生在容器
        # 内部，策略原本完全看不到，导致 trades.json 里「只买不卖」。
        # 只在读取（msf_last_preempt）时清空，容器自己不做任何清理。
        self.last_preempt: Dict[str, List[Dict[str, Any]]] = {}
        self.initialized = False

    def reset_config(self):
        """清空全部配置与运行时状态（等价于"全新进程重新 import 本库"）。"""
        self.__init__()


_ctx = _MsfContext()

# 本地/测试环境没有聚宽 g，用这个 dict 顶替（模拟 g 的跨进程存活）
_SPEC_FALLBACK: Dict[str, Any] = {}

# 策略环境里找到的 g（聚宽注入策略 globals，不是可 import 的模块）；进程内缓存
_G_CACHE = None  # type: Any

# 「策略环境取不到 g」告警只报一次，避免刷屏
_G_MISSING_WARNED = False

# 「持久化配置缺失导致容器不可用」告警只报一次（every_bar 每分钟都会触发 msf_rebind）
_NO_SPEC_WARNED = False


def _g_obj():
    """策略环境的 g（聚宽注入）；本地/测试返回 None。

    取用顺序：
    1. 进程内缓存
    2. **沿调用栈向上找**策略 globals 里的 ``g``（策略函数 → msf_* → 本函数，一定能碰到）
    3. ``import g``（研究环境偶有可用的情形，作次选）

    注意 ``g`` 是平台注入策略命名空间的对象，**不是模块**，所以 ``import g`` 不能作为唯一路径。
    """
    global _G_CACHE
    if _G_CACHE is not None:
        return _G_CACHE
    try:
        frame = inspect.currentframe()
        frame = frame.f_back if frame is not None else None
        while frame is not None:
            cand = frame.f_globals.get("g")
            if cand is not None and not inspect.ismodule(cand):
                _G_CACHE = cand
                return _G_CACHE
            frame = frame.f_back
    except Exception:
        pass
    try:
        import g as _g  # type: ignore
        if not inspect.ismodule(_g):
            _G_CACHE = _g
            return _G_CACHE
    except Exception:
        pass
    return None


# ============================================================
# 资金算法（纯函数，对齐 CapitalAllocator）
# ============================================================
def _acc(sid: str) -> Optional[Dict[str, Any]]:
    return _ctx.accounts.get(str(sid))


def _used_of(sid: str) -> float:
    acc = _acc(sid)
    if not acc:
        return 0.0
    return sum(_pos_value(s) for s in list(acc.get("holdings") or []))


def _nominal(sid: str, total: Optional[float] = None) -> float:
    acc = _acc(sid)
    if not acc:
        return 0.0
    t = _total_value() if total is None else float(total)
    return t * float(acc.get("ratio", 0.0))


def _idle_pool(total: Optional[float] = None) -> float:
    t = _total_value() if total is None else float(total)
    used_all = sum(_used_of(s) for s in _ctx.accounts)
    return max(0.0, t - used_all)


def _usable(sid: str) -> float:
    """该腿当前可作为「目标市值」使用的额度。

    两种口径，注册时按腿用 ``quota_mode`` 选：

    - ``'full'``（默认）：该腿独立按总资产满仓，额度 = 总资产 − 自己已用。
      多条腿都选 full 时各自都有满仓额度，真实资金谁先成交谁占，
      不做份额切分 —— 超出部分由引擎的现金校验自然拒单。
    - ``'share'``：按注册的 ``ratio`` 切分，额度 = 总资产 × ratio − 自己已用。

    给了 ``max_exposure_ratio`` 则再夹一次（该腿持仓市值 ≤ 总资产 × 该值）。
    """
    sid = str(sid)
    acc = _acc(sid)
    if not acc or not acc.get("enabled", True):
        return 0.0
    total = _total_value()
    used_self = _used_of(sid)
    if str(acc.get("quota_mode") or "full") == "share":
        raw = total * float(acc.get("ratio", 0.0)) - used_self
    else:
        raw = total - used_self
    max_exp = acc.get("max_exposure_ratio", None)
    if max_exp is not None:
        raw = min(raw, total * float(max_exp) - used_self)
    return max(0.0, raw)

# ============================================================
# 归属：登记 / 注销 / 兜底判定
# ============================================================
def _register_owner(security: Any, sid: str) -> None:
    acc = _ctx.accounts.get(str(sid))
    if acc is None:
        return
    hs = acc.setdefault("holdings", [])
    if security not in hs:
        hs.append(security)
    _ctx.owner[security] = str(sid)


def _unregister_owner(security: Any) -> None:
    sid = _ctx.owner.pop(security, None)
    if sid and sid in _ctx.accounts:
        hs = _ctx.accounts[sid].setdefault("holdings", [])
        if security in hs:
            hs.remove(security)


def _fallback_default_sid() -> Optional[str]:
    """最后兜底：优先级最高（同优先级取 ratio 大者）。"""
    if not _ctx.accounts:
        return None
    return max(
        _ctx.accounts.items(),
        key=lambda kv: (int(kv[1].get("priority", 1)), float(kv[1].get("ratio", 0.0))),
    )[0]


def _code_key(security: Any) -> str:
    """归一键：去掉交易所后缀的纯代码（``512890.XSHG`` → ``512890``）。"""
    return str(security).split(".")[0]


def _match_by_code(security: Any) -> Optional[str]:
    """``sid_rules.by_code`` 精确代码匹配（2026-11-05 新增，优先级高于 by_prefix）。

    键接受两种写法：完整代码（``512890.XSHG``）或纯代码（``512890``）。
    完整代码优先命中，保证同一纯代码在沪/深两市都有时不会误伤
    （如 159949.XSHE 与 519949.XSHG 纯代码不同，但写法上仍以完整键为准）。
    """
    rules = _ctx.sid_rules or {}
    by_code = rules.get("by_code") or {}
    if not by_code:
        return None
    full = str(security)
    pure = _code_key(security)
    for key in (full, pure):
        if key in by_code:
            sid = str(by_code[key])
            if sid in _ctx.accounts:
                return sid
    return None


def _resolve_sid(security: Any) -> Optional[str]:
    """归属兜底：owner → sid_resolver → by_code 精确 → by_prefix 前缀 → default → 优先级最高。"""
    cur = _ctx.owner.get(security)
    if cur in _ctx.accounts:
        return cur
    if _ctx.sid_resolver is not None:
        try:
            sid = _ctx.sid_resolver(security)
            if sid and str(sid) in _ctx.accounts:
                return str(sid)
        except Exception as e:
            _log("warn", f"[自愈] sid_resolver 异常 {security}: {e}")
    # by_code 必须先于 by_prefix：两腿标的同前缀时（宏观/抄底都是 ETF），
    # 先判前缀会把一条腿的持仓判给另一条腿（2026-11-05 事故）。
    sid = _match_by_code(security)
    if sid is not None:
        return sid
    rules = _ctx.sid_rules or {}
    by_prefix = rules.get("by_prefix") or {}
    pure = _code_key(security)
    for pref in sorted(by_prefix, key=len, reverse=True):  # 长前缀优先
        if pure.startswith(str(pref)):
            sid = str(by_prefix[pref])
            if sid in _ctx.accounts:
                return sid
    dflt = rules.get("default")
    if dflt and str(dflt) in _ctx.accounts:
        return str(dflt)
    if _ctx.default_rebuild_sid and _ctx.default_rebuild_sid in _ctx.accounts:
        return _ctx.default_rebuild_sid
    sid = _fallback_default_sid()
    if sid is not None:
        _log("warn", f"[自愈] {security} 无归属规则，兜底记为 {sid}（多腿策略请配置 sid_rules）")
    return sid


# ============================================================
# 自愈：配置持久化 / 从真实持仓重建
# ============================================================
def _make_account(item: Any) -> Dict[str, Any]:
    """把一条注册项解析成账户 dict（会 ``pop('sid')``，调用方自行取）。

    支持两种写法：
    - dict：``{'sid', 'priority', 'ratio', 'enabled', 'quota_mode',
      'max_exposure_ratio'}``（推荐，字段可加）
    - 旧元组：``(sid, ratio, priority[, enabled, _unused, max_exposure_ratio])``
    """
    if isinstance(item, dict):
        return {
            "sid": str(item["sid"]),
            "ratio": float(item.get("ratio", 1.0)),
            "priority": int(item.get("priority", 1)),
            "enabled": bool(item.get("enabled", True)),
            "quota_mode": str(item.get("quota_mode", "full")),
            "max_exposure_ratio": item.get("max_exposure_ratio"),
            "holdings": [],
        }
    sid, ratio, pri = str(item[0]), float(item[1]), int(item[2])
    return {
        "sid": sid,
        "ratio": ratio,
        "priority": pri,
        "enabled": bool(item[3]) if len(item) > 3 else True,
        "quota_mode": "full",
        "max_exposure_ratio": item[5] if len(item) > 5 else None,
        "holdings": [],
    }


def _account_from_spec(item: Any) -> Dict[str, Any]:
    """从持久化 spec 的一项还原账户（兼容新版 dict 与旧版 6 元组数组）。"""
    if isinstance(item, dict):
        return {
            "ratio": float(item.get("ratio", 1.0)),
            "priority": int(item.get("priority", 1)),
            "enabled": bool(item.get("enabled", True)),
            "quota_mode": str(item.get("quota_mode", "full")),
            "max_exposure_ratio": item.get("max_exposure_ratio"),
            "holdings": [],
        }
    sid, ratio, pri = str(item[0]), float(item[1]), int(item[2])
    return {
        "ratio": ratio,
        "priority": pri,
        "enabled": bool(item[3]) if len(item) > 3 else True,
        "quota_mode": "full",
        "max_exposure_ratio": item[5] if len(item) > 5 else None,
        "holdings": [],
    }


def _spec_from_state() -> Dict[str, Any]:
    """把配置压成纯数据（str/float/int/bool/dict/list），可安全 pickle 进 g。"""
    return {
        "version": __version__,
        "strategies": [
            {
                "sid": sid,
                "ratio": float(a.get("ratio", 0.0)),
                "priority": int(a.get("priority", 1)),
                "enabled": bool(a.get("enabled", True)),
                "quota_mode": str(a.get("quota_mode", "full")),
                "max_exposure_ratio": a.get("max_exposure_ratio"),
            }
            for sid, a in _ctx.accounts.items()
        ],
        "config": {
            "allow_shared": bool(_ctx.allow_shared),
            "default_rebuild_sid": _ctx.default_rebuild_sid,
            "sid_rules": _ctx.sid_rules,
            "parallel_groups": [int(p) for p in _ctx.parallel_groups],
        },
        "router": {"default": _ctx.router_default, "priority": dict(_ctx.router_priority)},
        "reserves": dict(_ctx.reserves),
        # 虚拟账本必须跟着配置一起持久化：重启后账本丢了，腿会以为自己没持仓，
        # 同一只票会被重复买入，卖出信号也再不触发（模拟盘每天重启一次）。
        "vbook": {
            str(sid): dict((str(code), dict(meta or {})) for code, meta in (book or {}).items())
            for sid, book in _ctx.vbook.items()
        },
        # 失效标记同样必须持久化：它决定被抢的腿当天还跑不跑，
        # 重启后丢了等于把被抢的腿重新放出来。
        "detain": dict((str(sid), dict(meta or {})) for sid, meta in _ctx.detain.items()),
        # 占用腿必须持久化：模拟盘每天重启，占用者丢了会让低优先级腿在同一个
        # 交易日里重新进场，被高优先级腿买过的资金又被动用一次。
        "occupier": dict(_ctx.occupier) if isinstance(_ctx.occupier, dict) else None,
    }


def _in_strategy_env() -> bool:
    """调用栈上是否存在聚宽策略 globals（用于区分「本地测试无 g」与「策略环境取不到 g」）。"""
    try:
        frame = inspect.currentframe()
        frame = frame.f_back if frame is not None else None
        while frame is not None:
            gl = frame.f_globals
            if "initialize" in gl or "run_daily" in gl or "order_target_value" in gl:
                return True
            frame = frame.f_back
    except Exception:
        pass
    return False


def _persist_spec(spec: Dict[str, Any]) -> None:
    """配置落到 g（随策略 pickle 存活）；本地/测试落到模块级 dict。"""
    g = _g_obj()
    if g is not None:
        try:
            setattr(g, _G_SPEC_KEY, spec)
            return
        except Exception as e:
            _log("warn", f"[容器] 配置写入 g 失败: {e}")
    else:
        # 策略环境却拿不到 g → 配置只活在本进程内存里，模拟盘重启后必丢，必须显式告警
        global _G_MISSING_WARNED
        if not _G_MISSING_WARNED and _in_strategy_env():
            _G_MISSING_WARNED = True
            _log("warn", "[容器] 未取得 g，配置仅存进程内存（模拟盘重启后会丢失容器状态）")
    _SPEC_FALLBACK.clear()
    _SPEC_FALLBACK.update(spec)


def _load_spec() -> Optional[Dict[str, Any]]:
    g = _g_obj()
    spec = None
    if g is not None:
        spec = getattr(g, _G_SPEC_KEY, None)
        if not spec:  # 向下兼容：读取旧版（__ 开头）键名
            spec = getattr(g, _G_SPEC_KEY_LEGACY, None)
    if not spec:
        spec = _SPEC_FALLBACK or None
    if isinstance(spec, dict) and spec.get("strategies"):
        return spec
    return None


def _apply_spec(spec: Dict[str, Any]) -> None:
    """把持久化配置写回 _ctx（不触碰 owner/holdings，归属由重建负责）。"""
    cfg = spec.get("config") or {}
    _ctx.allow_shared = bool(cfg.get("allow_shared", False))
    _ctx.default_rebuild_sid = cfg.get("default_rebuild_sid")
    _ctx.sid_rules = cfg.get("sid_rules")
    _ctx.parallel_groups = [int(p) for p in (cfg.get("parallel_groups") or [])]
    _ctx.accounts = {}
    for item in spec.get("strategies") or []:
        key = str(item.get("sid")) if isinstance(item, dict) else str(item[0])
        _ctx.accounts[key] = _account_from_spec(item)
    router = spec.get("router") or {}
    _ctx.router_default = router.get("default")
    _ctx.router_mode = router.get("default")
    _ctx.router_priority = dict(router.get("priority") or {})
    _ctx.reserves = dict(spec.get("reserves") or {})
    # 虚拟账本随配置一起恢复（理由见 _spec_from_state 同名段注释）
    _ctx.vbook = {
        str(sid): dict((str(code), dict(meta or {})) for code, meta in (book or {}).items())
        for sid, book in (spec.get("vbook") or {}).items()
    }
    _ctx.detain = {
        str(sid): dict(meta or {}) for sid, meta in (spec.get("detain") or {}).items()
    }
    # 占用腿随配置一起恢复；已清空的由 _occupier() 懒校验释放（不按日期清除）
    occ = spec.get("occupier")
    _ctx.occupier = dict(occ) if isinstance(occ, dict) and occ.get("sid") else None
    _ctx.initialized = True


def _restore_spec() -> bool:
    """_ctx 为空（进程重启/reload）时，从 g 恢复配置。"""
    spec = _load_spec()
    if not spec:
        return False
    _apply_spec(spec)
    _log("info", f"[自愈] 从 g 恢复容器配置 strategies={list(_ctx.accounts.keys())}")
    return True


def _bind_context(context) -> None:
    _ctx.context = context


def _rebuild_from_positions() -> None:
    """按真实持仓重建 holdings 与 owner（幂等）。"""
    if not _ctx.accounts:
        return
    before = dict(_ctx.owner)
    live = _positions()
    for sec, pos in live.items():
        if _amount_of(pos) <= 0:
            continue
        sid = _resolve_sid(sec)
        if sid:
            _register_owner(sec, sid)
    # 清理已消失/已清空的持仓
    for sid, acc in _ctx.accounts.items():
        hs = acc.setdefault("holdings", [])
        for s in list(hs):
            pos = live.get(s)
            if pos is None or _amount_of(pos) <= 0:
                hs.remove(s)
                if _ctx.owner.get(s) == sid:
                    _ctx.owner.pop(s, None)
    # 只在归属真的变化时报告：本函数每次 run_daily 入口都会跑（含 every_bar），稳态下必须静默
    if before != _ctx.owner:
        _log("info", f"[自愈] 账户={list(_ctx.accounts.keys())} owner={_ctx.owner}")


def _ensure(context=None) -> None:
    """每次 API 入口的轻量对齐：剔除已清空持仓 + 收养无主持仓。"""
    if context is not None and _ctx.context is not context:
        _bind_context(context)
    _reset_proceeds_if_new_day()
    if not _ctx.accounts:
        return
    live = _positions()
    for sid, acc in _ctx.accounts.items():
        hs = acc.setdefault("holdings", [])
        for s in list(hs):
            pos = live.get(s)
            if pos is None or _amount_of(pos) <= 0:
                hs.remove(s)
                if _ctx.owner.get(s) == sid:
                    _ctx.owner.pop(s, None)
    for sec, pos in live.items():
        if _amount_of(pos) <= 0:
            continue
        cur = _ctx.owner.get(sec)
        if cur in _ctx.accounts:
            # owner 与 holdings 必须一致：上面清空循环会因「当日买入未进 positions」
            # 把 holdings 删掉却保留 owner，导致 holdings 永久为空（2021-09-01 实测：
            # 600277 买入后 daban=[] 而 owner=DABAN，尾盘卖出缓存因此跳过，
            # 打板腿 11:25/13:30/14:55 全不生效，标的被多拿 12 天）。
            hs = _ctx.accounts[cur].setdefault("holdings", [])
            if sec not in hs:
                hs.append(sec)
            continue
        sid = _resolve_sid(sec)
        if sid:
            _register_owner(sec, sid)
            _log("warn", f"[自愈] 收养无主持仓 {sec} -> {sid}")


# ============================================================
# 公开 API · 初始化与重绑
# ============================================================
def msf_init(
    context,
    strategies: Optional[Sequence[Tuple[str, float, int]]] = None,
    allow_shared: bool = False,
    default_rebuild_sid: Optional[str] = None,
    sid_resolver: Optional[Callable[[Any], Optional[str]]] = None,
    sid_rules: Optional[Dict[str, Any]] = None,
    register: Optional[Sequence[Any]] = None,
    parallel_groups: Optional[Sequence[int]] = None,
) -> None:
    """挂载多策略容器（只在 initialize 里调一次）。

    strategies: ``[(sid, ratio, priority), ...]``
      完整形式用 ``register``：
      ``[(sid, ratio, priority, enabled(0/1), _unused, max_exposure_ratio|None), ...]``

    sid_rules: 进程重启后的归属兜底（纯数据，可持久化）
      例：``{"by_code": {"512890.XSHG": "MACRO"},
             "by_prefix": {"51": "BOTTOM", "15": "BOTTOM"}, "default": "DABAN"}``
      改完规则务必在 ``process_initialize`` 里调 ``msf_set_sid_rules`` 覆盖 g 里的旧规则，
      否则重启恢复出来的还是旧规则（见该函数 docstring）。
    sid_resolver: 可调用兜底（优先于 sid_rules；lambda 不可 pickle，不要指望它跨进程存活）
    """
    # 先抓走上次持久化的运行时状态（账本/失效/占用/待信号）：
    # msf_init 是幂等重建（模拟盘每天进程重启都会走到），不恢复的话
    # 账本一清空，腿就以为自己空仓 —— 该卖的不卖、已持有的重复买；
    # 占用腿丢失则低优先级腿同一天会重新进场（见 _spec_from_state 同段注释）。
    prev = _load_spec()
    _ctx.reset_config()          # 先清（含 context），再绑，避免被清掉
    _bind_context(context)
    _ctx.allow_shared = bool(allow_shared)
    _ctx.default_rebuild_sid = default_rebuild_sid
    _ctx.sid_resolver = sid_resolver
    _ctx.sid_rules = sid_rules
    _ctx.parallel_groups = [int(p) for p in (parallel_groups or [])]

    items = register
    if items is None:
        items = [(sid, ratio, pri) for sid, ratio, pri in (strategies or [])]
    for item in items:
        acc = _make_account(item)
        _ctx.accounts[acc.pop("sid")] = acc
    if prev:
        _ctx.vbook = {
            str(s): dict((str(c), dict(m or {})) for c, m in (book or {}).items())
            for s, book in (prev.get("vbook") or {}).items()
        }
        _ctx.detain = {
            str(s): dict(m or {}) for s, m in (prev.get("detain") or {}).items()
        }
        occ = prev.get("occupier")
        _ctx.occupier = dict(occ) if isinstance(occ, dict) and occ.get("sid") else None
        _ctx.reserves = dict(prev.get("reserves") or {})
    _ctx.owner = {}
    _ctx.initialized = True
    _persist_spec(_spec_from_state())
    # persist=g 表示已写入 g（模拟盘重启后可由 msf_rebind 恢复）；memory 表示只活在本进程
    _log("info", f"[容器] msf_init v{__version__} strategies={list(_ctx.accounts.keys())} "
                 f"persist={'g' if _g_obj() is not None else 'memory'}")


def msf_rebind(context=None) -> bool:
    """重绑 context，并在状态丢失时自愈（每个 run_daily 入口调用）。

    返回容器是否可用。``_ctx`` 为空（进程重启/reload）时先从 ``g`` 恢复配置，
    再按真实持仓回填归属；恢复失败则返回 False（策略应视为容器未启用）。

    恢复失败只在第 1 次打 WARNING（``every_bar`` 每分钟都会调一次本函数，逐次告警会刷屏），
    之后降级为 DEBUG 但仍持续返回 False。
    """
    if context is not None:
        _bind_context(context)
    if _ctx.context is None:
        return False
    if not _ctx.accounts and not _restore_spec():
        global _NO_SPEC_WARNED
        if not _NO_SPEC_WARNED:
            _NO_SPEC_WARNED = True
            _log("warn", "[自愈] 未找到持久化配置，容器未启用（请确认 initialize 调用了 msf_init）")
        else:
            _log("debug", "[自愈] 容器仍不可用（配置未恢复，本条已降级为 debug）")
        return False
    _rebuild_from_positions()
    _ensure(_ctx.context)
    return True


def msf_get():
    """返回模块级运行时状态（调试用，策略一般不用）。"""
    return _ctx


def msf_register(
    sid: str,
    ratio: float,
    priority: int = 1,
    enabled: bool = True,
    max_exposure_ratio: Optional[float] = None,
) -> None:
    """运行时新增/覆盖一条腿（保留其现有 holdings）。"""
    sid = str(sid)
    _ctx.accounts[sid] = {
        "ratio": float(ratio),
        "priority": int(priority),
        "enabled": bool(enabled),
        "max_exposure_ratio": max_exposure_ratio,
        "holdings": list(_ctx.accounts.get(sid, {}).get("holdings", [])),
    }
    _persist_spec(_spec_from_state())


def msf_enabled(sid: str, default: bool = True) -> bool:
    """该腿当前是否启用（未注册过的 sid 返回 default）。

    用途：策略在注册调度时按它决定「这条腿要不要挂定时任务」——
    关掉的腿连 run_daily 都不注册，整个回测不跑它的函数。
    """
    acc = _ctx.accounts.get(str(sid))
    if acc is None:
        return bool(default)
    return bool(acc.get("enabled", True))


def msf_set_enabled(sid: str, enabled: bool) -> None:
    acc = _acc(sid)
    if acc is not None:
        acc["enabled"] = bool(enabled)
        _persist_spec(_spec_from_state())


def msf_set_ratios(mapping: Dict[str, float]) -> None:
    for sid, r in mapping.items():
        acc = _acc(sid)
        if acc is not None:
            acc["ratio"] = float(r)
    _persist_spec(_spec_from_state())


def msf_set_sid_rules(rules: Optional[Dict[str, Any]], rebuild: bool = True) -> List[Any]:
    """覆盖进程重启归属规则并落盘，可选立即按新规则重建归属（2026-11-05 新增）。

    为什么必须有这个 API：``msf_rebind`` 恢复配置时用的是 **g 里持久化的那份 sid_rules**。
    策略改了 ``MSF_SID_RULES`` 之后若只改源码，重启恢复出来的仍是旧规则（旧规则里没有
    ``by_code``），误判照旧 —— 这是个隐蔽的死角：代码看起来改好了，行为没变。
    所以策略在 ``process_initialize`` 里 rebind 完必须调一次本函数，把「当前代码里的规则」
    盖到 g 上，并立刻按新规则重判一遍已有持仓。

    ``rebuild=True`` 时重跑 ``_rebuild_from_positions``（会清掉误判的旧归属再按新规则登记）。
    返回由旧归属改判为新归属的持仓列表 ``[(security, old_sid, new_sid), ...]``。
    """
    _ctx.sid_rules = dict(rules) if rules else None
    _persist_spec(_spec_from_state())
    if not rebuild or not _ctx.accounts:
        return []
    before = dict(_ctx.owner)
    for sid, acc in _ctx.accounts.items():
        acc["holdings"] = []
    _ctx.owner = {}
    _rebuild_from_positions()
    _ensure(_ctx.context)
    changes = []
    for sec, sid in _ctx.owner.items():
        old = before.get(sec)
        if old != sid:
            changes.append((sec, old, sid))
    if changes:
        _log("info", f"[自愈] 按最新 sid_rules 改判归属 {changes}")
    return changes


def msf_audit_owner(log_ok: bool = False) -> Dict[str, Any]:
    """归属自检：``sid_rules.by_code`` 点名的标的，重建后的实际归属必须与规则一致。

    为什么这个必须在框架里（2026-11-05 模拟盘事故，静默卡死三天）：
    ``msf_rebind`` 从 ``g`` 恢复的是**上一次持久化的规则**。策略改了源码里的
    ``sid_rules`` 却没调 ``msf_set_sid_rules`` 覆盖，恢复出来仍是旧规则 ——
    代码看起来改好了，行为没变。此时若两条腿标的**前缀重叠**（宏观与抄底都是 ETF），
    前缀规则会把一条腿的持仓判给另一条腿，后果是**完全静默**的：被误判的那条腿
    以为自己持仓、挡住别人；真主人被假持仓蒙住、挡住自己。三条腿全停，
    日志里只有正常的业务行，没有任何报错。

    本函数把「重建结果与规则不一致」变成一条显式 WARNING。只在命中 ``by_code``
    的标的上判（``by_prefix`` 本来就是模糊规则，不能当断言用）。

    典型调用点：``process_initialize`` 里 ``msf_rebind`` + ``msf_set_sid_rules`` 之后。

    返回::

        {"ok": bool,           # 无不一致
         "checked": int,       # 命中了 by_code 且有持仓的标的数
         "wrong": [...],       # [(security, expected_sid, actual_sid), ...]
         "missing": [...]}     # by_code 里配了但当前无持仓的代码（仅提示，不算错）
    """
    _ensure(_ctx.context)
    rules = _ctx.sid_rules or {}
    by_code = rules.get("by_code") or {}
    result = {"ok": True, "checked": 0, "wrong": [], "missing": []}  # type: Dict[str, Any]
    if not by_code or not _ctx.accounts:
        return result

    # by_code 里配了的纯代码集合（键可能是完整代码或纯代码）
    wanted = {}
    for key, sid in by_code.items():
        wanted[_code_key(key)] = str(sid)

    seen_pure = set()
    for sec in list(_positions().keys()):
        if _pos_amount(sec) <= 0:
            continue
        pure = _code_key(sec)
        if pure not in wanted:
            continue
        seen_pure.add(pure)
        expected = wanted[pure]
        actual = _ctx.owner.get(sec)
        result["checked"] = int(result["checked"]) + 1
        if actual != expected:
            result["wrong"].append((sec, expected, actual))

    for pure, sid in wanted.items():
        if pure not in seen_pure:
            result["missing"].append((pure, sid))

    if result["wrong"]:
        result["ok"] = False
        detail = "; ".join(
            "%s 应为 %s 实为 %s" % (s, e, a if a is not None else "无归属")
            for s, e, a in result["wrong"]
        )
        _log(
            "warn",
            "[归属告警] by_code 点名的标的归属不一致：%s → 检查 process_initialize 是否调用了 "
            "msf_set_sid_rules（未覆盖则恢复的是 g 里的旧规则）" % detail,
        )
    elif log_ok:
        _log("info", "[归属自检] 通过（by_code 标的 %d 个，归属全部一致）" % result["checked"])
    return result


# ============================================================
# 公开 API · 查询
# ============================================================
def msf_idle() -> float:
    """空闲资金池 = 总资产 − Σ各腿持仓市值。"""
    _ensure(_ctx.context)
    return _idle_pool()


def msf_used(sid: str) -> float:
    """某腿实时持仓市值。"""
    _ensure(_ctx.context)
    return _used_of(sid)


def msf_usable(sid: str) -> float:
    """某腿当前可作为目标市值的额度。"""
    _ensure(_ctx.context)
    return _usable(sid)


def msf_nominal(sid: str) -> float:
    """某腿名义额度 = 总资产 × ratio。"""
    _ensure(_ctx.context)
    return _nominal(sid)


def msf_holdings(sid: str) -> List[Any]:
    """某腿当前持仓（按归属表）。"""
    _ensure(_ctx.context)
    return list(_acc(sid).get("holdings") or []) if _acc(sid) else []


# ============================================================
# 公开 API · 虚拟账本（腿自己的持仓记录，与真实持仓解耦）
# ============================================================
def _vbook_of(sid: str) -> Dict[str, Dict[str, Any]]:
    """取某腿账本（不存在则建）。"""
    sid = str(sid)
    book = _ctx.vbook.get(sid)
    if not isinstance(book, dict):
        book = {}
        _ctx.vbook[sid] = book
    return book


def _today_str() -> str:
    """当前 bar 日期 ``YYYYMMDD``；取不到返回空串。"""
    ctx = _ctx.context
    if ctx is None:
        return ""
    dt = getattr(ctx, "current_dt", None)
    if dt is None:
        return ""
    try:
        return dt.strftime("%Y%m%d")
    except Exception:
        return ""


def msf_vbook_add(sid: str, code: Any, buy_date: Any = None, buy_price: float = 0.0) -> None:
    """记账：某腿「已对某标的下过买单」。

    通常无需手动调用：``msf_buy`` / ``msf_buy_amount`` 对账本口径的腿
    （优先级开了同级并行）会自动记账；本函数主要供测试与异常恢复使用。

    与 ``msf_reserve`` 的区别：reserve 记「今天有信号待执行」（换日清），
    vbook 记「这条腿认为这只票归我」（本腿卖出才销账）。两者都走
    ``_G_SPEC_KEY`` 通道持久化，进程重启后自动恢复。

    ``buy_date`` 缺省取当前 bar 日期，``buy_price`` 只作记录、容器不解释。
    """
    if not sid or not code:
        return
    try:
        px = float(buy_price or 0.0)
    except Exception:
        px = 0.0
    day = str(buy_date) if buy_date else _today_str()
    _vbook_of(sid)[str(code)] = {"buy_date": day, "buy_price": px}
    _persist_spec(_spec_from_state())


def msf_vbook_del(sid: str, code: Any) -> None:
    """销账：某腿卖出/清仓某标的；未记账则静默。"""
    book = _vbook_of(sid)
    key = str(code)
    if key not in book:
        return
    book.pop(key, None)
    _persist_spec(_spec_from_state())


def msf_vbook_codes(sid: str) -> List[str]:
    """某腿账本里的全部代码（只读，不建账本）。"""
    book = _ctx.vbook.get(str(sid))
    return list(book.keys()) if isinstance(book, dict) else []


def msf_vbook_has(sid: str, code: Any) -> bool:
    """某腿账本里是否有该代码（只读）。"""
    book = _ctx.vbook.get(str(sid))
    return bool(isinstance(book, dict) and str(code) in book)


def msf_vbook_meta(sid: str, code: Any) -> Dict[str, Any]:
    """某腿账本该代码的元数据（``buy_date`` / ``buy_price``）；没有返回空 dict。"""
    book = _ctx.vbook.get(str(sid))
    if not isinstance(book, dict):
        return {}
    return dict(book.get(str(code)) or {})


def msf_vbook_all() -> Dict[str, Dict[str, Dict[str, Any]]]:
    """全量账本快照（只读，供日志/审计）。"""
    return {
        str(sid): dict((str(c), dict(m or {})) for c, m in (book or {}).items())
        for sid, book in _ctx.vbook.items()
    }


def msf_reserve(sid: str, payload: Any = True, day: Any = None) -> None:
    """登记「该腿今日有已算好但尚未执行的信号」。

    为什么这是容器职责：多腿互斥策略里，「某腿有信号待执行」与「某腿有持仓」
    在**门控**上完全等价 —— 都会挡住低优先级腿开仓。但信号本身存在策略侧，
    容器看不见，于是每个策略都得自己写一遍「持仓 OR 待信号」的判断，
    且漏写一处就会出现「今天有信号、晚上宏观腿却满仓、明天买不进」这类
    静默的资金错配（三腿版 2026-10-16 / 10-19 实测共存过）。
    统一登记后，``msf_reserved`` 与 ``msf_holds`` 成为对称的两个原语。

    ``payload`` 可以是任意可 pickle 的纯数据（标的代码、候选列表、dict 都行），
    容器只负责存取，不解释内容。``day`` 缺省不限制日期（策略自己判是否过期）；
    给了 ``day`` 则 ``msf_reserved(sid, day=今天)`` 只在该日命中。
    """
    entry = {"payload": payload}
    if day is not None:
        entry["date"] = str(day)
    _ctx.reserves[str(sid)] = entry
    _persist_spec(_spec_from_state())


def msf_reserved(sid: str, day: Any = None) -> Any:
    """取该腿的待执行信号；没有则返回 None。``day`` 给了则只认当天的。"""
    entry = (_ctx.reserves or {}).get(str(sid))
    if not entry:
        return None
    if day is not None:
        want = str(day)
        got = str(entry.get("date"))
        if got != want:
            return None
    return entry.get("payload")


def msf_clear_reserve(sid: str) -> None:
    """清掉该腿的待执行信号（信号已执行 / 已作废）。"""
    if (_ctx.reserves or {}).pop(str(sid), None) is not None:
        _persist_spec(_spec_from_state())


def msf_holds(sid: str, day: Any = None) -> bool:
    """该腿当前是否**占用**（有持仓 或 有待执行信号）—— 腿间互斥门控的唯一判据。

    ``day`` 透传给 ``msf_reserved``：给日期则待信号仅当天有效。
    """
    _ensure(_ctx.context)
    if msf_holdings(sid):
        return True
    return msf_reserved(sid, day=day) is not None


# ============================================================
# 公开 API · 优先级仲裁（同级互斥 / 同级并行 / 跨级抢占）
# ============================================================
def _reserve_hit(sid: str, day: Any = None) -> bool:
    """该腿是否有待执行信号（``day`` 给了则只认当天）。"""
    entry = _ctx.reserves.get(str(sid))
    if not entry:
        return False
    if day is None:
        return True
    return str(entry.get("date") or "") == str(day)


def _occupied_reasons(sid: str, day: Any = None) -> List[str]:
    """该腿「占用中」的原因列表；空列表 = 空闲（只读，不建账本）。"""
    sid = str(sid)
    reasons = []
    acc = _acc(sid)
    if acc and acc.get("holdings"):
        reasons.append("持仓")
    book = _ctx.vbook.get(sid)
    if isinstance(book, dict) and book:
        reasons.append("账本")
    if _reserve_hit(sid, day):
        reasons.append("待信号")
    return reasons


def msf_occupied(sid: str, day: Any = None) -> bool:
    """某腿是否「占用中」：真实持仓 **或** 虚拟账本 **或** 当日待执行信号。

    三个来源缺一不可：真实持仓=钱确实压在腿上；虚拟账本=委托已发但可能没成交，
    腿认为这票归自己；待信号=今天算好了要买还没执行（见 ``msf_reserve``）。
    """
    _ensure(_ctx.context)
    return bool(_occupied_reasons(sid, day))


def msf_occupied_legs(day: Any = None) -> Dict[str, List[str]]:
    """当前所有占用中的腿及其原因（只读快照，供日志/审计）。"""
    _ensure(_ctx.context)
    out = {}
    for sid in _ctx.accounts:
        rs = _occupied_reasons(sid, day)
        if rs:
            out[sid] = rs
    return out


def msf_same_priority(sid: str) -> List[str]:
    """与该腿同优先级的其他**已启用**腿（不含自己）。"""
    me = _acc(sid)
    if not me:
        return []
    p = int(me.get("priority", 1))
    return [
        s for s, a in _ctx.accounts.items()
        if s != str(sid) and a.get("enabled", True) and int(a.get("priority", 1)) == p
    ]


def msf_parallel(priority: int) -> bool:
    """该优先级值是否开启同级并行（组属性，一个优先级值一份开关）。"""
    try:
        return int(priority) in [int(p) for p in _ctx.parallel_groups]
    except Exception:
        return False


def _phantom(sid: str) -> bool:
    """该腿是否走账本口径（= 所在优先级开了同级并行）。

    账本口径的腿：买入信号即记账（默认所有买入都成交进账本）、卖出信号按
    成交结果销账；持仓查询返回账本视图（见 ``msf_position``）。
    非并行腿独占资金，真实持仓就是唯一事实，不记账。
    """
    acc = _acc(str(sid))
    if acc is None:
        return False
    return msf_parallel(int(acc.get("priority", 1)))


def msf_can_open(sid: str, day: Any = None) -> Tuple[bool, List[Dict[str, Any]]]:
    """该腿现在能不能开新仓 → ``(ok, blockers)``。

    判据只看**占用腿**（全局唯一、跨日延续），不再逐腿问「你有没有持仓」，``blockers`` 每项
    ``{'sid', 'priority', 'reason'}``：

    1. 占用腿优先级**更高** → 挡住（高优先级没让路之前不许买）
    2. 占用腿**同级**且该优先级没开并行 → 挡住（同级互斥）

    为什么从「遍历所有腿看谁非空」改成「只看占用腿」（2026-12-04 修）：
    旧判据把「这条腿手上还有一点残余」当成「这条腿在占用资金」，100 股 890 元
    （占总资产 0.97%）就能把优先级更低的整条腿挡住两天，而账户上 9 万现金闲置
    （2021-06-09/06-10 实测）。残余不是占用 —— 占用是「谁在用这笔钱」的身份，
    由 ``_claim_occupier`` 在成交时登记、``_occupier`` 在该腿清空或被抢占时释放，
    **不按日期清除**。

    **只读**：不卖仓、不登记、不改状态。要腾资金请另调 ``msf_preempt``。
    """
    _ensure(_ctx.context)
    sid = str(sid)
    me = _acc(sid)
    if me is None:
        return False, [{"sid": sid, "priority": 0, "reason": "未注册"}]
    my_pri = int(me.get("priority", 1))
    if not me.get("enabled", True):
        return False, [{"sid": sid, "priority": my_pri, "reason": "已禁用"}]
    parallel = msf_parallel(my_pri)
    blockers = []
    occ = _occupier(day)
    if occ is not None and str(occ.get("sid")) != sid:
        po = int(occ.get("priority", 1))
        if po > my_pri:
            blockers.append({"sid": occ["sid"], "priority": po, "reason": "更高优先级占用"})
        elif po == my_pri and not parallel:
            blockers.append({"sid": occ["sid"], "priority": po, "reason": "同级占用且未开并行"})
    blockers.sort(key=lambda b: (-b["priority"], b["sid"]))
    return (not blockers), blockers


def _detain_of(sid: str, day: Any = None) -> Optional[Dict[str, Any]]:
    """该腿当天是否被抢占失效；返回标记 dict，没有或已隔天则返回 ``None``。

    按天失效而不是写清理任务：清理任务要在每个入口跑一遍，多一个失败点；
    比日期只读不写，进程重启也不会漏清。
    """
    meta = _ctx.detain.get(str(sid))
    if not isinstance(meta, dict) or not meta:
        return None
    day = str(day) if day else _today_str()
    if not day:
        return None
    if str(meta.get("date") or "") != day:
        return None
    return dict(meta)


def _occupier(day: Any = None) -> Optional[Dict[str, Any]]:
    """当前占用腿（全局唯一，**跨日延续**）；只在该腿清空或被抢占时释放。

    占用腿表达的是「谁在用这笔钱」这个身份。谁占着就一直占着 —— 只要它还持有
    任何仓位 / 账本 / 待信号，优先级更低的腿就永远进不来，哪怕它只剩 100 股。
    这是设计意图（用户 2026-12-08 原话：「打板腿比宏观腿优先级高啊，只要打板腿
    还在，宏观腿就永远不触发」），不是待修的缺陷。

    2026-12-04 曾加过「跨日即失效」，理由是 2021-06-09/06-10 那 890 元残余把宏观
    腿挡了两天、9 万资金闲置 —— 那是拿错了刀：它把「真持仓跨日」也一起清掉了
    （2026-12-08 模拟盘实测，561980 的隔夜持仓不再挡宏观，弱势期上午宏观就建仓）。
    现在只保留两道释放口：被更高优先级抢占（``msf_preempt``）、该腿自己清空
    （``msf_close_all`` 或 ``_occupied_reasons`` 归空）。占用身份不允许按时间清除。
    """
    occ = _ctx.occupier
    if not isinstance(occ, dict) or not occ:
        return None
    sid = str(occ.get("sid") or "")
    if sid not in _ctx.accounts:
        _ctx.occupier = None
        return None
    day = str(day) if day else _today_str()
    if not _occupied_reasons(sid, day):
        _ctx.occupier = None
        _log("info", f"[占用] {sid} 已清空，自动释放占用腿")
        return None
    return dict(occ)


def _claim_occupier(sid: str, day: Any = None) -> None:
    """某腿买入成交后登记为占用腿；同级并行只发请求、不夺位（2026-12-04 用户口径）。

    - 没有占用者 → 本条腿占领；
    - 自己就是占用者 → 保持；
    - 自己优先级更高 → 接管（更低的那条已无资格）；
    - 同级且开了并行组 → 占用腿保持不变；
    - 自己优先级更低 → 不夺位（正常情况 ``msf_can_open`` 早已挡住）。
    """
    sid = str(sid)
    acc = _acc(sid)
    if acc is None:
        return
    my_pri = int(acc.get("priority", 1))
    day = str(day) if day else _today_str()
    cur = _occupier(day)
    if cur is None:
        _ctx.occupier = {"sid": sid, "priority": my_pri, "date": day}
        _log("info", f"[占用] {sid}(pri={my_pri}) 成为占用腿")
        _persist_spec(_spec_from_state())
        return
    if cur.get("sid") == sid:
        return
    old_pri = int(cur.get("priority", 0))
    if my_pri > old_pri:
        _ctx.occupier = {"sid": sid, "priority": my_pri, "date": day}
        _log("info", f"[占用] {sid}(pri={my_pri}) 接管占用腿 "
                     f"{cur.get('sid')}(pri={old_pri})")
        _persist_spec(_spec_from_state())
    elif my_pri == old_pri and msf_parallel(my_pri):
        _log("info", f"[占用] {sid} 同级并行请求，占用腿保持 {cur.get('sid')}")
    else:
        _log("warn", f"[占用] {sid}(pri={my_pri}) 低于占用腿 "
                     f"{cur.get('sid')}(pri={old_pri})，不夺位")


def _release_occupier(sid: str) -> None:
    """某腿清空后释放占用者身份（幂等，不主动持久化 —— 由调用方统一持久化）。"""
    occ = _ctx.occupier
    if isinstance(occ, dict) and str(occ.get("sid") or "") == str(sid):
        _ctx.occupier = None
        _log("info", f"[占用] {sid} 已清空，释放占用腿")


def _holding_view(sid: str) -> Tuple[List[Any], List[Any], bool]:
    """按框架规则推导持仓口径 → ``(holdings, real_holdings, phantom_mode)``。

    规则只有一条：**同级并行组内的腿看虚拟账本，其余看真实持仓**。

    为什么这样分：并行组里的腿各自按总资产算信号，真实资金谁先成交谁占，
    所以「我这条腿有没有这只票」只能各记各的账；不并行的腿独占资金，
    真实持仓就是唯一事实，再看账本反而会被「下单了但没成交」骗到。
    """
    acc = _acc(str(sid))
    if acc is None:
        return [], [], False
    real = list(acc.get("holdings") or [])
    if msf_parallel(int(acc.get("priority", 1))):
        return list(msf_vbook_codes(sid)), real, True
    return real, real, False


def msf_ask(sid: str, day: Any = None) -> Dict[str, Any]:
    """**子策略向容器问「我这一轮该不该跑」的唯一入口**（只读）。

    子策略不需要知道别的腿存在：问一次，``run=False`` 就跳过，``run=True`` 就照自己的
    逻辑算信号、把单交给 ``msf_buy`` / ``msf_buy_amount`` / ``msf_close``。

    返回字段：

    ==============  =====================================================
    run             这一轮是否该执行
    reason          不该执行的原因（空串=该执行）
    holdings        本腿持仓，口径由框架推导：同级并行组→虚拟账本，否则→真实持仓
    real_holdings   真实持仓（卖出/清仓一律按它算，账本只是信号视图）
    vbook           虚拟账本里的代码
    phantom_mode    holdings 是否走的账本口径
    priority        本腿优先级
    enabled         本腿是否启用
    cash            账户可用现金
    total           账户总资产
    usable          本腿当前可用的目标市值额度
    blocked_by      挡路的腿 ``[{'sid','priority','reason'}]``
    detained        被抢占的标记 ``{'by','reason','date'}``，没被抢则 ``None``
    must_close      不该执行但手里还有仓 → 策略调 ``msf_close_all(sid)`` 清掉
    occupier        当前占用腿 ``{'sid','priority','date'}``，没有则 ``None``

    判序：未注册 → 已禁用 → 今日被抢占 → 有更高优先级占用 / 同级互斥。
    """
    _ensure(_ctx.context)
    sid = str(sid)
    day = str(day) if day else _today_str()
    acc = _acc(sid)
    if acc is None:
        return {"sid": sid, "run": False, "reason": "未注册", "priority": 0,
                "enabled": False, "holdings": [], "real_holdings": [], "vbook": [],
                "phantom_mode": False, "cash": _available_cash(), "total": _total_value(),
                "usable": 0.0, "blocked_by": [], "detained": None, "must_close": False,
                "occupier": None}
    priority = int(acc.get("priority", 1))
    enabled = bool(acc.get("enabled", True))
    holdings, real, phantom_mode = _holding_view(sid)
    ok, blockers = msf_can_open(sid, day)
    meta = _detain_of(sid, day)
    if not enabled:
        run, reason = False, "已禁用"
    elif meta:
        run, reason = False, "今日已被 %s 抢占" % (meta.get("by") or "?")
    elif not ok:
        run, reason = False, "；".join(
            "%s(%s)" % (b.get("sid"), b.get("reason")) for b in blockers)
    else:
        run, reason = True, ""
    return {
        "sid": sid,
        "run": run,
        "reason": reason,
        "priority": priority,
        "enabled": enabled,
        "holdings": list(holdings),
        "real_holdings": list(real),
        "vbook": list(msf_vbook_codes(sid)),
        "phantom_mode": phantom_mode,
        "cash": _available_cash(),
        "total": _total_value(),
        "usable": _usable(sid),
        "blocked_by": blockers,
        "detained": meta,
        "must_close": bool((not run) and (real or holdings)),
        # 当前占用腿 {'sid','priority','date'}，没有则 None —— 便于策略日志与排查
        "occupier": _occupier(day),
    }


class _LegPositionView(object):
    """腿持仓视图（``msf_position`` 返回）。

    字段与平台 Position 同名（``avg_cost`` / ``total_amount`` / ``value`` /
    ``price`` / ``closeable_amount`` / ``transact_time``），外加账本元数据
    ``buy_date`` / ``buy_price`` 与 ``real``（是否背靠真实持仓）。
    只有账本、没有真实持仓时：``total_amount=0``、``avg_cost=账本买入价``。
    """

    def __init__(self, security, avg_cost=0.0, total_amount=0.0, value=0.0,
                 price=0.0, closeable_amount=0.0, transact_time=None,
                 buy_date=None, buy_price=0.0, real=False):
        self.security = security
        self.avg_cost = float(avg_cost or 0.0)
        self.total_amount = float(total_amount or 0.0)
        self.value = float(value or 0.0)
        self.price = float(price or 0.0)
        self.closeable_amount = float(closeable_amount or 0.0)
        self.transact_time = transact_time
        self.buy_date = buy_date
        self.buy_price = float(buy_price or 0.0)
        self.real = bool(real)


def msf_position(sid: str, security: Any):
    """**策略查「这条腿对某标的的持仓」的统一入口**（只读）。

    msf 按腿的配置返回适合的持仓内容：

    - 账本口径的腿（优先级开了同级并行）：真实持仓优先 —— 有真实持仓返回
      真实数据视图；只有账本记录（买入委托未成交）返回账本视图
      （``total_amount=0``、``avg_cost=账本买入价``）。
    - 其余腿：返回平台真实持仓对象（没有则 ``None``）。
    """
    _ensure(_ctx.context)
    sid = str(sid)
    pos = _get_position(security)
    meta = msf_vbook_meta(sid, security)
    if _phantom(sid):
        if _amount_of(pos) > 0:
            return _LegPositionView(
                security,
                avg_cost=getattr(pos, "avg_cost", 0.0),
                total_amount=getattr(pos, "total_amount", 0.0),
                value=getattr(pos, "value", 0.0),
                price=getattr(pos, "price", 0.0),
                closeable_amount=getattr(pos, "closeable_amount", 0.0),
                transact_time=getattr(pos, "transact_time", None),
                buy_date=meta.get("buy_date"),
                buy_price=meta.get("buy_price") or 0.0,
                real=True,
            )
        if meta:
            return _LegPositionView(
                security,
                avg_cost=meta.get("buy_price") or 0.0,
                buy_date=meta.get("buy_date"),
                buy_price=meta.get("buy_price") or 0.0,
            )
        return None
    return pos


def msf_positions(sid: Any = None) -> Dict[Any, Any]:
    """持仓查询（只读）。

    ``sid=None``：账户全部真实持仓（与平台 ``context.portfolio.positions`` 同源，
    供盘后统计/风控等账户级遍历）。
    传 ``sid``：该腿持仓视图 ``{code: msf_position(sid, code)}``，
    账本口径的腿含账本记录。
    """
    _ensure(_ctx.context)
    if sid is None:
        return _positions()
    out = {}
    for code in _holding_view(str(sid))[0]:
        pv = msf_position(sid, code)
        if pv is not None:
            out[code] = pv
    return out


def msf_close_all(sid: str) -> List[Dict[str, Any]]:
    """清掉某腿的全部持仓与账本，返回逐笔结果（策略按 ``msf_ask`` 的 ``must_close`` 调用）。

    账本一并清空：不清的话，账本口径的腿会一直以为自己有仓。
    """
    _ensure(_ctx.context)
    sid = str(sid)
    rows = []
    for sec in list(_holding_view(sid)[1]):
        order = msf_close(sec, sid=sid)
        res = msf_fill_result(order, sec) or {}
        rows.append({
            "security": sec,
            "filled": float(res.get("filled", 0.0) or 0.0),
            "remaining": float(res.get("remaining", 0.0) or 0.0),
            "ok": bool(res.get("is_full") or res.get("is_fill")),
            "vbook_only": False,
        })
    for code in list(msf_vbook_codes(sid)):
        msf_vbook_del(sid, code)
    # 清空后释放占用者身份（懒校验也能兜住，这里主动清一次让持久化立即一致）
    _release_occupier(sid)
    _persist_spec(_spec_from_state())
    return rows


def msf_preempt(sid: str, context: Any = None, targets: Optional[Sequence[str]] = None,
                reason: str = "", clear_reserve: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    """高优先级腿抢占：清掉优先级**严格更低**的腿，返回逐笔结果。

    ``targets=None`` 自动取所有更低优先级的已启用腿；**同级永远不抢**（同级交给
    ``msf_can_open`` 的互斥/并行规则处理）。
    ``clear_reserve=True`` 同时清掉被抢腿的待执行信号 —— 否则它今天仍算「占用中」，
    抢占等于白做。

    返回 ``{被抢腿: [{'security','filled','remaining','ok','vbook_only'}]}``；
    ``vbook_only=True`` 表示该标的本腿只有账本记录、没有真实持仓，只销账不下单。
    """
    _ensure(context if context is not None else _ctx.context)
    sid = str(sid)
    me = _acc(sid)
    if me is None:
        _log("error", f"[抢占] 未知 sid={sid}，拒绝")
        return {}
    my_pri = int(me.get("priority", 1))
    if targets is None:
        targets = [
            s for s, a in _ctx.accounts.items()
            if s != sid and a.get("enabled", True) and int(a.get("priority", 1)) < my_pri
        ]
    out = {}
    for other in targets:
        other = str(other)
        acc = _acc(other)
        if acc is None or not acc.get("enabled", True):
            continue
        po = int(acc.get("priority", 1))
        if po >= my_pri:
            _log("warn", f"[抢占] 跳过 {other}：优先级 {po} ≥ {my_pri}（同级或更高不抢）")
            continue
        rows = []
        held = list(msf_holdings(other))
        for sec in held:
            order = msf_close(sec, sid=other)
            res = msf_fill_result(order, sec) or {}
            filled = float(res.get("filled", 0.0) or 0.0)
            price = float(res.get("price", 0.0) or 0.0)
            rows.append({
                "security": sec,
                "filled": filled,
                "price": price,
                "amount": filled * price,
                "remaining": float(res.get("remaining", 0.0) or 0.0),
                "ok": bool(res.get("is_full") or res.get("is_fill")),
                "vbook_only": False,
            })
        held_keys = set(str(s) for s in held)
        for code in msf_vbook_codes(other):
            if code in held_keys:
                continue
            rows.append({"security": code, "filled": 0.0, "remaining": 0.0,
                         "ok": True, "vbook_only": True})
        for code in list(msf_vbook_codes(other)):
            msf_vbook_del(other, code)
        if clear_reserve:
            _ctx.reserves.pop(other, None)
        # 被抢腿已清空 → 它没资格再当占用者
        _release_occupier(other)
        # 记失效：被抢的腿当天不再执行（它下次来问就是 run=False），
        # 不需要任何人通知它，也不需要它自己清理状态。
        day = _today_str()
        if day:
            _ctx.detain[other] = {"date": day, "by": sid, "reason": reason or "被抢占"}
        out[other] = rows
        # 留下强平明细供策略侧补写 [交易] 行（含价格与数量，策略只需补成本）。
        _ctx.last_preempt[other] = [
            dict(r, by=sid, reason=reason or "被抢占", date=day or "") for r in rows
        ]
        _log("info", f"[抢占] {sid}(pri={my_pri}) 清 {other}(pri={po}) {len(rows)} 笔 "
                     f"reason={reason or '-'}")
    if out:
        _persist_spec(_spec_from_state())
    return out


def msf_last_preempt() -> Dict[str, List[Dict[str, Any]]]:
    """取出并清空「最近一次抢占」的强平明细。

    返回 ``{被抢腿 sid: [{'security','filled','price','amount','remaining','ok',
    'vbook_only','by','reason','date'}]}``，读完即清空（下次抢占重新累积）。

    典型用法（策略侧，``msf_buy`` 之后立刻调）::

        for victim, rows in msf_last_preempt().items():
            for r in rows:
                if r['filled'] > 0:
                    _log_trade(context, ..., '卖出', r['security'], r['price'],
                               int(r['filled']), ret, hold_days,
                               f'被{r["by"]}抢占强平')

    为什么需要它：抢占由容器在 ``msf_buy`` 内部完成，策略侧原本只看到一条
    ``[抢占] X 清 Y N 笔`` 日志，拿不到价格和数量，导致 trades.json 里被强平的
    标的「只买不卖」。这里把成交明细交回策略，成本与持仓天数由策略自己补。
    """
    _ensure()
    out = {k: list(v) for k, v in _ctx.last_preempt.items()}
    _ctx.last_preempt = {}
    return out


def msf_next_free_sid(exclude: Optional[Sequence[str]] = None, day: Any = None) -> Optional[str]:
    """按优先级返回**第一个既无持仓也无待信号**的腿 sid（低优先级者优先）。

    典型用途：宏观腿问「现在轮到我了吗」，不必自己列举所有更高优先级的腿。
    ``exclude`` 里的 sid 不参与（如排除自己）。
    """
    _ensure(_ctx.context)
    skip = set(str(x) for x in (exclude or ()))
    cands = [(int(a.get("priority", 1)), sid) for sid, a in _ctx.accounts.items()
             if sid not in skip and bool(a.get("enabled", True))]
    for _, sid in sorted(cands):
        if not msf_holds(sid, day=day):
            return sid
    return None


def msf_owner(security: Any) -> Optional[str]:
    """某标的当前归属的腿。"""
    _ensure(_ctx.context)
    return _ctx.owner.get(security)


# ============================================================
# 公开 API · 下单
# ============================================================
def _auto_preempt(sid: str) -> Dict[str, List[Dict[str, Any]]]:
    """买入前的自动抢占：清掉所有「优先级严格更低且处于占用」的腿。

    容器代策略做的动作 —— 策略只发买入信号，不关心谁占着资金，也不关心怎么清。
    同级不抢（同级并行靠虚拟账本各记各的）；更高优先级本来就会在 ``msf_ask`` 处挡住。
    清不掉（停牌 / 涨停）时照记 ``detain``，残留由 ``_usable`` 按实际现金夹紧，不重试。
    """
    me = _acc(sid)
    if me is None:
        return {}
    my_pri = int(me.get("priority", 0))
    day = _today_str()
    targets = []
    for other, acc in list(_ctx.accounts.items()):
        if other == sid or not acc.get("enabled", True):
            continue
        if int(acc.get("priority", 0)) >= my_pri:
            continue
        if _occupied_reasons(other, day):
            targets.append(other)
    if not targets:
        return {}
    return msf_preempt(sid, targets=targets, reason="高优先级买入", clear_reserve=True)


def _open(security: Any, value: float, sid: str, style: Any = None,
          incremental: bool = False, price: float = None):
    """买入收口：归属登记 + 账本记账。incremental=True 用 order_value（增量金额）。

    账本口径的腿（优先级开了同级并行）：委托发出即记账 —— 默认所有买入都成交
    进虚拟账本，真实成交几股不影响腿的持仓视图。``price`` 是信号参考价（账本
    记的买入价），缺省用委托价，再缺省记 0。
    """
    _ensure(_ctx.context)
    sid = str(sid)
    acc = _acc(sid)
    if acc is None:
        _log("error", f"[容器] 未知 sid={sid}，拒绝买入 {security}")
        return None
    if not acc.get("enabled", True):
        _log("warn", f"[容器] sid={sid} 已禁用，拒绝买入 {security}")
        return None
    # 2026-11-28：抢占内建在这里 —— 策略只喊买入，谁占着资金由容器清。
    # 放在归属冲突检查之前：被抢标的的 owner 要先释放，否则会误判 [冲突]。
    _auto_preempt(sid)
    if not _ctx.allow_shared:
        owner = _ctx.owner.get(security)
        if owner is not None and owner != sid:
            _log("warn", f"[冲突] {security} 已归属 {owner}，拒绝 {sid} 买入")
            return None

    # 2026-12-09：容器不再夹金额 —— 策略满额下单，能成交多少由交易接口撮合，
    # 拒单也交给接口（成交 0 股）。容器只负责归属登记与占用腿记账，不做资金判断。
    # 历史：2026-11-28 起这里做过两处夹紧 min(value, _usable+proceeds) → min(..., cash)，
    # 初衷是让日志金额与真实可用资金对得上（2021-11-01 宏观换仓时第二只只拿到
    # 1547.80 元）。但夹紧的副作用是多腿同时下单时，后腿只能吃前腿留下的整手残余
    # （2021-06-08 打板只成交 100 股 897 元），产生 100 股级幽灵仓位并污染占用腿判断。
    # 现在改为满额下单：谁先执行谁把现金用尽，残余由整手规则决定，不在容器化解。
    proceeds = float(_ctx.sell_proceeds.get(sid, 0.0))
    grant = float(value)
    if incremental:
        order = _order_value(security, grant, style)
    else:
        order = _order_target_value(security, grant, style)
    # 账本记账：委托发出（拿到订单对象）即记，不看真实成交几股。
    # 委托被平台直接拒绝（返回 None，如停牌/资金不足）时没有订单对象，不记。
    if order is not None and _phantom(sid):
        px = float(price) if price else _order_price(order)
        msf_vbook_add(sid, security, _today_str(), px)
    filled = _order_filled(order)
    if filled > 0:
        _register_owner(security, sid)
        # 成交即登记占用腿：之后更低优先级的腿看它就是「更高优先级占用」，
        # 同级并行腿只发自己的请求、不夺位（2026-12-04 用户口径）。
        _claim_occupier(sid)
        _log("info", f"[容器] 买入 {security} sid={sid} grant={grant:.2f} filled={filled} proceeds={proceeds:.2f}")
    else:
        _log("info", f"[买入未成交] {security} sid={sid} grant={grant:.2f}")
    return order


def msf_buy(security: Any, value: float, sid: str, style: Any = None,
            price: float = None):
    """统一买入（目标市值语义）。

    ``value`` = 期望持仓市值；实际下单额受容器额度夹紧（``msf_usable``）。
    适合「一只标的占一条腿」的场景；每只固定金额的多持仓腿用 ``msf_buy_amount``。

    账本口径的腿由本接口自动记账（见 ``_open``）：策略只发买入信号，
    是否走账本逻辑、记什么价，是容器内部的事。
    """
    return _open(security, value, sid, style, incremental=False, price=price)


def msf_buy_amount(security: Any, amount: float, sid: str, style: Any = None,
                   price: float = None):
    """增量买入（``order_value`` 语义）：在现有持仓上再加 ``amount`` 金额。

    多持仓腿（如打板每只固定金额）用这个，避免 ``msf_buy`` 的「目标市值」把已有持仓砍掉。
    账本口径的腿由本接口自动记账（见 ``_open``）。
    """
    return _open(security, amount, sid, style, incremental=True, price=price)


def _settle_vbook_on_close(sid: Any, security: Any, order: Any) -> None:
    """卖出信号后的账本结算（只在账本口径的腿上生效，2026-12-17 用户口径）。

    规则：
    - 该腿这只票**有真实持仓**：只有真卖出成功（全额成交）才销账；
      未成交/部分成交保留记录，下一时点随卖出信号重试。
    - **只有账本、没有真实持仓**（买入委托从未成交留下的账）：卖出信号
      发出即销账 —— 本来就没有真实仓可卖。
    """
    sid = str(sid)
    if not sid or not msf_vbook_has(sid, security):
        return
    if _pos_amount(security) > 0:
        if msf_fill_result(order, security)["is_full"]:
            msf_vbook_del(sid, security)
        return
    msf_vbook_del(sid, security)


def msf_sell(security: Any, value: float = 0.0, style: Any = None,
             sid: Any = None):
    """目标市值卖出；``value=0`` 等价全平（并清归属）。

    ``sid`` 是发卖出信号的腿。账本口径的腿（优先级开了同级并行）在全平
    （``value=0``）时由容器自动结算账本（见 ``_settle_vbook_on_close``）；
    不传则按归属表推断。部分卖出（``value>0``）不动账本 —— 账本记的是
    「这条腿持有这只票」，只要还留着仓就留着记录。
    """
    _ensure(_ctx.context)
    ledger_sid = str(sid) if sid else _ctx.owner.get(security)
    # 只有账本、没有真实持仓：全平信号无需真实下单，销账即完成
    if (ledger_sid and value <= 0 and _phantom(ledger_sid)
            and msf_vbook_has(ledger_sid, security)
            and _pos_amount(security) <= 0):
        msf_vbook_del(ledger_sid, security)
        return None
    sid = _ctx.owner.get(security)
    order = _order_target_value(security, float(value), style)
    filled = abs(_order_filled(order))
    if filled > 0 and sid:
        # 记在本腿名下：同一 bar 内它再买入时，这笔回款算它的可用额度。
        _ctx.sell_proceeds[sid] = float(_ctx.sell_proceeds.get(sid, 0.0)) + filled * _order_price(order)
    remaining = _pos_amount(security)
    if sid and filled > 0 and remaining <= 0:
        _unregister_owner(security)
    elif sid and filled > 0:
        _log("info", f"[卖出部分] {security} remaining={remaining} 保留归属 {sid}")
    if value <= 0 and ledger_sid:
        _settle_vbook_on_close(ledger_sid, security, order)
    return order


def msf_close(security: Any, sid: Any = None):
    """全平并清理归属。

    ``sid`` 是发卖出信号的腿（并行组的腿必传，账本结算要用）；不传则按
    归属表推断。账本口径的腿由容器在本函数内自动结算账本（见
    ``msf_sell`` / ``_settle_vbook_on_close``）：

    - 有真实持仓 → 真卖出成功才销账，未成交保留记录重试；
    - 只有账本没有真实持仓 → 不发真实单，卖出信号发出即销账。
    """
    _ensure(_ctx.context)
    order = msf_sell(security, 0.0, sid=sid)
    return order


# ============================================================
# 公开 API · 成交校验（v0.2.5：从策略侧上移）
# ============================================================
def msf_filled(order: Any) -> float:
    """订单成交数量（股/份，取绝对值）；``order`` 为空或取不到 → 0.0。"""
    return abs(_order_filled(order))


def msf_fill_result(order: Any, security: Any = None) -> Dict[str, Any]:
    """**成交校验唯一入口**：把「这笔单到底成没成」从策略手里收回来。

    为什么放在框架：``msf_buy``/``msf_close`` 本来就已经从平台订单对象拿到
    ``filled``/``amount``，策略再自己算一遍纯属重复；三个策略变体各抄一份
    （``_sell_filled``/``_log_sell_checked``/``_log_buy_checked`` 共 141 行），
    且 2026-11 的「假成交」事故正是策略侧判漏 filled=0 造成的
    （跌停/停牌时记了卖出日志和收益率，污染滚动胜率统计）。

    返回 dict（纯数据，可直接用于日志/判断）：

    ==========  =========================================================
    filled      成交数量（绝对值）
    requested   委托数量（绝对值；平台取不到为 0）
    remaining   ``security`` 当前持仓数量（未传 security 时为 0）
    price       成交价（``order.price``；取不到为 0）
    is_fill     ``filled > 0`` —— 有任何成交
    is_full     ``filled > 0`` 且（仓位已清零 或 ``filled >= requested``）
    is_partial  有成交但没成交完（还有剩余仓位）
    ==========  =========================================================

    用法::

        order = msf_close(sec)
        r = msf_fill_result(order, sec)
        if r["is_full"]:
            _log_trade(...)      # 只有真成交才记账
        elif r["is_partial"]:
            log.warning("部分成交，剩余 %s 股，下个时点重试" % r["remaining"])
    """
    filled = msf_filled(order)
    requested = abs(float(getattr(order, "amount", 0) or 0)) if order is not None else 0.0
    remaining = _pos_amount(security) if security is not None else 0.0
    price = float(getattr(order, "price", 0) or 0) if order is not None else 0.0
    is_full = bool(
        filled > 0 and (remaining <= 0 or (requested > 0 and filled >= requested))
    )
    return {
        "filled": filled,
        "requested": requested,
        "remaining": remaining,
        "price": price,
        "is_fill": filled > 0,
        "is_full": is_full,
        "is_partial": bool(filled > 0 and not is_full),
    }


# ============================================================
# 公开 API · 快照与归因
# ============================================================
def msf_sec_tradable_now(security: Any, min_zero_bars: int = 30, context: Any = None) -> bool:
    """此刻该标的是否已经开盘、能真正成交（防止给未复牌标的发废单）。

    为什么这个必须在框架里：跨境 ETF（如 513100 纳指）溢价率过高时，交易所会把它
    延迟到约 10:30 才复牌。这之前它的分钟 bar 是「价格冻结在昨收 + volume=0」，
    下单后果是：市价单 → ``status=canceled``、``filled=0``（静默白跑一趟）；
    限价单 → ``status=open``，一直挂着不成交（占着资金和归属）。
    实测 2026-01-05~10-30 共 197 次隔夜持仓卖出，42 次失败**全部**落在
    「当日首根非零量 bar 在 10:31」的交易日上，10:30 之前一次都没成过。
    任何买卖 ETF 的策略都会遇到，所以由容器统一拦，而不是每个策略各写一份。

    判据 =「当日从开盘到现在，一根非零量的 bar 都没有，且已经积累了足够多根
    全零 bar」。不硬编码证券代码、也不硬编码 10:30：将来新增的溢价停牌品种自动适用。

    ⚠ 两条踩过的坑（改动本函数前必读）：

    1. **不能写成「最近 N 根全零」**。2026-11-03 第一版就是这么写的（N=3），结果
       512890 红利低波 2021 年那种成交极稀疏的正常 ETF，连续几分钟 0 量就被判成
       「没开盘」：抄底清仓被跳过、宏观让路卖不掉，全区间回测直接大幅跑输基线。
       **稀疏成交 ≠ 未开盘。**
    2. **不能写成「当日有无非零量」一条**。09:30/09:31 那一刻当日只有 1-2 根 bar，
       全零是完全正常的（刚好那一分钟没成交），此时判负会把正常腿冻住。

    三个条件缺一不可：无任何非零量 + 全零 bar 数量够多 + 只认当日 bar。

    边界：
      - **只认当日的 bar**。否则 09:30 会读到前一交易日尾盘的量（非零），
        「没开盘」被误判成「已开盘」，判据直接失效。
      - 当日 bar 不足 ``min_zero_bars`` 根 → 判 True（证据不够，宁可白试一次）。
      - 当日一根 bar 都没有（数据缺失）→ 判 True，不冻住正常腿。
      - ``order`` 相关函数不可用（本地测试环境）→ 判 True。

    ⚠ 实现细节：**不要写 ``any(v > 0 for v in vols)``**。聚宽的
    ``from jqdata import *`` 会把内置 ``any`` 覆盖成 numpy.any，而
    ``np.any(生成器)`` 对任何生成器都返回 True（把生成器本身当成非空标量），
    判据会永远判「可交易」等于没写。2026-11-03 探针实测踩到。故这里用显式循环。
    """
    ctx = context if context is not None else _ctx.context
    if ctx is None:
        return True
    get_current_data = _find_platform_fn("get_current_data")
    attribute_history = _find_platform_fn("attribute_history")
    if get_current_data is None or attribute_history is None:
        return True

    try:
        if bool(getattr(get_current_data()[security], "paused", False)):
            return False
    except Exception:
        pass
    try:
        # 取满一个交易日（240 根 1m）才能覆盖「从开盘到现在」
        df = attribute_history(security, 241, "1m", ["volume"],
                               df=True, skip_paused=False, fq=None)
    except Exception:
        return True
    try:
        today = ctx.current_dt.date()
        vols = [float(v) for t, v in zip(list(df.index), list(df["volume"]))
                if _bar_date_of(t) == today]
    except Exception:
        return True
    if not vols:
        return True          # 当日尚无 bar：不判负，交给下单失败路径兜底
    has_volume = False
    for v in vols:
        if v > 0:
            has_volume = True
            break
    if has_volume:
        return True
    if len(vols) < min_zero_bars:
        return True          # 全零但样本太少（开盘头几十分钟）→ 证据不足，照常发单
    return False


def msf_snapshot() -> Dict[str, Any]:
    _ensure(_ctx.context)
    total = _total_value()
    out: Dict[str, Any] = {}
    for sid, acc in _ctx.accounts.items():
        used = _used_of(sid)
        nom = total * float(acc.get("ratio", 0.0))
        out[sid] = {
            "ratio": float(acc.get("ratio", 0.0)),
            "priority": int(acc.get("priority", 1)),
            "enabled": bool(acc.get("enabled", True)),
            "nominal": nom,
            "used": used,
            "excess": max(0.0, used - nom),
            "unused_nominal": max(0.0, nom - used),
            "usable": _usable(sid),
            "holdings": list(acc.get("holdings") or []),
        }
    out["_container"] = {
        "total_value": total,
        "available_cash": _available_cash(),
        "used_all": sum(_used_of(s) for s in _ctx.accounts),
        "idle_pool": _idle_pool(total),
        "occupier": _occupier(),
        "owner": dict(_ctx.owner),
        "router_mode": _ctx.router_mode,
        "version": __version__,
    }
    return out


def msf_record(context=None, verbose: bool = False) -> Dict[str, Dict[str, float]]:
    """盘后按归属归因（可选 run_daily）；尝试聚宽 record()。

    日志（2026-10-30 改）：
    - 默认**每天一行汇总**，零仓位腿折叠成 `空仓腿=...` 后缀；
    - ``verbose=True`` 恢复逐腿一行（`[归因] SID 收益=..% used=.. cost=.. pnl=..`）。
    逐腿一行在互斥容器里每天 2 行恒为 ``收益=0.00% used=0.00 pnl=0.00``，纯噪声。

    收益率口径（v0.2.5 修）：
    ``return_pct = pnl / cost_basis``，其中 ``cost_basis = 持仓市值 − 浮盈``。
    v0.2.4 及以前用 ``starting_cash * ratio`` 作分母，而互斥腿 ratio 恒为 1.0，
    等于拿整个账户初始本金当每条腿的分母 —— 输出的是「贡献度」而非收益率，
    会打出 ``BOTTOM=-258.93%`` 这类不可能的数值（全期 14% 条目 |收益率|>100%）。
    旧口径保留在 ``pnl_pct_of_start`` 字段里。

    ⚠ 这是**当前持仓的浮动收益率**：容器不记已实现盈亏（平仓收益不回流此处），
      一只腿清仓再入场时 cost_basis 会重置，因此它不是「该腿生涯总收益」。
      要看生涯总收益请用 ``[盘后]`` 总资产差分或策略侧的分腿 P&L 统计。
    """
    if context is not None:
        _bind_context(context)
    _ensure(_ctx.context)
    starting_cash = _starting_cash()
    result: Dict[str, Dict[str, float]] = {}
    record_fn = None
    try:
        frame = inspect.currentframe()
        while frame is not None:
            fn = frame.f_globals.get("record")
            if callable(fn):
                record_fn = fn
                break
            frame = frame.f_back
    except Exception:
        record_fn = None
    if record_fn is None:
        try:
            from jqdata import record as record_fn  # type: ignore
        except Exception:
            record_fn = None

    for sid, acc in _ctx.accounts.items():
        ratio = float(acc.get("ratio", 0.0))
        if ratio <= 0:
            continue
        start = starting_cash * ratio
        pnl = 0.0
        for sec, o in _ctx.owner.items():
            if o != sid:
                continue
            pos = _get_position(sec)
            if pos is None:
                continue
            price = float(getattr(pos, "price", 0) or 0)
            avg = float(getattr(pos, "avg_cost", 0) or 0)
            amt = float(getattr(pos, "total_amount", 0) or 0)
            pnl += (price - avg) * amt
        used = _used_of(sid)
        # v0.2.5 修分母：收益率 = 浮盈 / 该腿自己的成本基准。
        # 旧公式 start = starting_cash * ratio，而互斥腿 ratio 恒为 1.0，
        # 等于拿「整个账户初始本金」当每条腿的分母 —— 算出来的其实是「浮盈占初始本金的
        # 贡献度」，不是收益率。所以日志里出现过 BOTTOM=-258.93%、MACRO=+219.14%
        # 这类不可能的数字（全期 14% 的归因条目 |收益率|>100%）。
        # 正确口径：cost_basis = 当前市值 − 浮盈 = 这些持仓的成本。
        # ⚠ 注意这是「当前持仓的浮动收益率」。容器不记已实现盈亏（卖出后的收益不回流
        #   这一项），所以一只腿清仓再入场时成本基准会重置，它不是「该腿生涯总收益」。
        cost_basis = used - pnl
        if cost_basis > DEFAULT_EPS:
            ret = pnl / cost_basis * 100.0
        else:
            cost_basis = 0.0
            ret = 0.0
        equity = start + pnl
        result[sid] = {
            "starting": start,
            "equity": equity,
            "pnl": pnl,
            "cost_basis": cost_basis,
            "return_pct": ret,
            "pnl_pct_of_start": (pnl / start * 100.0) if start > 0 else 0.0,
            "used": used,
        }
        if verbose:
            _log("info", f"[归因] {sid} 收益={ret:.2f}% used={used:.2f} "
                         f"cost={cost_basis:.2f} pnl={pnl:.2f}")
        if record_fn is not None:
            try:
                record_fn(**{f"策略{sid}": round(ret, 2)})
            except Exception as e:
                _log("debug", f"[归因] record() 失败: {e}")

    if not verbose and result:
        active, idle = [], []
        owned = set(_ctx.owner.values())   # 有归属持仓的腿一律视为在仓
        for sid, row in result.items():
            used = float(row.get("used", 0.0) or 0.0)
            pnl = float(row.get("pnl", 0.0) or 0.0)
            ret = float(row.get("return_pct", 0.0) or 0.0)
            cost = float(row.get("cost_basis", 0.0) or 0.0)
            # 零仓位且零盈亏 = 该腿空仓（互斥容器里常态），折叠
            if sid not in owned and abs(used) < 1e-9 and abs(pnl) < 1e-9:
                idle.append(sid)
            else:
                active.append(f"{sid}={ret:+.2f}%(pnl={pnl:+.2f} "
                              f"cost={cost:.2f} used={used:.2f})")
        line = "[归因] " + (" ".join(active) if active else "无持仓腿")
        if idle:
            line += " | 空仓腿=" + ",".join(idle)
        _log("info", line)
    return result


# ============================================================
# 公开 API · 模式路由（可选，用于互斥腿）
# ============================================================
def msf_router_init(default_mode: str, mode_priority: Optional[Dict[str, int]] = None) -> None:
    _ctx.router_default = default_mode
    _ctx.router_mode = default_mode
    _ctx.router_priority = dict(mode_priority or {default_mode: 0})
    _persist_spec(_spec_from_state())


def msf_router_mode() -> Optional[str]:
    return _ctx.router_mode


def msf_is_mode(mode: str) -> bool:
    return _ctx.router_mode == mode


def msf_router_request(mode: str, force: bool = False, guard: Optional[Callable[[], bool]] = None) -> bool:
    """请求切到 mode。``guard`` 返回 False 则拒绝（如「持有期锁」）。"""
    if mode == _ctx.router_mode:
        return True
    if guard is not None:
        try:
            if not guard():
                _log("warn", f"[模式] guard 拒绝切换 {_ctx.router_mode} -> {mode}")
                return False
        except Exception as e:
            _log("warn", f"[模式] guard 异常，拒绝切换 {_ctx.router_mode} -> {mode}: {e}")
            return False
    cur_p = int(_ctx.router_priority.get(_ctx.router_mode or "", 0))
    new_p = int(_ctx.router_priority.get(mode, 0))
    if force or new_p >= cur_p:
        _ctx.router_mode = mode
        _log("info", f"[模式] 切换 -> {mode}")
        return True
    _log("warn", f"[模式] 拒绝切换 {_ctx.router_mode}(p{cur_p}) -> {mode}(p{new_p}) 优先级不足")
    return False


def msf_router_release(mode: Optional[str] = None) -> None:
    if mode is None or _ctx.router_mode == mode:
        _ctx.router_mode = _ctx.router_default


# ============================================================
# import 即接入（对齐 jqtool：仅策略环境做轻量探测，不做资金初始化）
# ============================================================
def _auto_probe_on_import() -> None:
    """非聚宽环境（pytest/本地）直接返回；策略环境仅打版本日志。"""
    try:
        frame = inspect.currentframe()
        frame = frame.f_back if frame is not None else None
        while frame is not None:
            gl = frame.f_globals
            if "order_target_value" in gl or "jqdata" in gl or "write_file" in gl:
                _log("info", f"[容器] jqmsf v{__version__} 已加载（需 msf_init 后才启用）")
                return
            if "initialize" in gl and ("log" in gl or "run_daily" in gl):
                _log("info", f"[容器] jqmsf v{__version__} 已加载（需 msf_init 后才启用）")
                return
            frame = frame.f_back
    except Exception:
        pass


_auto_probe_on_import()
