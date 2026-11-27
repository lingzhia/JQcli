"""聚宽策略进程内基础库:日志同步 / 飞书通知 / 运行期钩子。

交易能力不在本模块 —— 由同目录的 jqtrade 提供。上传聚宽时:
  - 本文件就叫 jqtool.py;
  - 交易桥本地有四份(jqtrade_qmt.py 大 QMT / jqtrade_mini.py mini QMT /
    jqtrade_ths.py 同花顺 / jqtrade_zx.py 中信证券),
    **四选一**改名为 jqtrade.py 一起上传。

import 阶段行为:
  1. jqtrade 存在 → 导入它,把它的 __all__ 名字注入本模块,策略侧
     `from jqtool import *` / get_asset() / check_qmt_jq_sync() 与拆分前一致;
  2. jqtrade 不存在(只传了 jqtool.py)→ 这些名字**不存在**。调用即 NameError,
     显式 `from jqtool import get_asset` 即 ImportError。让"缺交易桥"在启动期
     就暴露,而不是拿到一个静默返回 None 的占位实现。

日志说明:
  - import 阶段只装日志同步(log/print 包装),trade_mode 默认 off,order_* 不会被装饰;
  - 首次取得 context 后独立安装 on_strategy_end 自动 flush;
  - is_sim_trade 或 trade_mode='test' 时包装 send_message(双通道);
  - 策略侧在 initialize 里调 enable_trade_mode("live") / ("test") 显式启用交易模块。

非策略模块上下文(如 pytest / JQCLI 客户端)跳过 auto-setup,
避免 HTTP 探测 QMT 服务端 / 改 sys.stdout / 包装 log 等副作用波及测试与工具。
"""

import atexit
import collections
import hashlib
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from functools import wraps
from urllib.error import URLError


# 公开 API 白名单:from jqtool import * 时仅导出 __all__ 列出的名字。
# 交易函数(get_asset / get_positions / get_orders / get_trades / check_qmt_jq_sync)
# 不在下面手写的列表里 —— 它们在模块末尾 import 到 jqtrade 成功后由
# _inject_trade_api() 追加。没有交易桥时这些名字不存在。
__all__ = [
    "enable_trade_mode",   # 切换 trade_mode 三态 (off/test/live)
    "send_feishu",         # 飞书通知
]

# setup_quant / force_flush_log / is_sim_trade / push_order 等都在本模块定义,
# 但**不**在 __all__ 里:策略侧不需要 import * 拿到它们(顶层 auto-setup 已装日志,
# on_strategy_end wrapper 的 try/finally 兜底 flush);显式点名 import 仍然可用。
# 历史:2026-07-12 setup_quant / force_flush_log / is_sim_trade 从 __all__ 移除;
#      2026-07-13 push_order_value 合并进 push_order。


# 交易桥模块对象:import jqtrade 成功后由模块末尾赋值,失败保持 None。
# 本模块只在本文件内用它转发装饰器安装 / send_message 包装;
# 策略侧永远不直接碰这个对象。
_trade = None
# 没装交易桥时"send_message 未包装"只提示一次 —— _install_runtime_hooks 每条日志都会跑,不打标记会刷屏。
_trade_bridge_missing_logged = False

# 2026-07-13: setup_quant 从 __all__ 移除 —— 不再暴露给策略侧(策略不再 import / 调用),
# 改为 enable_trade_mode("live"/"test") 显式启用交易模块;off 是默认不需调用.
# 函数本身仍 defined,供 jqtool 模块底部 auto-setup 与 enable_trade_mode 间接调用.
# 2026-07-12: force_flush_log 从 __all__ 移除 —— 策略不必再手动 flush,
# on_strategy_end wrapper 的 try/finally 兜底自动调用 force_flush_log.
# 函数本身仍 defined,供 wrapper / 调试场景使用,但不再通过 import * 暴露给策略.
# 2026-07-12: is_sim_trade 从 __all__ 移除 —— 策略侧直接读 context.run_params.type,
# 函数本身仍 defined,供装饰器 / check_qmt_jq_sync 内部判断环境.
# 2026-07-12: push_order / push_order_value / push_send_message 三个装饰器从 __all__ 移除
# 2026-07-13: push_order_value 合并进 push_order,按 func.__name__ 分支覆盖 6 种 order_* 签名
# —— 它们是内部包装器；order_* 由 enable_trade_mode 安装，send_message 由运行环境安装。
# 函数本身仍 defined,供内部安装流程调用。


# ============================================================
# 日志同步状态（LogContext）
# ============================================================

class LogContext:
    """运行时状态容器：日志同步 + trade_mode 控制。

    模块级默认实例 _default_ctx 作为"全局单例"行为保留（向后兼容
    函数式 API：get_asset/get_positions/get_orders/get_trades 仍可用）。

    字段语义:
      log_name: 当前策略日志文件名（不含路径）
      write_func: 聚宽研究环境 write_file 函数引用
      buffer / buffer_bytes / buffer_size / buffer_size_bytes: 日志缓冲
        + 字节计数器（O(1) 阈值检查）+ flush 阈值
      context: 首次日志/initialize 调用时从运行栈取得的策略 context
      log_obj: 聚宽 log 对象（setup_quant 包装日志方法时持有）
      runtime_hooks_installed: 旧总开关字段(已废弃,各 hook 改用自身幂等
        标记).保留字段以兼容外部读取,不再作为门控条件。
        "test" 只在回测里装装饰器并真转发(验证整条链路),模拟盘里自动降级
        回 off 一条不发;"live" 仅 sim_trade 装饰。
        enable_trade_mode 在 initialize(context) 调用时完成安装决策。
      initialized: setup_quant 是否已调用（防重复初始化）
      buffer_lock: 保护 buffer / buffer_bytes 读写,跨线程安全
    """

    def __init__(self):
        self.log_name = ""
        self.write_func = None
        self.buffer = []
        self.buffer_bytes = 0
        self.buffer_size = 100
        self.buffer_size_bytes = 10240
        self.context = None
        self.log_obj = None
        self.runtime_hooks_installed = False
        self.trade_mode = "off"
        self.initialized = False
        self.buffer_lock = threading.Lock()


_default_ctx = LogContext()


# ============================================================
# 飞书 token 缓存（FeishuTokenCache）
# ============================================================

