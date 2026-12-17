# jqtools（LingQuant 侧）

**策略进程内**工具库，只在聚宽策略里被 import，不参与任何 CLI 主路径。
四套券商交易桥（大 QMT / miniQMT / 同花顺 / 中信）原先各演化一份，现已收敛到
这一份基础库 + 四套桥，本目录是唯一来源（LingJQcli、LingTradeBridge 里的旧副本已删除）。

| 文件 | 研究环境导入名 | 职责 |
|------|----------------|------|
| `jqtool.py` | `jqtool`（jqcli 回测约定） | 基础库：日志同步、飞书通知、运行期钩子、trade_mode 状态、`send_message` 出口 |
| `jqtrade_qmt.py` | `jqtrade`（上传时改名） | 交易桥：大 QMT / LingQMTBridge（`POST /api/call` pickle） |
| `jqtrade_mini.py` | `jqtrade`（上传时改名） | 交易桥：mini QMT（`/api/trader/call`） |
| `jqtrade_ths.py` | `jqtrade`（上传时改名） | 交易桥：同花顺跟单器 LingTradeBridge（`POST /signal` JSON） |
| `jqtrade_zx.py` | `jqtrade`（上传时改名） | 交易桥：中信 CITICS 客户端（`/signal` JSON，账户按策略名查白名单） |
| `jqtool_msf.py` | **`jqmsf`**（方案 A，可选） | 多策略资金容器：分配/挤占/归属/归因 + 腿间调度原语（互斥门控、待执行信号、可成交性） |

四套交易桥**四选一**上传（一个进程只能装一套），聚宽侧都叫 `jqtrade.py`；
回测不需要交易时只传 `jqtool.py` 即可。

**test 语义四桥统一（中信口径）**：test 只在回测里生效——装装饰器并真转发，用来验证号
从策略到券商整条链路；模拟盘里调 test 会自动降级回 off，一条信号都不发并告警。所以 test
只该出现在回测配置里，模拟盘/实盘一律用 live。大 QMT 与 mini 两套已废弃，保留作纪念，
行为未按此口径改（test 下仍只提示不发单）。

## 使用约定

```python
from jqtool import *   # 回测必备（日志 + 飞书）
from jqmsf import *    # 需要多策略时；上传/重命名为研究环境 jqmsf.py
```

交易函数（`get_asset` / `get_positions` / `get_orders` / `get_trades` / `check_qmt_jq_sync`）
随 `jqtrade` 一起才有：`jqtool` 在 import 阶段 `import jqtrade` 成功就把它们的名字注入自己，
策略侧写法不变。**没传交易桥时这些名字不存在** —— 调用即 `NameError`，显式
`from jqtool import get_asset` 即 `ImportError`。这是刻意设计：缺交易桥要在启动期暴露，
而不是拿到一个静默返回 `None` 的占位实现。

## 上传到聚宽

```bash
# 只跑回测：只传基础库
cp jqtools/jqtool.py /tmp/jqtool.py
jqcli research upload /tmp/jqtool.py

# 要下单：基础库 + 交易桥（四选一），聚宽侧统一改名为 jqtrade.py
cp jqtools/jqtool.py /tmp/jqtool.py
cp jqtools/jqtrade_qmt.py /tmp/jqtrade.py     # 或 jqtrade_mini.py / jqtrade_ths.py / jqtrade_zx.py
jqcli research upload /tmp/jqtool.py
jqcli research upload /tmp/jqtrade.py
```

`jqcli research upload` 按**本地文件名**落盘，所以必须先复制改名再传。

### jqmsf 最小接入

