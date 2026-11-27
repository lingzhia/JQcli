# 07 jqtools：策略侧工具与日志设计

> **位置已迁出**：`jqtools/` 现在在 **LingStrategies 仓库**（`LingStrategies/jqtools/`），
> jqcli 不再内置、也不再打包该目录。本文件保留设计说明与日志标签约定，代码以 LingStrategies 为准。

上传到聚宽策略运行环境的是「基础库 + 任选一套交易桥」：

| 文件（仓库内） | 上传后改名 | 说明 |
|------|------|----------|
| `jqtool.py` | `jqtool.py` | 基础库：日志同步、飞书、`enable_trade_mode`、`send_message` |
| `jqtrade_qmt.py` | `jqtrade.py` | 大 QMT（LingQMTBridge，`POST /api/call` pickle） |
| `jqtrade_mini.py` | `jqtrade.py` | miniQMT（`/api/trader/call`） |
| `jqtrade_ths.py` | `jqtrade.py` | 同花顺跟单器 LingTradeBridge（`POST /signal` JSON） |
| `jqtrade_zx.py` | `jqtrade.py` | 中信 CITICS 客户端（`/signal` JSON，账户按策略名查白名单） |

策略文件约定：`from jqtool import *`（import 时 setup，策略结束自动 flush）。
平台沙盒里固定叫 `jqtool`，交易桥固定叫 `jqtrade` —— 四选一上传。装了就注入
`get_asset` / `get_positions` / `get_orders` / `get_trades` / `check_*_jq_sync`；
没装时这些名字**不存在**（调用 NameError，显式 import 报 ImportError），不做占位桩。

它不属于 CLI 四层架构的在线路径，而是**策略进程内的旁路**：日志同步、交易信号转发、失败告警。

## 功能矩阵

| 能力 | 说明 |
|------|------|
| 日志同步 | 策略侧日志同步到聚宽研究环境 `log/jqbot_*.log` |
| 信号转发 | `order_*` 等信号推到当前装的交易桥（QMT / miniQMT / 同花顺 / 中信，四选一） |
| 装饰器矩阵 | 按 `trade_mode × env` 包装 `order_*` / `send_message` |
| 飞书告警 | 委托失败等路径尝试 `send_message` 通知 |
| 对账 | ths 桥 `check_ths_jq_sync`、zx 桥 `check_jq_sync`，都保留 `check_qmt_jq_sync` 同名别名 |

## 信号通道（同花顺桥为例）

`jqtrade_ths.py` 把 `order_*` 拦截后落到同花顺路径：

- 信号发到跟单器 `POST /signal`（Bearer `THS_TOKEN`），跟单器再做比例换算/整手化/去重，
  然后用键盘在同花顺下单。按返回 `status` 判成败：`accepted`/`duplicate` = 成功，
  `filtered`/`not_following` = 失败（不会重试 —— 跟单器按 `signal_id` 去重，
  但重发会让同一单在两边各自记账）。
- 查询走 `/account` `/positions` `/orders` `/deals`，读的是**同花顺界面上正在显示的表格**，
  不是跟单器台账 —— 会切页签、和键盘下单抢界面，所以 `THS_BUY_CASH_PRECHECK` 默认关闭
  （不做买入现金预检，资金不足交给下单客户端拒单）。
- 撤单：同花顺键盘自动化无法可靠定位某笔委托，`cancel_order` 只记日志、不转发。
- **回环地址绕开系统代理**：`_ths_open()` 对 127.0.0.1 / localhost / ::1 用空
  `ProxyHandler`。开着 Clash 之类系统代理时，`urllib` 默认会把本机请求也转给代理，
  桥一条都收不到，却报 404 / 网络异常 —— 极易误判成「桥没启动」。

## 设计要点

1. **import 即接入**：`from jqtool import *` 完成 setup；避免策略里写一堆样板。
2. **request_id 贯穿订单链**：同一次下单的信号、预检、调用、响应共享 id，便于 grep 串联。
3. **金额预检与整手化**：`push_order` 在真正下单前做 cash 调整；调整与跳过用不同日志级别。
4. **test / live 分离**：test 模式装饰器照常安装，但各桥的转发层策略不同 ——
   大 QMT 只提示「此功能已停用」，mini 临时关服务端开关后照发，
   同花顺提示已停用不发信号，中信只在回测真转发（模拟盘里降级回 off 并警告）。