class FeishuTokenCache:
    """tenant_access_token 缓存（飞书默认 7200s,提前 5 分钟刷新避免边界过期）。

    模块级默认实例 _feishu_cache 作为"全局单例"行为保留。
    仅 _get_tenant_access_token 读写这两个字段,其他模块不直接访问。
    """

    def __init__(self):
        self.token = ""
        self.expires_at = 0.0


_feishu_cache = FeishuTokenCache()

# ============================================================
# 交易模式（trade_mode）
# ============================================================
# 控制交易模块装饰器是否安装 + QMT 转发决策。
# 默认 "off" —— 策略不主动调 enable_trade_mode 就完全跳过 order_* 装饰。
# 策略侧在 initialize(context) 里调 enable_trade_mode("live") / ("test") 显式启用。
# 也可在策略文件顶部 import 前 `from jqtool import TRADE_MODE; TRADE_MODE = "live"` 改默认值。
TRADE_MODE = "off"

# 飞书 OpenAPI 消息发送配置（自建应用 im/v1/messages 路线）
# 应用凭证: 去 https://open.feishu.cn/app 创建应用,获取 cli_xxx + app_secret
# 接收方: 个人填 open_id(ou_xxx), 群填 chat_id(oc_xxx)
# 不填则 send_feishu 静默 return False,不影响策略运行
FEISHU_APP_ID = "cli_0000000000000000"
FEISHU_APP_SECRET = "feishu_app_secret_placeholder"
FEISHU_RECEIVE_ID = "oc_00000000000000000000000000000000"
FEISHU_RECEIVE_ID_TYPE = "chat_id"   # oc_ 开头是 chat_id

class _NullLog:
    """setup 之前的占位 log：吞掉所有日志调用，避免 log 还是 None 时 AttributeError。

    import 阶段 setup_quant 可能拿不到聚宽 log(非策略上下文 / 调用栈太浅),
    这时所有 log.debug 都会崩在 None 上。setup_quant 拿到真 log 后整体替换。
    """

    def __getattr__(self, name):
        def _noop(*args, **kwargs):
            return None
        return _noop


log = _NullLog()


def _ensure_log_levels(log_obj):
    """保证 log 上有模块会用到的每一级方法，缺的补到别的级上去。

    聚宽官方文档只列了 `log.error / log.warn / log.info / log.debug`，
    **没有 `log.warning`**。但 `warning` 是 Python logging 的标准写法，模块里一直在用，
    万一哪天聚宽那份 log 对象变了，打日志本身会抛 AttributeError —— 而告警恰恰是在
    数据出问题时才打的，于是「发现异常」这一步反而把策略打断。

    显式抹平：缺 `warning` 就指向 `warn`，缺 `warn` 就指向 `warning`，两个都没有就退到
    `info`（宁可级别降一点，也不能因为打日志而崩）。只补缺的，不动原本的实现。

    **必须在级别包装循环之后调用**（见 setup_quant）：先补后包装的话，补出来的别名
    指向未包装的原方法，warning 级日志会漏掉日志同步。
    """
    if log_obj is None:
        return
    if not hasattr(log_obj, "warning") and hasattr(log_obj, "warn"):
        try:
            setattr(log_obj, "warning", getattr(log_obj, "warn"))
        except Exception:
            pass
    if not hasattr(log_obj, "warn") and hasattr(log_obj, "warning"):
        try:
            setattr(log_obj, "warn", getattr(log_obj, "warning"))
        except Exception:
            pass
    for name in ("warning", "warn"):
        if not hasattr(log_obj, name) and hasattr(log_obj, "info"):
            try:
                setattr(log_obj, name, getattr(log_obj, "info"))
            except Exception:
                pass


# ============================================================
# 日志工具函数
# ============================================================

def _flush_buffer():
    """将缓存中的日志写入文件。

    setup_quant 不再预生成 log_name,首次 flush 时懒生成:
      - log_name 为空 + 能拿 context → 生成 log_name + 写入
      - log_name 为空 + 拿不到 context → 持有 buffer 等下次 flush
        (罕见:策略 initialize 跑之前 buffer 就满了 100 条或 10240 字节)
    写入失败时保留 _default_ctx.buffer 内容(等下次 flush / _add_to_buffer 阈值重试),
    同时 log.debug 一行警告 —— 不能让日志默默丢失 + 用户毫无线索。
    """
    error = None
    with _default_ctx.buffer_lock:
        if not _default_ctx.buffer or not _default_ctx.write_func:
            return
        if not _default_ctx.log_name:
            # 首次 flush:尝试懒生成 log_name
            ctx = _default_ctx.context or _find_context_from_stack()
            if ctx is None:
                # 拿不到 context 时不写盘,持有 buffer 等下次 flush
                return
            _default_ctx.log_name = _generate_log_name(ctx)
            _default_ctx.context = ctx
        content = "".join(_default_ctx.buffer)
        try:
            _default_ctx.write_func(f"logs/{_default_ctx.log_name}.log", content, append=True)
        except Exception as e:
            error = e
        else:
            _default_ctx.buffer = []
            _default_ctx.buffer_bytes = 0

    if error is not None:
        log.debug(f"[日志同步失败] _flush_buffer 写入失败: {error}; buffer 保留等待重试")


def _add_to_buffer(entry):
    """添加日志到缓存，达到阈值时写入文件"""
    with _default_ctx.buffer_lock:
        _default_ctx.buffer.append(entry)
        _default_ctx.buffer_bytes += len(entry)
        should_flush = (
            len(_default_ctx.buffer) >= _default_ctx.buffer_size
            or _default_ctx.buffer_bytes >= _default_ctx.buffer_size_bytes
        )
    if should_flush:
        _flush_buffer()