```python
def initialize(context):
    msf_init(
        context,
        strategies=[("S1", 0.5, 2), ("S2", 0.5, 1)],  # sid, ratio, priority
        min_open_grant=5000,
        allow_shared=False,
    )
    run_daily(job_s1, "09:35")
    run_daily(job_s2, "13:30")
    run_daily(job_record, "15:01")

def process_initialize(context):
    msf_rebind(context)   # 模拟盘 reload 后重绑
    # 若改了 sid_rules（含 by_code 精确表），必须覆盖 g 里的旧规则并重判，否则重启仍按旧规则
    msf_set_sid_rules({"by_code": {"512890.XSHG": "S1"},
                       "by_prefix": {"51": "S1"}, "default": "S2"})

def job_s1(context):
    msf_rebind(context)
    msf_buy("518880.XSHG", context.portfolio.total_value * 0.4, "S1")

def job_s2(context):
    msf_rebind(context)
    msf_buy("513100.XSHG", 30000, "S2")

def job_record(context):
    msf_record(context)          # 默认：每天一行汇总（零仓位腿折叠为 空仓腿=...）
    # msf_record(context, verbose=True)  # 排查时才开：恢复逐腿一行
```

## 上传到聚宽

研究环境文件名必须是 **`jqmsf.py`**（内容 = `jqtool_msf.py`）。`jqcli research upload` 按**本地文件名**落盘，所以先复制成 `jqmsf.py` 再传：

```bash
cp jqtools/jqtool_msf.py /tmp/jqmsf.py && jqcli research upload /tmp/jqmsf.py
# 或：jqcli research upload jqtools/jqtool_msf.py && jqcli research rename jqtool_msf.py jqmsf.py
# 校验：jqcli research download jqmsf.py && diff jqmsf.py jqtools/jqtool_msf.py
```

**平台是 Python 3.6**：本库不得使用 `from __future__ import annotations` / 海象运算符 / `dataclasses` / 3.9+ 内置泛型注解（2026-09-22 平台回测报 `future feature annotations is not defined` 即此因）。

### ⚠ jqmsf 持久化给 g 的槽位名不能以 `__` 开头

聚宽模拟盘用 pickle 序列化 `g`，规则是「**以 `__` 开头的变量会被忽略**」，且「**重启后不再执行 initialize**」。所以槽位名一旦带 `__`，重启后就永远读不回来。

- **v0.2.2 事故（2026-09-23 实测）**：`_G_SPEC_KEY = "__msf_spec__"` → 配置从未落盘 → 每次进程重启后 `msf_rebind` 都返回 False，日志刷 `[自愈] 未找到持久化配置`，且买卖被容器以「未知 sid」拒绝（改日志前打板腿全静默，故障被掩盖）。
- **v0.2.3 修复**：槽位改名 `msf_spec`（保留旧键读取兼容）；`_g_obj()` 改为**沿调用栈在策略 globals 里找 `g`**（`g` 是平台注入的对象，不是可 import 的模块），`import g` 降为次选；恢复失败只告警一次；`msf_init` 日志追加 `persist=g|memory` 便于确认是否真的落盘。
- **v0.2.4 改日志**：`msf_record()` 默认由「每腿一行」改为**每天一行汇总**，零仓位腿折叠成 `| 空仓腿=...`；需要逐腿明细时传 `verbose=True`。互斥容器里空仓腿每天恒打 `收益=0.00% used=0.00 pnl=0.00`，纯噪声（实测占 H1 日志 29%）。
- **v0.2.5 修归因分母 + 成交校验上移**（2026-11-02）：
  - `msf_record()` 的 `return_pct` 分母从 `starting_cash * ratio` 改为**该腿自己的持仓成本**（`cost_basis = used - pnl`）。互斥腿 `ratio` 恒为 1.0，旧公式等于拿整个账户初始本金当每条腿的分母，算出来的是「浮盈占初始本金的贡献度」，不是收益率——实测全期 14%（191/1322）的归因条目 `|收益率|>100%`，最夸张 `-258.93%`。旧口径保留在新增字段 `pnl_pct_of_start`，`cost_basis` 一并返回。
    - ⚠ 这是**当前持仓的浮动收益率**：容器不记已实现盈亏，一条腿清仓再入场时 `cost_basis` 会重置，所以它不是「该腿生涯总收益」。
  - 新增公开 API `msf_filled(order)` / `msf_fill_result(order, security)`：把「这笔单到底成没成」的判定从策略收回框架。`msf_buy`/`msf_close` 本来就已经从订单对象拿到 `filled`/`amount`，策略再算一遍是重复实现；三个策略变体各抄一份，且 2026-11 的「假成交」事故正是策略侧判漏 `filled=0` 造成的。
    ```python
    r = msf_fill_result(order, sec)   # dict
    r["filled"] r["requested"] r["remaining"] r["price"]
    r["is_fill"] r["is_full"] r["is_partial"]
    ```
  - **买入未成交告警去重**：框架 `_open` 已经打 `[买入未成交]`，策略侧同一条事件的二次 warning 降级为 `_vlog`（`LOG_VERBOSE` 才输出）。实测长区间 5.8 年有 40 + 37 行重复告警。