5. **read 操作默认安静**：`get_asset` / `positions` 等只在错误时打日志，降噪。

## 日志标签设计

### 设计原则

- 订单流内日志**必带 request_id**，`grep <id>` 看到整条链。
- 错误路径必带 reason / 状态语义，便于直接看根因。
- 金额预检分两级：INFO=已调整，WARN=跳过。
- 跟单器返回 `status` 按语义判成败，不只看 HTTP 码。

### 标签速查（同花顺桥）

| 标签 | 级别 | 函数 | request_id | 说明 |
|------|------|------|------------|------|
| `[THS最终下单]` | DEBUG | push_order | ✓ | 实际发给跟单器的最终 amount |
| `[THS金额预检]` | INFO/WARN | push_order | ✓ | cash 调整（INFO=调整，WARN=跳过） |
| `[THS跳过]` | DEBUG | push_order | ✓ | amount ≤ 0，不转发 |
| `[THS停用]` | INFO | _notify_test_disabled | ✓ | test 模式仅提示，不转发 |
| `[THS撤单]` | INFO | push_order | ✓ | 撤单只记日志，不转发给跟单器 |
| `[THS信号]` | DEBUG | _post_signal | ✓ | 信号请求入口 |
| `[THS信号受理]` | DEBUG | _post_signal | ✓ | 跟单器返回 accepted |
| `[THS信号未执行]` | WARN | _post_signal | ✓ | filtered / not_following |
| `[THS信号失败]` | ERROR | _post_signal | ✓ | 明确失败（非成功率语义） |
| `[THS网络异常]` | DEBUG | push_order | ✓ | URLError/Timeout/Connection |
| `[THS派发异常]` | DEBUG | push_order | ✓ | dispatch 其他异常 |
| `[THS信号解析异常]` | DEBUG | push_order | ✓ | 信号解析阶段异常 |
| `[THS错误] get_*` | DEBUG | get_asset/positions/orders/trades | ✗ | 读操作失败 |
| `[参数异常]` | DEBUG | push_order | ✓ | order_value 参数非数字 |
| `[对账] [err]` / `[对账] [ok]` | DEBUG | check_ths_jq_sync | ✗ | 持仓对账结果 |
| `[配置检查]` / `[配置错误]` | DEBUG/ERROR | _check_feishu_config | ✗ | 启动期飞书配置判空 |
| `[飞书去重]` / `[飞书限速]` | INFO/WARN | _check_feishu_rate_limit | ✗ | 飞书发送防护拦截 |
| `[send_message]` | DEBUG | send_message | ✗ | 策略 globals 无 send_message 或调用异常 |

### request_id 串联示例

```
[THS最终下单] request_id=abc12345 000001.XSHE buy 500股 @10.5
[THS信号] request_id=abc12345 POST /signal action=buy
[THS信号受理] request_id=abc12345 signal_id=sig-001 status=accepted
```

### 排查对照

| 现象 | 查什么 |
|------|--------|
| 跟单器没收到信号 | 是否走到 `[THS信号]` |
| 信号被丢 | `[THS信号未执行]` 的 status（filtered / not_following） |
| 现金不足 | `[THS金额预检]` 调整后 amount |
| 飞书没通知 | `[配置检查]` 是否报空、`[send_message]` 异常标签 |
| 跟单器不通 | `[THS网络异常]` / `[THS派发异常]` |

## 与主项目的关系

| 主项目 | jqtool |
|--------|--------|
| `modules/parse/log_parser.py` 解析 `[交易]`/`[盘后]` | 策略侧按规范打日志，供回测后 parse |
| 一键回测要求策略含 `from jqtool import *` | 缺导入则校验失败 |
| 跟单信号投递/对账有对应单测家族 | 单测已随代码迁到 `LingStrategies/jqtools/tests/`（225 例） |

策略侧日志若需被 `jqcli backtest parse` 解析，必须遵守主项目日志段落规范（`[交易]` / `[盘后]`），见 `skills/jqcli-backtest-workflow.md` 与 parse 实现。