def _resolve_runtime_context():
    """延迟抓完整 context,并懒生成 log_name。

    setup_quant 阶段栈里还没有 initialize(context) 的栈帧,
    _find_context_from_stack() 拿不到带 run_params 的 ctx,
    _default_ctx.context=None + log_name=""。

    这里每次被 _get_timestamp() / _add_to_buffer() 调用时,如果
    _default_ctx.context 还是 None,就重新查栈。**策略 initialize 里
    第一行 log.info(或 print)时**,栈里 engine._load → loader.load →
    user_code.initialize 的 context 已经带 run_params,这里就把 ctx
    缓存进 _default_ctx.context,同时把 _default_ctx.log_name 从 ""
    懒生成为真名（_flush_buffer 同样会触发懒生成,这里是更早的入口）。

    效果:
    - setup_quant 阶段不浪费一次占位生成
    - buffer 永远只在真名文件下累积
    - on_strategy_end / atexit flush 时写入的就是真名文件
    - 顺手把 context 缓存好,后续 check_qmt_jq_sync 等少查一次栈

    本函数只负责获取并缓存运行时 context,并懒生成 log_name。
    enable_trade_mode("live") 也复用它在 initialize(context) 调用栈中取得完整 context。

    每次都尝试 _install_runtime_hooks —— 早期调用时策略模块 globals 还没装完
    所有 def,各 hook 自身幂等标记(_jq_log_flush_wrapped /
    _push_send_message_wrapped)保证反复调用安全,后续栈扫描会补装漏的。
    """
    if _default_ctx.context is not None:
        _install_runtime_hooks(_default_ctx.context)
        return _default_ctx.context
    ctx = _find_context_from_stack()
    if ctx is not None:
        _default_ctx.context = ctx
        if not _default_ctx.log_name:
            _default_ctx.log_name = _generate_log_name(ctx)
        _install_runtime_hooks(ctx)
    return ctx


def _get_timestamp():
    """获取时间戳,优先使用回测模拟时间

    import 阶段 setup_quant 拿不到 context(_find_context_from_stack() 在 import
    时栈里还没有 initialize(context)),这里加 fallback: context 为 None 时
    重新查栈,initialize 之后调用就能拿到。
    """
    ctx = _resolve_runtime_context()
    if ctx is None:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if hasattr(ctx, 'current_dt'):
        # 聚宽 current_dt 通常是 datetime，但测试替身/非策略上下文里可能是别的东西
        # (字符串、mock 对象)。strftime 失败就退回真实时间，不能因为打日志而崩。
        try:
            return ctx.current_dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _format_log_filename(mode, run_time, start_date, end_date, starting_cash):
    """按 mode 拼回测类日志文件名。

    格式:{mode}_{run_time}_{start_date}_{end_date}_{starting_cash}
    - mode='backtest':  backtest_{run_time}_{start}_{end}_{cash}  (回测 + off/live)
    - mode='test':      test_{run_time}_{start}_{end}_{cash}      (回测 + test,2026-07-18 新增)

    注意:本函数只服务回测类路径。sim/simreal 模式走 _get_or_create_cached_log_name,
    不经过本函数(其格式更短:sim_{runtime} / simreal_{runtime})。

    Args:
        mode: 'backtest' 或 'test'
        run_time: YYYYMMDD_HHMM 字符串
        start_date / end_date / starting_cash: 见 _generate_log_name
    """
    return f"{mode}_{run_time}_{start_date}_{end_date}_{starting_cash}"


def _generate_log_name(context):
    """生成日志文件名。

    命名规则矩阵(2026-07-18 立):
      - 回测 + off/live:  backtest_{runtime}_{start}_{end}_{cash}
      - 回测 + test:      test_{runtime}_{start}_{end}_{cash}      (test 模式每次回测独立)
      - 模拟 + off/test:  sim_{runtime}     (g.jqtool_log_name 跨天复用)
      - 模拟 + live:      simreal_{runtime} (g.jqtool_log_name_real 跨天复用,与 sim 缓存独立)

    历史变更:
      - 2026-07-12: 只有 backtest / sim 两种命名
      - 2026-07-18: 新增 test 模式在回测下用 test_ 前缀(便于 jqcli 匹配),
                    sim+live 改用 simreal_ 前缀(避免与 sim off/test 的共享文件语义冲突)

    Args:
        context: 聚宽策略 context

    Returns:
        形如 backtest_20260712_1430_2026-01-01_2026-06-30_100000
        或 test_20260712_1430_2026-01-01_2026-06-30_100000
        或 sim_20260718_1049
        或 simreal_20260718_1049
        的文件名(不含路径)。
    """
    is_sim = is_sim_trade(context)
    mode = _default_ctx.trade_mode

    if is_sim:
        # 模拟交易环境:sim_{runtime} 或 simreal_{runtime},都跨天复用
        if mode == "live":
            return _get_or_create_cached_log_name("simreal", "jqtool_log_name_real")
        return _get_or_create_cached_log_name("sim", "jqtool_log_name")

    # 回测环境:每次回测独立,带 run_time + start_date + end_date + starting_cash
    run_time = datetime.now().strftime('%Y%m%d_%H%M')
    prefix = "test" if mode == "test" else "backtest"

    if context is not None:
        start_date = context.run_params.start_date if hasattr(context.run_params, 'start_date') else 'init'
        end_date = context.run_params.end_date if hasattr(context.run_params, 'end_date') else 'init'
        starting_cash = int(context.portfolio.starting_cash) if hasattr(context.portfolio, 'starting_cash') else 'init'
    else:
        # import 阶段 context 还没到,fill init 占位
        start_date = end_date = starting_cash = 'init'

    return _format_log_filename(prefix, run_time, start_date, end_date, starting_cash)


# 模拟交易模式模块级 fallback(测试/非策略上下文下,g 不可用时复用)
# 2026-07-18 拆成两个:sim 仍用 _sim_log_name_cache(向后兼容),simreal 新增 _simreal_log_name_cache
_sim_log_name_cache = None
_simreal_log_name_cache = None


def _get_or_create_cached_log_name(prefix, cache_attr):
    """模拟交易模式从 g.{cache_attr} 读/写日志名,跨天复用。

    Args:
        prefix: 文件名前缀,"sim" 或 "simreal"
        cache_attr: g 上的属性名,"jqtool_log_name" 或 "jqtool_log_name_real"

    优先级:
      1. g.{cache_attr}(JQ 策略模块 globals,跨进程持久化)—— 命中直接返回
      2. 模块级 _{prefix}_log_name_cache(测试场景)—— 命中直接返回
      3. 首次生成 {prefix}_{runtime} + 写入 g + 写入模块 cache

    runtime 格式: YYYYMMDD_HHMM(首次启动时间快照)
    """
    global _sim_log_name_cache, _simreal_log_name_cache
    module_cache = _simreal_log_name_cache if prefix == "simreal" else _sim_log_name_cache

    g = _find_from_stack('g')

    if g is not None:
        cached = getattr(g, cache_attr, None)
        if cached:
            # g 已有缓存(跨天启动场景) → 复用
            return cached
        # 首次生成 → 写入 g
        runtime = datetime.now().strftime('%Y%m%d_%H%M')
        log_name = f"{prefix}_{runtime}"
        try:
            setattr(g, cache_attr, log_name)
        except (AttributeError, TypeError):
            # g 是只读/不支持属性赋值 → 退到模块级 cache
            pass
        else:
            # 同步写入模块 cache
            if prefix == "simreal":
                _simreal_log_name_cache = log_name
            else:
                _sim_log_name_cache = log_name
            return log_name

    # g 不可用 → 模块级 fallback(测试场景,同进程内复用)
    if module_cache:
        return module_cache
    runtime = datetime.now().strftime('%Y%m%d_%H%M')
    log_name = f"{prefix}_{runtime}"
    if prefix == "simreal":
        _simreal_log_name_cache = log_name
    else:
        _sim_log_name_cache = log_name
    return log_name