- **v0.2.6 归属规则加精确代码档**（2026-11-05，三腿模拟盘卡死事故）：
  - `sid_rules` 新增 `by_code`（精确代码 → 腿），**判定顺序排在 `by_prefix` 之前**：`owner → sid_resolver → by_code → by_prefix → default → 优先级最高`。键可写完整代码（`512890.XSHG`）或纯代码（`512890`），完整代码优先命中。
  - 事故经过：三腿策略的宏观腿和抄底腿买的**都是 ETF**，前缀完全重叠。`by_prefix` 只能表达「一类代码 → 一条腿」，于是每次进程重启都把宏观持仓判给抄底腿 → 抄底门控挡住打板、宏观避让门挡住自己、抄底卖出评估因 `entry_price` 为空而返回「不卖」→ 三条腿全停、账户卡死，**日志里零告警**。回测单进程不停机不会踩到，只有模拟盘每天重启才复现。
  - 新增 `msf_set_sid_rules(rules, rebuild=True)`：把代码里的规则覆盖到 `g` 并立即按新规则重判已有持仓，返回改判列表。**改了 `sid_rules` 必须在 `process_initialize` 里调它** —— `msf_rebind` 恢复的是 `g` 里持久化的旧规则，只改源码不覆盖，重启后行为一点没变（比原 bug 更隐蔽）。
  - 顺带明确：`sid_resolver` 不进持久化（函数不可 pickle），重启后恒为 None，跨重启生效的规则只能写进 `sid_rules`。
- **v0.2.7 腿间调度语义上移**（2026-11-07，三腿策略提取）：v0.2.6 以前容器只管「钱和归属」，
  「谁挡谁、能不能进场、没复牌的能不能发单」全落在策略里、且与具体腿名硬编码耦合。
  本版把四件事收回框架，任何多腿策略都能用：
  - **`msf_audit_owner(log_ok=False)`** —— 归属自检。`by_code` 点名的标的，重建后归属
    必须与规则一致，否则打 WARNING。取代策略侧手写的 `_audit_msf_owner`（它读的是
    策略里的 ETF 名单，且只在三腿版里存在）。这是 v0.2.6 事故的**通用**防线：
    判错的症状是静默的（被误判的腿以为自己持仓挡住别人、真主人被假持仓挡住自己），
    以后不必每个策略自己记得写一遍。返回
    `{"ok", "checked", "wrong": [(代码, 应为, 实为)], "missing": [(代码, 腿)]}`。
  - **`msf_sec_tradable_now(security, min_zero_bars=30, context=None)`** —— 此刻能否真正
    成交。跨境 ETF 溢价过高时交易所会把它延到约 10:30 才复牌，此前分钟 bar 是
    「价格冻结 + volume=0」，下单后果是市价单被 canceled、限价单挂着占资金。
    判据 = 当日无任何非零量 bar 且全零 bar 已积累够多（三个条件缺一不可，**不能**简化成
    「最近 N 根全零」——那会把成交稀疏的正常 ETF 误判成未开盘，实测导致回测大幅跑输；
    也**不能**只用「当日有无非零量」——开盘头两根全零是正常的）。取代策略侧同名函数。
  - **`msf_reserve(sid, payload, day=None)` / `msf_reserved(sid, day=None)` /
    `msf_clear_reserve(sid)`** —— 腿的「待执行信号」登记。多腿互斥里「有信号待执行」
    与「有持仓」在门控上等价，但信号存在策略侧、容器看不见，于是每个策略都得自己写
    「持仓 OR 待信号」，漏一处就出现「今天有信号、晚上宏观腿却满仓、明天买不进」
    的资金错配。信号随 spec 持久化，重启后 `msf_rebind` 一并恢复。
  - **`msf_holds(sid, day=None)` / `msf_next_free_sid(exclude=None, day=None)`** ——
    互斥门控的两个原语：某腿是否占用（持仓 OR 待信号）、按优先级找第一个空闲的腿。