# 向后兼容别名(2026-07-18 前 _generate_log_name 直接调 _get_or_create_sim_log_name)
def _get_or_create_sim_log_name():
    """向后兼容别名:等价于 _get_or_create_cached_log_name("sim", "jqtool_log_name")。"""
    return _get_or_create_cached_log_name("sim", "jqtool_log_name")


# ============================================================
# 装饰器工厂（日志包装）
# ============================================================

def _log_decorator(level, original_method):
    """日志方法装饰器。

    接受 *args, **kwargs 透传给原版 log 方法 —— 兼容聚宽 log 偶尔接的
    extra= 等 Python logging 标准 kwargs。**剥离 exc_info / stack_info**
    两个 stdlib 专属 kwargs（log.exception 内部会塞 exc_info=True），JQ 的
    log 对象不支持,透传会 TypeError。
    """
    @wraps(original_method)
    def wrapper(*args, **kwargs):
        _resolve_runtime_context()
        msg = args[0] if args else ""
        timestamp = _get_timestamp()
        log_entry = f"[{timestamp}] [{level.upper()}] {str(msg)}\n"
        _add_to_buffer(log_entry)
        # JQ log 不支持 exc_info/stack_info:Python logging.exception() 内部
        # 会调 log.error(msg, exc_info=True),必须剥离否则 TypeError。
        kwargs.pop("exc_info", None)
        kwargs.pop("stack_info", None)
        return original_method(*args, **kwargs)
    return wrapper


# ============================================================
# StdoutWriter（捕获 print）
# ============================================================

class StdoutWriter:
    """stdout 代理，捕获 print 输出。

    不持 log_name：写哪个文件由 _flush_buffer 懒生成 log_name 后决定，
    这个代理只负责按格式塞进 buffer + 把原文写回真实 stdout。
    """

    def __init__(self, write_func):
        self._write_func = write_func
        self._original = sys.stdout

    def write(self, message):
        if message.strip():
            _resolve_runtime_context()
            timestamp = _get_timestamp()
            log_entry = f"[{timestamp}] [PRINT] {message}"
            _add_to_buffer(log_entry)
        self._original.write(message)

    def flush(self):
        self._original.flush()

    def __getattr__(self, name):
        return getattr(self._original, name)


# ============================================================
# 辅助函数
# ============================================================

def _find_context_from_stack():
    """从调用栈向上查找带 run_params 的 context 对象"""
    for depth in range(2, 12):
        try:
            frame = sys._getframe(depth)
            ctx = frame.f_locals.get("context")
            if ctx is not None and hasattr(ctx, 'run_params'):
                return ctx
        except (ValueError, AttributeError):
            continue
    return None


def _find_from_stack(name, skip_self=False):
    """从调用栈向上查找指定名字的全局对象。

    skip_self=True 时跳过本模块自身的 frame —— 找 `send_message` 这类
    本模块也定义了的名字时必须用,否则拿到的是本模块的版本,形成回环。
    """
    my_globals = globals() if skip_self else None
    for depth in range(1, 64):
        try:
            frame = sys._getframe(depth)
            if my_globals is not None and frame.f_globals is my_globals:
                continue
            obj = frame.f_globals.get(name)
            if obj is not None:
                return obj
        except (ValueError, AttributeError):
            continue
    return None


def send_message(msg, *args, **kwargs):
    """统一 send_message 入口，jqtool 内部发消息都走这里。

    委托给策略 globals 里的 send_message（已被 push_send_message 装饰，
    自动附加飞书通道）。jqtool 不持有 send_message，每次从调用栈临时找。
    异常全部吞掉,与 push_send_message 装饰器一致 —— 双通道分成败不影响主流程。

    **扫栈细节**：本模块 globals 里也有 `send_message`(指向本函数自身),
    不跳过自己的 frame 就会拿到它再调它,无限递归。所以用
    `_find_from_stack('send_message', skip_self=True)` 只扫策略模块。
    单测里 _find_from_stack 被 patch 时,fn 一般是 mock_send,直接走第一路径。

    **TypeError 重试**：策略模块的原生 send_message 可能只接受一个参数
    (聚宽注入的版本签名就是 (msg)),而本模块内部会带 extra 参数调用。
    遇到 TypeError 且确有额外参数时,只传正文重试一次。

    Returns:
        bool: True=已发出, False=策略 globals 无 send_message 或抛异常
    """
    fn = _find_from_stack('send_message', skip_self=True)
    if fn is None or fn is send_message:
        # 第二道防线:skip_self 只跳过本模块的 frame,防不住「策略 globals 里
        # 存的恰好就是本函数」这种间接自引用(比如用户手写 send_message = jqtool.send_message)。
        log.debug(f"[send_message] 不可用(策略 globals 无 send_message),仅写日志: msg={str(msg)[:50]}...")
        return False
    try:
        fn(msg, *args, **kwargs)
        return True
    except TypeError as e:
        if not (args or kwargs):
            log.warning(f"[send_message] 调用失败: {e}; 告警未发出")
            return False
        log.debug(f"[send_message] 原生函数不接受额外参数({e}),改用只传正文重试")
        try:
            fn(msg)
            return True
        except Exception as e2:
            log.warning(f"[send_message] 调用失败: {e2}; 告警未发出: msg={str(msg)[:80]}")
            return False
    except Exception as e:
        # 原来是 log.debug —— 消息没发出去算真故障,降级到 debug 等于静默丢告警
        log.warning(f"[send_message] 调用失败: {e}; 告警未发出: msg={str(msg)[:80]}")
        return False


def _walk_caller_frames():
    """从调用栈向上产出每个栈帧的 (globals_dict, module_name)。

    用于 setup_quant 找策略模块的 globals(策略模块会在 globals 里定义 order / send_message
    等函数,调用方据此判断)。每个 yield 是独立的栈帧,调用方按需筛选 + break。
    """
    for depth in range(1, 64):
        try:
            frame = sys._getframe(depth)
            globals_dict = frame.f_globals
            yield globals_dict, globals_dict.get('__name__', '')
        except (ValueError, AttributeError):
            continue



# ============================================================
# HTTP 通用层
# ============================================================

def _http_post(url, *, payload=None, headers=None, method="POST",
               timeout=5.0, success_code=0):
    """统一 HTTP 调用层,抽取 QMT / 飞书 5 处重复的 urllib + json + 异常处理模板。

    负责:
    - urllib.request.Request 构造(POST/GET)
    - urlopen + 超时控制
    - JSON 解析 + UTF-8 decode
    - 业务 code 字段检查
    - 异常统一 log.debug

    不负责:
    - 响应 body 业务字段提取(QMT envelope 剥层、飞书 msg_id 取值)
      —— 这部分各调用方逻辑差异大,留在 caller 处理

    Args:
        url: 完整 URL
        payload: dict 形式 body(自动 json.dumps + ensure_ascii=False + encode utf-8)。
                 GET 请求传 None。
        headers: 自定义 headers(与默认 Content-Type 合并,自定义值优先)
        method: HTTP 方法,默认 POST
        timeout: 超时秒数,默认 5
        success_code: 业务成功 code 值。QMT 用 200,飞书用 0。

    Returns:
        (success: bool, body: dict | None)
        success=True  表示业务 code == success_code,body 是响应 JSON
        success=False 表示业务失败 / 网络异常 / 响应非 JSON,body 可能是 None
    """
    final_headers = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        final_headers.update(headers)

    if payload is None:
        data = None
    else:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=final_headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if body.get("code") == success_code:
                return True, body
            log.debug(f"[HTTP业务拒绝] {method} {url} body={body}")
            return False, body
    except Exception as e:
        log.debug(f"[HTTP异常] {method} {url} 异常: {e}")
        return False, None


def is_sim_trade(context=None):
    """检测当前是否为 sim_trade（实盘/模拟）环境。

    Args:
        context: 可选 context 对象；传值时直接读 run_params.type（推荐用于调用方已有 ctx 的场景，
                 避免 stack 检测的脆弱性 —— 要求参数名必须叫 "context" 才能被找到）。
                 不传时走 _default_ctx.context 缓存（_resolve_runtime_context 兜底扫栈），
                 与 check_qmt_jq_sync / _extract_pindex 走同一 ctx 入口。
    """
    if context is not None:
        run_type = getattr(getattr(context, 'run_params', None), 'type', None)
        return run_type == 'sim_trade'
    ctx = _resolve_runtime_context()
    if ctx and hasattr(ctx, 'run_params') and hasattr(ctx.run_params, 'type'):
        return ctx.run_params.type == 'sim_trade'
    return False


# ============================================================
# 飞书消息发送
# ============================================================

def _get_tenant_access_token(app_id=None, app_secret=None, timeout=5.0):
    """获取 tenant_access_token,内部缓存到过期前 5 分钟。

    Returns:
        str: token 字符串;获取失败返回 None
    """
    now = time.time()
    if _feishu_cache.token and _feishu_cache.expires_at > now + 300:
        return _feishu_cache.token

    aid = app_id or FEISHU_APP_ID
    asec = app_secret or FEISHU_APP_SECRET
    if not aid or not asec:
        log.debug("[feishu] APP_ID 或 APP_SECRET 未配置,无法获取 token")
        return None

    success, body = _http_post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        payload={"app_id": aid, "app_secret": asec},
        timeout=timeout,
        success_code=0,
    )
    if not success:
        return None
    _feishu_cache.token = body["tenant_access_token"]
    _feishu_cache.expires_at = now + int(body.get("expire", 7200))
    return _feishu_cache.token


# ============================================================
# 飞书发送防护:去重 + 速率限制(防消息轰炸)
# ============================================================
# 重复消息:1 分钟内同 msg_hash 只发 1 次
# 总速率:1 分钟内最多发 60 条(滑动窗口)
# 拦截时不抛异常,只 log.info 记录(便于排查但不污染策略运行)

_FEISHU_DEDUP_TTL = 60
_FEISHU_RATE_LIMIT = 60  # 60 条/分钟
_feishu_recent_msgs = {}  # hash -> ts
_feishu_recent_ts = collections.deque()  # 滑动窗口时间戳


def _check_feishu_rate_limit(text):
    """检查是否触发去重/限速,通过返回 True(可发)。

    1. 清理 60s 外的时间戳和过期 hash
    2. 总数 ≥ 60 → 限速拦截,log.warning
    3. msg_hash 在 60s 内发过 → 去重拦截,log.info
    4. 通过则记录 ts 和 hash(由 caller 决定是否发)
    """
    now = time.time()
    cutoff = now - _FEISHU_DEDUP_TTL
    # 清理过期时间戳(滑动窗口)
    while _feishu_recent_ts and _feishu_recent_ts[0] < cutoff:
        _feishu_recent_ts.popleft()
    # 清理过期 hash
    expired = [h for h, ts in _feishu_recent_msgs.items() if ts < cutoff]
    for h in expired:
        _feishu_recent_msgs.pop(h, None)

    if len(_feishu_recent_ts) >= _FEISHU_RATE_LIMIT:
        log.warning(
            f"[飞书限速] 1 分钟内已达 {_FEISHU_RATE_LIMIT} 条上限,"
            f"本次不发: msg={text[:50]}..."
        )
        return False

    msg_hash = hashlib.md5(text.encode("utf-8")).hexdigest()[:16]
    if msg_hash in _feishu_recent_msgs:
        log.info(
            f"[飞书去重] 1 分钟内已发过相同消息,本次不发: msg={text[:50]}..."
        )
        return False

    _feishu_recent_msgs[msg_hash] = now
    _feishu_recent_ts.append(now)
    return True