- 库版本变更后**必须重新 upload 到研究环境**，否则模拟盘/回测仍加载旧版（启动日志会显示 `[容器] jqmsf v0.2.x 已加载`）。
回测策略校验仍只要求 `from jqtool import *`；`jqmsf` 是可选增强。

### v0.2.8 owner/holdings 一致性修复（2026-11-26）

上一版在 `msf_rebind` 的持仓自愈里有一个不一致：清空循环会因「当日买入还没进 `positions`」
把某标的从 `holdings` 里摘掉，却保留 `owner`。之后该标的永远不会被重新收养——因为
`owner` 已经指向某个腿，「收养无主持仓」这一步直接跳过。

实测（2021-09-01，600277）：买入后 `daban=[]` 而 `owner=DABAN`，尾盘卖出缓存整段跳过，
打板腿 11:25 / 13:30 / 14:55 三个调度点全部不生效，标的被多拿 12 天。

修复：`owner` 指向现有腿、但该标的已不在该腿 `holdings` 里时，把它补回去。
这一版之前，本地 lq 策略靠一份**带补丁的副本**绕过（`strategies_good/ling_multi_strategies/jqmsf.py`）。
副本已在 2026-11-26 删除，修复回灌到本源。

### v0.3.0 优先级仲裁 + 虚拟账本迁入（2026-11-26）

这一版把「多腿按优先级抢资金」从策略内部的手写门控，改成框架提供的三个原语。
设计边界：**框架只提供机制，不认具体腿名** —— 哪条腿、什么优先级、谁跟谁同级，
全部由策略在 `msf_init` 时声明。

三个机制：

1. **同级互斥（默认）**：`priority` 相同的腿构成同级组。组内任一腿「占用中」
   （有持仓 / 有账本记录 / 有当日待执行信号），其余同级腿不能开新仓。
2. **同级并行（按组开关）**：`msf_init(parallel_groups=[1])` 把 `priority=1` 这一组
   标成并行 —— 组内各腿独立算信号下单、各按总资产满仓，真实资金谁先成交谁占。
   开关是**组属性**，同一个 `priority` 不可能一半并行一半互斥。
3. **跨级抢占**：`msf_preempt(sid, context, targets=None)` 清掉所有优先级**严格更低**
   的腿（同级不抢），返回逐笔成交结果，由策略决定放弃还是降级下单。
   取代了旧版 `_open` 里自动执行的「挤占」（实测在四条腿全 full 额度时一次都没触发）。

注册结构改为 dict，`quota_mode` 二选一：`'full'`（默认，各按总资产满仓）
或 `'share'`（按 `ratio` 切分）。旧元组写法仍能读，但新代码一律用 dict。

虚拟账本（2026-11-24 在策略侧引入）迁入容器：`msf_vbook_add/del/codes/has/meta/all`，
随 spec 持久化。账本由策略按自己的买卖信号写入 / 销账：`msf_vbook_add` 在买入信号
发出时记账、`msf_vbook_del` 在卖出信号发出时销账，与真实成交解耦。
2026-12-17 起（v0.5.5）记账 / 销账改由订单接口自动完成（见下方 v0.5.5 小节），
策略不再手工调 `msf_vbook_add` / `msf_vbook_del`。

**删除**（实测零触发或与三机制重复）：`ratio` 借用同行（`_others_unused`）、
`max_borrow_ratio`、`enable_cash_clamp`、`min_open_grant`、`max_total_exposure_ratio`、
`_ensure_nominal` 挤占链。多腿同时满仓时的超额，由引擎的现金校验自然拒单 ——
不再由容器二次削额度。`msf_idle` / `msf_used` / `msf_usable` / `msf_nominal`
仍留在模块里作内部实现（`msf_ask` 要用 `usable`），但已从 `__all__` 摘掉，
策略侧不要再调。

新增仲裁 API：`msf_occupied` / `msf_occupied_legs` / `msf_same_priority` /
`msf_parallel` / `msf_can_open`（返回「能否开仓 + 被谁挡住」）/ `msf_preempt`。

新增查询 `msf_enabled(sid, default=True)`：读某条腿当前是否启用。策略在
**注册调度**时按它决定要不要给自己挂定时任务 —— 关掉的腿连 `run_daily` 都不注册，
整个回测不跑它的函数（这是「开关不只是拒绝交易」的落点，2026-11-26）。

### v0.4.0 抢占下沉为容器 API（2026-11-27）

v0.3.0 把 `msf_preempt` 作为原语交给策略，实际结果是策略侧手写了三处抢占
（打板 09:30 让位、动量 14:55 清宏观腿、抄底清全场），每处各自遍历持仓、清缓存、
清各腿私有状态。这一版把「腿该不该跑、有没有仓、该清谁」收进容器。

- **`msf_ask(sid, day=None)`**：一条腿向容器问「我现在什么状态」，一次返回
  `run / reason / priority / enabled / holdings / real_holdings / vbook / phantom_mode /
  cash / total / usable / blocked_by / detained / must_close`。判序：未注册 → 已禁用 →
  今日被抢占 → `msf_can_open` 的 blockers。
- **持仓口径由框架推导**，不需要注册字段：`priority` 在 `parallel_groups` 里（同级并行）
   → 返回账本 `holdings`；否则 → 返回真实持仓。`real_holdings` 始终给真实值，
  账本口径的腿卖出时按账本信号判断（不拿真实持仓做前置拦截），真实有多少清多少。
- **`detain`**：被抢腿记 `{sid: {'date','by','reason'}}`，随 spec 持久化；
  读时比日期，跨日自动失效（不写清理任务）。被抢腿当天 `msf_ask` 返回
  `run=False, reason='今日已被 X 抢占', must_close=True`。
- **`msf_close_all(sid)`**：清该腿真实持仓 + 全部账本。
- `_open()` 的 grant 增加现金夹紧（`min(grant, 可用现金)`）。

**抢占已内建进 `msf_buy`（2026-11-28，v0.4.0 修订）**

`_open()` 在下单前调 `_auto_preempt(sid)`：清掉所有「已启用、`priority` 严格更低、处于占用」的腿
（占用 = 真实持仓 / 账本 / 当日待信号任一），写 `detain`，然后才计算 grant 并下单。
位置在 `enabled` 检查之后、`allow_shared` 归属冲突检查**之前** —— 被抢标的的 owner 要先释放。

策略侧因此一行抢占代码都不需要。唯一的例外是集合竞价：09:26 挂的卖单要等 09:30 连续竞价
才成交，所以打板仍然是「09:26 挂起候选 → 09:30 下单（容器在那一刻清场）→ 09:31 核对」。

**连带要求**：腿在算「这次买多少钱」时不能用 `available_cash`（那时还没清场），要用
`msf_ask(sid)['usable']`。这一条踩过坑——抄底按旧现金算，全区间掉到 +3913.78%。

（曾记为「同一根 bar 内卖 ETF 的钱不到账」，2026-11-28 实测证伪：同一分钟卖出后
`available_cash` 立即到账，紧接着买股票成交，backtest `65509945`。那条笔记原本就标着「待验证」。）

当前版本全区间实测 +10084.68% / 回撤 22.76%（`65512209`），基准 +10123.20% / 23.17%（`65493637`），
差 −38.52pp（相对 0.38%），来源是抄底金额口径从「清场后可用现金」改成「名义额度」。