def send_feishu(text, *, app_id=None, app_secret=None,
                    receive_id=None, receive_id_type=None, timeout=5.0):
    """发送文本消息到飞书指定用户/群（OpenAPI im/v1/messages 路线）。

    Args:
        text: 要发送的文本内容（支持中文/emoji）
        app_id: 临时覆盖 FEISHU_APP_ID
        app_secret: 临时覆盖 FEISHU_APP_SECRET
        receive_id: 临时覆盖 FEISHU_RECEIVE_ID
        receive_id_type: 临时覆盖 FEISHU_RECEIVE_ID_TYPE
        timeout: HTTP 超时秒数，默认 5s

    Returns:
        bool: True=发送成功, False=配置缺失/token 获取失败/服务端拒绝/网络异常
              /去重拦截/限速拦截

    失败不抛异常,仅 log.debug 写日志 —— 网络异常不能让策略运行挂掉,
    日志走 setup_quant 包装的链路确保聚宽研究环境的策略 .log 文件能落盘。

    **防护**:1 分钟内同消息只发 1 次(去重),1 分钟内最多发 60 条(限速)。
    触发防护时拦截并 log.info/log.warning,不污染飞书收件箱。
    """
    if not _check_feishu_rate_limit(text):
        return False

    aid = app_id or FEISHU_APP_ID
    asec = app_secret or FEISHU_APP_SECRET
    rid = receive_id or FEISHU_RECEIVE_ID
    rid_type = receive_id_type or FEISHU_RECEIVE_ID_TYPE

    if not (aid and asec and rid):
        log.debug(
            f"[feishu] 配置缺失 app_id={bool(aid)} app_secret={bool(asec)} "
            f"receive_id={bool(rid)},跳过发送"
        )
        return False

    token = _get_tenant_access_token(aid, asec, timeout=timeout)
    if not token:
        return False

    payload = {
        "receive_id": rid,
        "msg_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False),
        "uuid": str(uuid.uuid4()),
    }
    url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={rid_type}"
    success, _ = _http_post(
        url, payload=payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout, success_code=0,
    )
    return success


def _wrap_on_strategy_end(globals_dict, module_name):
    """包装策略模块的 on_strategy_end，结束时在 finally 中 flush 日志。"""
    original = globals_dict.get('on_strategy_end')
    if getattr(original, '_jq_log_flush_wrapped', False):
        return False

    def _on_strategy_end_wrapper(context, _orig=original):
        try:
            if callable(_orig):
                _orig(context)
        finally:
            force_flush_log()

    _on_strategy_end_wrapper._jq_log_flush_wrapped = True
    globals_dict['on_strategy_end'] = _on_strategy_end_wrapper
    log.debug(f"[jqtool] on_strategy_end 已包装自动 flush,模块={module_name}")
    return True


def _install_runtime_hooks(context):
    """尝试安装日志生命周期钩子和模拟交易消息扩展。

    **没有总开关**:每次调用都跑 _walk_caller_frames + 各 _wrap_*。
    早期调用时策略 globals 还没装完(可能 on_strategy_end 已 def 完、其它钩子
    还没)—— hook 自身的幂等标记(_jq_log_flush_wrapped /
    _push_send_message_wrapped)保证反复调用安全,后续栈扫描会补装漏的。

    旧版用 _default_ctx.runtime_hooks_installed 做总开关,首个 hook 装上
    就置 True,导致后续 hook 失去装机会。

    send_message 包装条件:`is_sim_trade(context) or _default_ctx.trade_mode == "test"`。
    - sim_trade(任意 trade_mode):包装,生产/正常 sim 实盘走双通道
    - test + 非 sim_trade(回测中模拟 sim):包装,回测中也能验证双通道
    - live/off + 非 sim_trade:不包装,回测场景不模拟 sim 行为
    """
    global _trade_bridge_missing_logged
    for globals_dict, module_name in _walk_caller_frames():
        if 'initialize' not in globals_dict:
            continue

        _wrap_on_strategy_end(globals_dict, module_name)

        if (is_sim_trade(context) or _default_ctx.trade_mode == "test") and 'send_message' in globals_dict:
            original = globals_dict['send_message']
            # 幂等检查:push_send_message 内部已用 _push_send_message_wrapped 标记防止重复包装,
            # 但日志无条件打会导致 _install_runtime_hooks 每次调用都刷一条(test 模式 + 频繁 log 时刷屏)。
            # 只在真的需要包装时才打日志;没装交易桥时也只提示一次。
            if _trade is None:
                if not _trade_bridge_missing_logged:
                    _trade_bridge_missing_logged = True
                    log.debug("[jqtool] 未找到交易桥 jqtrade,send_message 未包装(无飞书双通道)")
            elif not getattr(original, '_push_send_message_wrapped', False):
                globals_dict['send_message'] = _trade.push_send_message(original)
                log.debug(f"[jqtool] send_message 已包装(sim_trade={is_sim_trade(context)}, trade_mode={_default_ctx.trade_mode}),模块={module_name}")
        return


def _trade_setup_hint():
    """交易桥给 setup_quant 补的一句日志（信号目标地址等）；没桥返回空串。"""
    if _trade is None:
        return ""
    hook = getattr(_trade, "_setup_hint", None)
    if hook is None:
        return ""
    try:
        hint = hook()
    except Exception:
        return ""
    return str(hint or "")


def _trade_install_order_decorators():
    """委托交易桥安装 order_* 装饰器；没有交易桥时什么都不做,只记一条日志。

    拆库后这里必须判空:策略只上传了 jqtool.py(没传 jqtrade.py)时,
    enable_trade_mode("live") 在模拟盘仍会被调用(655 处调用点里多数策略都调),
    不判空就是 AttributeError。回测环境 live 分支走不到这里,但模拟盘会。
    """
    if _trade is None:
        log.debug(
            "[jqtool] 未找到交易桥 jqtrade(order_* 装饰器未安装)。"
            "需要下单请把 jqtrade_qmt.py / jqtrade_mini.py / jqtrade_ths.py / jqtrade_zx.py "
            "其中一个改名 jqtrade.py 一起上传"
        )
        return False
    _trade._install_order_decorators()
    return True