### v0.5.4 成交判定收进框架（2026-12-17）

新增 `msf_filled(order)` / `msf_fill_result(order, security)`（`is_full / partial / none` +
剩余股数）：「这笔单到底成没成」不再由策略各抄一份。`msf_close_all` 与 `msf_preempt`
先卖真实持仓再按结果清账本。`phantom` 自动记账参数从订单接口移除（账本先回到策略手工维护）。

### v0.5.5 账本规则下沉到订单接口（2026-12-17）

策略侧只发信号，记账 / 销账全部由容器完成，不再手工调 `msf_vbook_add/del`：

1. **买入即记账**：`msf_buy` / `msf_buy_amount` 新增可选 `price` 参数（账本买入价；
   不传则取订单成交均价）。账本口径的腿（所在优先级在 `parallel_groups` 里）下单即
   记一条账本，默认所有买入信号都成交进账本，不看真实成交几股。
2. **卖出按成交销账**：`msf_close(security, sid=None)` 先判账本归属（`sid` 优先，
   缺省按 owner）。真有仓 → 下卖单，`msf_fill_result` 判全额成交才销账，跌停 / 停牌
   卖不掉时账本保留、下一时点重试；只有账本没有真实仓 → 不发真实单，直接销账。
3. **持仓视图**：新增 `msf_position(sid, security)` / `msf_positions(sid=None)`。
   账本腿有真实仓 → 返回真实数据（`buy_date` / `buy_price` 取账本）；只有账本 →
   `total_amount=0`、`avg_cost=buy_price` 的视图；非账本腿 → 原样返回平台 Position。
   策略读持仓一律走这两个接口（或 `msf_ask(sid)['holdings']`），不再直接读
   `context.portfolio.positions`。
4. **重启自动恢复**：`msf_init` 幂等重建时先 `_load_spec()` 抓走上次的
   账本 / detain / 占用 / 待信号再 reset，策略侧的 `_prev_vbook` 抓取与重放代码删除。

全区间对照（2021-01-01 ~ 2026-11-30，10 万起）：改造前后逐位一致，见
`LingStrategies/strategies_good/ling_multi_strategies/optimization.md` 的账本重构条目。

## 本地 lq 策略怎么用

聚宽侧靠 `jqcli research upload` 上传改名；本地侧走 LingRun 的扩展库：

```bash
lingrun pip install jqtools/jqtool_msf.py --name jqmsf   # 装进 ~/.lingrun/libs/jqmsf/
lingrun pip list                                        # 确认 v0.4.0 在位
```

`--name jqmsf` 必不可少：文件名是 `jqtool_msf.py`，而策略（以及聚宽侧）import 的名字是
`jqmsf`。装完策略里照常 `from jqmsf import *`，不用把库复制进每个策略目录。

改了本文件之后要重跑一次上面这条 install，否则本地仍在用旧副本（清单按目录缓存，不会自动跟随源文件）。

## 本地单测

```bash
# 基础库 + 四套交易桥（225 例，约 24 秒）
python3 -m pytest jqtools/tests -q --ignore=jqtools/tests/test_jqtool_msf.py

# 多策略资金容器
"$MIMO_PYTHON" jqtools/tests/test_jqtool_msf.py
```

桥的行为另有五组冒烟（只在本地 /tmp 里跑，不入库）：仅基础库 / +大QMT / +mini / +同花顺 / +中信，
覆盖「装桥后注入哪些名字」「test 下装饰器装不装」「模拟盘降级」这几条线上最容易出错的路径。

## 设计来源

- 算法：CapitalAllocator v3（现金夹紧 / 冲突 / 借入上限），已内联进 `jqtool_msf.py`；原独立框架 `multi_strategy_framework/` 已于 2026-09-22 清理
- 库形态：基础库 + 可选交易桥（模块级状态、`__all__`、策略只调用 API）；交易桥缺失时相关名字不存在，不做占位桩