def _apply_trade_mode(mode, install_order_decorators=None, after_apply=None):
    """统一的模式切换语义（中信版）：回测里 test 真转发，模拟盘里 test 降级 off。

    交易桥的 `enable_trade_mode` 就调这个函数，把自己那两个动作传进来 ——
    基础库不知道装的是哪个桥，只知道「谁提供了装装饰器的函数」。

    Args:
        mode: 'off' / 'test' / 'live'
        install_order_decorators: 装本桥 order_* 装饰器的函数，可为 None
        after_apply: 模式确实生效后的补充动作（启动通知、策略名检查），可为 None

    各模式的行为：
      - off : 只改状态，不读 context，不装装饰器
      - test: 回测环境 -> 装装饰器并真转发（用于验证整条链路）；
              模拟盘环境 -> 降级为 off，一条不发（把回测信号打到真账户上是最糟的失败模式）
      - live: 只有模拟盘才装装饰器，回测里 live 不成立
    """
    if mode not in ("off", "test", "live"):
        log.debug(f"[jqtool] enable_trade_mode 收到未知 mode={mode!r},安全降级到 off")
        mode = "off"

    old_mode = _default_ctx.trade_mode
    _default_ctx.trade_mode = mode

    # 模式从 off 切到 test/live 时,作废已生成的 log_name,让下次 flush 按新 mode 重新生成
    if old_mode == "off" and mode in ("test", "live") and _default_ctx.log_name:
        log.debug(f"[jqtool] trade_mode 切换到 {mode!r},作废旧 log_name={_default_ctx.log_name!r}")
        _default_ctx.log_name = ""

    if mode == "off":
        log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'off'，不安装交易装饰器")
        return

    if not _default_ctx.initialized:
        log.debug("[jqtool] enable_trade_mode 警告:setup_quant 未初始化,日志同步可能未生效")

    context = _resolve_runtime_context()
    is_sim = context is not None and is_sim_trade(context)

    if mode == "test":
        if is_sim:
            run_type = getattr(getattr(context, 'run_params', None), 'type', None)
            _default_ctx.trade_mode = "off"
            log.warning(
                f"[jqtool] enable_trade_mode=test 在模拟交易(run_type={run_type!r})里不生效: "
                f"{old_mode!r} -> 'off'。test 只用于回测验证链路,模拟交易请用 'live'"
            )
            return
        log.debug("[jqtool] enable_trade_mode=test(回测环境),装饰器安装并真转发信号")
        if install_order_decorators is not None:
            install_order_decorators()
        log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'test'")
        if after_apply is not None:
            after_apply("test", context)
        return

    if context is None:
        log.debug("[jqtool] enable_trade_mode=live 未获取到 context,跳过交易装饰器安装")
        return
    if not is_sim:
        log.debug("[jqtool] enable_trade_mode=live 当前为回测环境,跳过交易装饰器安装")
        return

    log.debug("[jqtool] enable_trade_mode=live 当前为 sim_trade")
    if install_order_decorators is not None:
        install_order_decorators()
    log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'live'")
    if after_apply is not None:
        after_apply("live", context)


def enable_trade_mode(mode):
    """在 initialize(context) 中决定是否安装交易装饰器。

    实现由交易桥接管：桥自己定义 `enable_trade_mode` 时，本模块 import 桥后
    会把它覆盖到自己的命名空间（见 `_inject_trade_api`），策略侧 `from jqtool
    import *` 拿到的就是桥的版本。基础库不判断装的是哪个桥。

    没装桥、或桥没实现 `enable_trade_mode` 时走这里的基础层默认行为：
    test 装装饰器但不读 context（转发行为由桥决定），live 仅模拟盘装。
    大 QMT / mini 两套纪念版桥走的就是这条默认路径。
    """
    if _trade is not None and callable(getattr(_trade, "enable_trade_mode", None)):
        return _trade.enable_trade_mode(mode)

    if mode not in ("off", "test", "live"):
        log.debug(f"[jqtool] enable_trade_mode 收到未知 mode={mode!r},安全降级到 off")
        mode = "off"

    old_mode = _default_ctx.trade_mode
    _default_ctx.trade_mode = mode

    if old_mode == "off" and mode in ("test", "live") and _default_ctx.log_name:
        log.debug(f"[jqtool] trade_mode 切换到 {mode!r},作废旧 log_name={_default_ctx.log_name!r}")
        _default_ctx.log_name = ""

    if mode == "off":
        log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'off'，不安装交易装饰器")
        return

    if not _default_ctx.initialized:
        log.debug("[jqtool] enable_trade_mode 警告:setup_quant 未初始化,日志同步可能未生效")

    if mode == "test":
        log.debug("[jqtool] enable_trade_mode=test,装饰器照常安装(转发行为由交易桥决定)")
        _trade_install_order_decorators()
        log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'test'")
        return

    context = _resolve_runtime_context()
    if context is None:
        log.debug("[jqtool] enable_trade_mode=live 未获取到 context,跳过交易装饰器安装")
        return
    if not is_sim_trade(context):
        log.debug("[jqtool] enable_trade_mode=live 当前为回测环境,跳过交易装饰器安装")
        return

    log.debug("[jqtool] enable_trade_mode=live 当前为 sim_trade")
    _trade_install_order_decorators()
    log.debug(f"[jqtool] trade_mode 切换: {old_mode!r} -> 'live'")


# ============================================================
# 启动期配置校验
# ============================================================

def _check_feishu_config():
    """setup_quant 入口的飞书配置完整性检查（只判空,不 raise）。

    交易桥相关的 QMT_SERVER / API_KEY 由 jqtrade 负责:它在被 import 时不校验,
    首次调用才连服务端。本模块只关心自己用到的三项飞书配置。

    设计原则:
    - 只判空(bool() falsy 即视为缺失),不校验格式/占位符
    - 不 raise,策略运行不受影响(配置缺失只影响飞书通知)
    - 调用一次:setup_quant() 的 _default_ctx.initialized 守门保证只跑一次
    """
    checks = [
        ("FEISHU_APP_ID", FEISHU_APP_ID, "send_feishu 通道不可用"),
        ("FEISHU_APP_SECRET", FEISHU_APP_SECRET, "send_feishu 通道不可用"),
        ("FEISHU_RECEIVE_ID", FEISHU_RECEIVE_ID, "send_feishu 通道不可用"),
    ]
    for name, value, impact in checks:
        if value:
            log.debug(f"[配置检查] {name} ✓")
        else:
            log.error(
                f"[配置错误] {name} 为空,{impact}。"
                f"请检查 jqtools/jqtool.py 顶部 {name} 配置"
            )


# ============================================================
# 统一初始化
# ============================================================

def setup_quant(capture_print=True):
    """
    内部初始化入口：装日志同步(log/print 包装 + atexit flush)。

    **不再装 order_* decorator** —— order_* decorator 由 enable_trade_mode("test"/"live")
    在策略 initialize 里主动安装。默认 trade_mode="off" 时 order_* 保持原版；
    on_strategy_end/send_message 在首次取得 context 后按运行环境独立安装。

    import 阶段 auto-setup 自动调一次,从调用栈拿 context 生成日志名。
    策略侧一般不需要显式调用;调试场景可手动 setup_quant(capture_print=False)。

    Args:
        capture_print: 是否捕获 print 输出,默认 True(pytest/CI 场景传 False)
    """
    global log
    if _default_ctx.initialized:
        log.debug("[jqtool] 已初始化,跳过")
        return None

    # --- 日志同步初始化 ---
    context = _find_context_from_stack()

    # skip_self=True 必须加:本模块 globals 里也有 log(占位对象),不跳过拿到的是自己。
    log_obj = _find_from_stack('log', skip_self=True)
    write_func = _find_from_stack('write_file')

    # 拿不到聚宽 log(非策略上下文 / 调用栈太浅)时用吞掉一切的占位对象,
    # 否则下面每一句 log.debug 都会崩在 None 上。
    log = log_obj if log_obj is not None else _NullLog()

    # log_name 不在 setup_quant 阶段预生成（旧逻辑生成的是占位符,首次 flush 时
    # 必然被覆盖,纯属浪费）。改为首次 flush 时懒生成;拿不到 context 则持有 buffer。

    _default_ctx.write_func = write_func
    _default_ctx.context = context
    _default_ctx.log_obj = log_obj

    for level in ['info', 'warn', 'error', 'debug', 'warning', 'critical', 'exception']:
        if hasattr(log_obj, level):
            original = getattr(log_obj, level)
            setattr(log_obj, level, _log_decorator(level, original))

    # 必须在上面包装之后:补出来的 warning/warn 别名要指向已包装的方法,
    # 否则 warning 级日志会绕过日志同步(只有原方法被记录)。
    _ensure_log_levels(log_obj)

    # set_level 兼容性包装（先调原版 + 不追加扩展 + 返回 self 支持链式调用）
    if hasattr(log_obj, 'set_level'):
        _original_set_level = log_obj.set_level
        def _set_level_wrapper(*args, **kwargs):
            _original_set_level(*args, **kwargs)  # 保持原功能
            return log_obj  # 返回 self 支持链式调用
        setattr(log_obj, 'set_level', _set_level_wrapper)

    atexit.register(_flush_buffer)

    # 拿不到 write_file 就不接管 stdout:StdoutWriter 只会把 print 积进无处可落的
    # buffer,真实输出反而看起来正常——不如不接管。
    if capture_print and write_func is not None:
        sys.stdout = StdoutWriter(write_func)

    log.debug("[jqtool] 日志同步已启用")

    _check_feishu_config()

    log.debug(
        f"[jqtool] trade_mode={_default_ctx.trade_mode!r} "
        f"(order_* 装饰器未装,需 enable_trade_mode('test'/'live') 启用)"
    )

    # 交易桥补的一句提示(信号目标地址等);没装桥时为空,不打印。
    _hint = _trade_setup_hint()
    if _hint:
        log.debug(_hint)

    _default_ctx.initialized = True
    return None


def force_flush_log():
    """强制刷新日志缓存到文件"""
    _flush_buffer()


# ============================================================
# 交易桥接入
# ============================================================
# 聚宽侧只有一个 jqtrade.py(本地 jqtrade_qmt.py / jqtrade_mini.py 二选一改名上传)。
# 导入失败不抛错、不占位:策略若用到交易函数,调用时自然 NameError,让缺失暴露。

def _inject_trade_api(trade_mod):
    """把交易桥 __all__ 里的公开名字注入本模块 globals 并追加进 __all__。"""
    # 桥自己实现了 enable_trade_mode 就接管(策略侧 from jqtool import * 拿到的是桥版本)
    _bridge_enable = getattr(trade_mod, "enable_trade_mode", None)
    if callable(_bridge_enable):
        globals()["enable_trade_mode"] = _bridge_enable

    injected = []
    for name in getattr(trade_mod, "__all__", ()):
        obj = getattr(trade_mod, name, None)
        if obj is None:
            continue
        globals()[name] = obj
        if name not in __all__:
            __all__.append(name)
        injected.append(name)
    return injected


try:
    import jqtrade as _trade
except ImportError:
    _trade = None
except Exception as _exc:      # 交易桥自身有语法/依赖错误时也不拖垮基础库
    _trade = None
    print(f"[jqtool] 交易桥 jqtrade 导入失败({type(_exc).__name__}: {_exc})，交易函数不可用")
else:
    _injected = _inject_trade_api(_trade)
    if _injected:
        print(f"[jqtool] 交易桥 jqtrade 已接入: {', '.join(_injected)}")


# ============================================================
# 模块 import 时自动初始化
# ============================================================
# 策略代码 `from jqtool import *` 后不再需要显式调 setup_quant,
# 由本模块在 import 阶段自动完成 —— 仅在检测到策略模块上下文时触发:
# 策略模块 globals 中含 write_file 或 log(JQ 引擎从 jqdata 注入)。
# 非策略模块上下文(如 pytest / JQCLI 客户端)跳过。

# auto-setup 的栈扫描轨迹,只在 import 时填一次(几十条),留作故障排查证据:
# 每项 (模块名, 是否本模块自身, 该层 globals 里的 write_file/log 键)。
# 出问题时用 `import jqtool; jqtool._AUTOSETUP_TRACE` 看扫到了哪几层。
_AUTOSETUP_TRACE = []
_my_globals = globals()
try:
    for _strategy_globals, _module_name in _walk_caller_frames():
        _AUTOSETUP_TRACE.append((_module_name, _strategy_globals is _my_globals,
                                 sorted(k for k in ('write_file', 'log') if k in _strategy_globals)))
        if _strategy_globals is _my_globals:
            continue
        if 'write_file' in _strategy_globals or 'log' in _strategy_globals:
            setup_quant()
            break
    else:
        _AUTOSETUP_TRACE.append(('NO_STRATEGY_MODULE_FOUND', False, []))
except Exception as _exc:
    _AUTOSETUP_TRACE.append(('EXC:' + repr(_exc), False, []))
