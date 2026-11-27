---
name: jqcli-backtest-workflow
description: |
  聚宽一键回测工作流。通过 jqcli backtest 命令实现本地策略文件自动创建策略、运行回测、下载日志全流程。
  命令：jqcli backtest run <文件> --start YYYY-MM-DD --end YYYY-MM-DD [--capital N]
  结果：回测指标输出 + 日志保存到 result_jq/ 目录
keywords: jqcli, backtest, 回测, 一键回测, jqcli backtest
---

# JQCLI 一键回测工作流

## 概述

`jqcli backtest` 用 **第一位置参（`command_or_file`）** 决定走哪条分支——它是关键字分派，**不是真正的 subparser**：

| 关键字 | 等价于 | 用途 |
|--------|--------|------|
| _缺省/_.py 文件/策略名_ | `backtest run` | 一键回测（创建策略 + 跑 + 下载日志全流程） |
| `history` | — | 本地 SQLite 回测历史（落盘记录） |
| `all` | — | 聚宽平台账号下最近 10 条回测 |
| `parse` | — | 解析本地回测日志（提取交易 + 持仓） |

> 简写 `jqcli backtest <file>` 等价于显式 `jqcli backtest run <file>`——两种写法随选。

参数来源：`cli/__main__.py:619` (`backtest_parser` 注册 `command_or_file` / `backtest_id` / `log_file` 三个位置参)；分发逻辑在 `cli/commands/backtest.py:35` (`run_backtest_dispatch`)。

## `backtest run` 一键回测

```bash
# 本地策略文件一键回测（两种写法等价）
jqcli backtest /path/to/my_strategy.py \
    --start 2026-01-01 \
    --end 2026-06-11 \
    --capital 100000
jqcli backtest run /path/to/my_strategy.py \
    --start 2026-01-01 \
    --end 2026-06-11 \
    --capital 100000

# 平台已有策略的回测（不上传代码，走 strategies 子命令）
jqcli strategies run 策略名称 \
    --start 2026-01-01 \
    --end 2026-06-11 \
    --capital 100000
```

### 参数说明

| 参数 | 必填 | 说明 |
|------|------|------|
| `策略文件` | 是 | 本地 .py 文件路径（`backtest` 只跑本地策略；平台已有策略用 `strategies run <名称>`） |
| `--start` | 是 | 开始日期 YYYY-MM-DD |
| `--end` | 是 | 结束日期 YYYY-MM-DD |
| `--capital` | 否 | 起始资金，默认 100000 |
| `--frequency` | 否 | 频率：daily/minute/tick，默认 daily |
| `--use-credit` | 否 | **扣积分续跑**：免费时长用尽时消耗积分继续（默认不传=不扣；扣积分属于危险操作，用户明确指示才用） |


### 输出解读

回测成功后输出：

```
回测完成! backtest_id=<ID>
  状态: 回测完成
  日期范围: 2026-01-01 ~ 2026-06-11
  策略收益: 15.23%
  年化收益: 28.45%
  最大回撤: 8.32%
  夏普比率: 1.85
```

### 结果目录

```
策略文件所在目录/
├── my_strategy.py              # 策略文件
└── result_jq/
    └── my_strategy_YYYYMMDD_HHMMSS_2026-01-01_2026-06-11_100000/
        ├── my_strategy.py           # 策略副本
        ├── summary.json              # 回测结果摘要
        ├── report.html               # HTML 可视化报告
        └── *.log                     # 日志文件
```

### 日志没落盘时的兜底（`result_jq/` 下无 `.log`）

`jqcli backtest` 跑完后，框架会自动在研究环境 `logs/` 里找匹配的日志（按 runtime 段 `YYYYMMDD_HHMM` 精确匹配，详见 `api/client.py:1163 _find_backtest_log`），再下载到 `result_jq/`。这一步偶发失败（轮询/下载超时、文件名 6 段 vs 2 段跨分钟边界，参见 `tests/test_find_backtest_log.py`）。

日志其实仍在聚宽研究环境的 `logs/` 目录里，可以手动捞：

```bash
# 1. 查看研究环境 logs/ 下的所有 .log
jqcli research list logs

# 2. 按运行时段找（文件名通常是 mode_YYYYMMDD_HHMM_日期_日期_资金.log）
#    例如 6 段：backtest_20260902_1030_2026-01-01_2026-06-11_100000.log

# 3. 下载到当前策略目录（save_dir 可省，默认当前目录）
jqcli research download logs/<log_name>.log ./

# 4. 用 parse 解析提取交易/持仓
jqcli backtest parse <log_name>.log --no-output --markdown
```

> 排查思路：`logs/` 列表无文件基本意味着策略没装日志钩子；先确认策略首行 `from jqtool import *` 是否存在（import 阶段会自动 `setup_quant()` 注册 `write_func`，否则 `_flush_buffer` 直接 return，详见 LingStrategies 仓库的 `jqtools/jqtool.py`）。


## `backtest history` 本地 SQLite 回测历史

查本地 SQLite 落盘记录（`run` 子命令跑完后 result_jq/ 目录自动写入）。纯本地操作。

```bash
# 列出指定策略的回测记录（默认 50 条；--strategy 强烈建议必填，否则返回所有策略）
jqcli backtest history --strategy my_strategy

# 筛选失败回测
jqcli backtest history --strategy my_strategy --status failed

# 自定义排序 / 取前 20 条
jqcli backtest history --strategy my_strategy --sort created_at --order desc --limit 20

# 按位置参查单条回测详情（从本地 SQLite 查一条）
jqcli backtest history <回测ID>
```

参数：`--strategy`（强烈建议必填，否则返回所有策略的记录）、`--status`（done/failed/running；不传=不过滤）、`--limit`（返回条数，默认 50）、`--sort`（排序字段，默认 `created_at`）、`--order`（asc/desc，默认 desc）。
注意：`<回测ID>` 是 **位置参**（不是 `--strategy`），单独使用查单条记录，与 `--strategy` 列表模式互斥。


## `backtest all` 聚宽平台最近 10 条回测

查聚宽平台账号下最近 10 条回测记录（不是本地 SQLite 落盘的，是平台完整数据）。

```bash
jqcli backtest all                  # 平台最近 10 条回测
```

走 HTTP 端点（`/algorithm/backtest/items` + `/statsList`），失败时显式报错。

### HTTP 实现细节（三阶段请求）
1. `GET /algorithm/backtest/all` → 解析 `window.tokenData.value` 拿 token
2. `GET /algorithm/backtest/items?page=1&limit=10&token=...` → 基础列表
3. `POST /algorithm/backtest/statsList?backtestIds=...,...&ajax=1` → 每条详细指标
4. 合并 items + statsList → 18 列 dict

> ⚠️ 注意：`backtestIds` 必须在 URL query 里（`params`），放 body 会 400

### 字段说明
| 字段 | 来源 | 说明 |
|------|------|------|
| 策略名 | items.name | 聚宽策略名 |
| 创建时间 | items.addTime | `YYYY-MM-DD HH:MM:SS` |
| 时间范围 | items.startTime + endTime | `YYYY-MM-DD ~ YYYY-MM-DD` |
| 资金 | items.baseCapital | 整数（元） |
| 状态 | items.statusText | 完成 / 失败 / 运行中 / 已取消 / 未开始 |
| 收益 | statsList.stat.algorithm_return × 100 | 带正负号的百分数 |
| 回撤 | statsList.stat.max_drawdown × 100 | 百分数 |

## `backtest parse` 解析本地回测日志

从本地 `.log` 文件提取 `[交易]` 和 `[盘后]` 数据。

```bash
# 解析交易 + 持仓,写入 .json
jqcli backtest parse <log_file>

# 输出到 stdout (Markdown 表格)
jqcli backtest parse <log_file> --no-output --markdown
```


### 解析规则（按 `modules/parse/log_parser.py`）


逐行 `re.search()`（**不锚定行首**——容忍聚宽日志自带的 `[INFO]` 时间戳前缀），命中按下面规则落 JSON；不规范行自动跳过，`return []` 不抛错。3 条正则：

| 正则 | 匹配行格式 | 字段数 |
|------|-----------|--------|
| `_TRADE_RE` | `[交易] 日期=… 时间=… 方向=… 代码=… 价格=… 数量=… 收益率=… 持仓天数=… 原因=…` | 9 |
| `_HEADER_RE` | `[盘后] 日期=… 持仓数=N 总资产=… 现金=… 当日收益=…` | 5 |
| `_HOLD_RE` | `  代码: 成本=… 现价=… 浮盈=… 持仓=N天`（**2 空格缩进**，紧跟段头 N 行） | 5 |

### 解析产出（JSON 字段格式）

`<log_file>` 默认同目录写出两个 JSON（用 `--no-output` 只 stdout 不写盘）：

| 输出文件 | 顶层字段 | 来源 |
|----------|----------|------|
| `<log>.trades.json` | `list[dict]`，每条：`date` / `time` / `direction` / `code` / `price`(float) / `quantity`(int) / `return_rate` / `hold_days`(int) / `reason` | `_TRADE_RE` → `_build_trade` |
| `<log>.holdings.json` | `list[DailySnapshot]`，每条：`date` / `positions_count`(int) / `total_value`(float) / `cash`(float) / `daily_return` / `holdings`(list，每项 `code` / `cost` / `price` / `pnl` / `hold_days`) | `_HEADER_RE` + `_HOLD_RE` → `_build_position` |

空仓日 `holdings` 是空列表（不是 None）。`[盘后]` 之间允许多行其他日志 — 解析器靠段头/段体区分，不被中间行干扰。

### 策略侧怎么写才能让 parse 拿到数据

`jqcli backtest parse` 只识别 `[交易]` / `[盘后]` 两种 marker；其他 `log.info(...)` 内容不影响 JSON 字段提取。常用写法：

```python
log.info(f"[交易] 日期={date} 时间={HH:MM} 方向=买入 代码={code} 价格={price} 数量={qty} 收益率={ret} 持仓天数={days} 原因={reason}")
log.info(f"[盘后] 日期={date} 持仓数={N} 总资产={value} 现金={cash} 当日收益={ret}")
for code in positions:
    log.info(f"  {code}: 成本={cost} 现价={price} 浮盈={pnl} 持仓={days}天")
```

字段标签必须**字面匹配**（大小写/全半角），日期用 `YYYY-MM-DD`、时间用 24h `HH:MM`。不匹配的行会被跳掉，**不回填默认**——所以漏字段就是漏字段。


## `strategies result/error` 查聚宽平台单条回测结果/错误

`backtest all` 列出最近 10 条摘要，`strategies result/error` 查单条完整详情/错误日志：

```bash
# 查看回测结果详情（聚宽平台）
jqcli strategies result <回测ID>

# 查看失败回测的错误日志（聚宽平台）
jqcli strategies error <回测ID>
```

## 完整工作流示例

```bash
# 1. 执行一键回测
jqcli backtest run ./my_strategy.py --start 2026-01-01 --end 2026-06-11 --capital 100000

# 2. 查看回测结果（从输出获取 backtest_id）
# 回测会自动完成：创建策略 -> 替换代码 -> 设置参数 -> 运行 -> 下载日志

# 3. 查看历史（本地 SQLite）
jqcli backtest history --strategy 我的策略

# 4. 看聚宽平台最近 10 条（含更老的记录）
jqcli backtest all

# 5. 看单条详情
jqcli strategies result <回测ID>
```

## 交易记录为空的自检


> **最常见原因：策略侧日志格式不规范（标签字面不符 / 字段缺失 / 顺序错）。** 下面按"先确定范围、再定位根因"的顺序排查。整套流程纯本地，不依赖聚宽服务。

>### 0. 症状识别

`jqcli backtest parse <log>` 跑完后看 `<log>.trades.json`（或 stdout JSON）。如果顶层是 `[]` / `{"trades": [], "holdings": [...]}`，进入下一步；如果是 `<log>.trades.json` 不存在，先看上一节「日志没落盘时的兜底」把日志捞回来。

```bash
# 快速看 trades.json 是否真空
jq '. | if (.trades? // .) == [] then "EMPTY: trades=0" else "OK" end' <log>.trades.json 2>/dev/null \
    || cat <log>.trades.json | python3 -c "import json,sys; d=json.load(sys.stdin); print('trades:', len(d.get('trades', d) if isinstance(d, dict) else d))"
```

**判定阈值**：单次回测期 ≥ 30 个交易日、`trades < 1` 即视为空（要排查）；`≥ 1` 但远少于期望频率，进入「C 信号频率」分支。

### 1. 拿原日志先确认 parse 真没匹配上（而不是 parse 漏了）

不要只看 `parse` 输出 — 它会**静默跳过**所有不规范行（见 [modules/parse/log_parser.py:73, 88](modules/parse/log_parser.py)），不报错。

```bash
# 看原日志里实际有几行 [交易] / [盘后]，跟 JSON 数量对比
grep -c '\[交易\]' <log>
grep -c '\[盘后\]' <log>

# 抽样看一行原日志（确认是不是规范格式）
grep -m1 '\[交易\]' <log>
```

如果 `grep` 数明显 > `trades` JSON 数，说明日志里有 `[交易]` 但 parse 没匹配上 → **进入 A3/A4 字面校验**分支。如果 `grep` 数本身就是 0 → **进入 B 日志根本没写出来**分支。

### 2. 根因分类诊断

| 类 | 现象（按 `trades` 数 vs `grep -c '\[交易\]'`） | 最常见原因 | 直接验证命令 |
|----|---------------------------------------------|------------|--------------|
| **A. 字面不符** | `trades < grep`（parse 静默丢了） | 字段标签、大小写、全半角、顺序错 | 看原日志对比 [`_TRADE_RE`](modules/parse/log_parser.py) |
| **A1. 缺 `from jqtool import *`** | `trades = grep = 0`，且 `result_jq/<策略>/` 下根本**没有 `.log` 文件** | `_default_ctx.write_func` 是 None，`_flush_buffer` 直接 `return`（LingStrategies 仓库 `jqtools/jqtool.py`） | `head -1 <策略>.py` |
| **A2. 用 `log.xx` 但 xx 不在 setup_quant 注册的 7 个 level 列表** | `trades = grep = 0`，但策略里有调用 | `setup_quant` 把 `info/warn/error/debug/warning/critical/exception` 都 wrap（LingStrategies 仓库 `jqtools/jqtool.py`），但 `log.notice` / `log.trace` 等自定义 method 不会进 buffer | `grep '\[交易\]' <log>`；策略里只留 `log.info/warn/error/debug` 之一即可 |

| **A3. 字段标签字面不符** | `trades < grep` | 半角空格 / 全半角冒号 / 缺 `=` / 中文标点 | `grep -m1 '\[交易\]' <log>` 对照上文「解析规则」段落 |
| **A4. 字段顺序错** | `trades < grep` | 用户写成 `[交易] 时间=... 日期=...` 之类 | 同 A3 |
| **B. 日志根本没写出来** | `trades = grep = 0`，且研究环境 `logs/` 下也没对应文件 | A1 / 平台引擎没 flush / 策略根本没触发 `log.info('[交易]...')` 的条件 | `jqcli research list logs` 看运行时段文件是否齐全 |
| **C. 信号频率问题** | `trades ≥ 1` 但远少于期望 | 策略条件太严 / 资金不足买不起整手 / 板块池问题 | `jqcli strategies result <回测ID>` 看 stats + signals 列表 |
| **D. 时间段/股票池过滤** | `trades = 0`，但 `grep` ≥ 1 且 parse 拿到 ≥ 1（显然矛盾，跳过）| — | — |

### 3. 各根因怎么修

- **A1 — 缺 jqtool 导入**：策略首行加 `from jqtool import *`（`setup_quant()` 会在 import 阶段自动注册 `write_func` 和 stdout 捕获，详见 LingStrategies 仓库 `jqtools/jqtool.py`）。修完**重新跑回测**——老日志无救。

- **A2 — log method 不在注册列表**：策略里调用 `log.notice` / 自定义 level 等未注册 method，加 `_log_decorator` 不会被 wrap → 直接走原 `log_obj` 方法不进 buffer。改用 `log.info/warn/error/debug` 之一即可（LingStrategies 仓库 `jqtools/jqtool.py`）。
- **B — 日志根本没写**：先排查 `from jqtool import *` 是否在；如已在，研究环境 `logs/` 下文件**也找不到**说明平台引擎没 flush —— 偶尔发生，重跑一次。
- **A3 / A4 — 字段字面不符**：模板改字段顺序 + 字面量对齐（参考上文「策略侧怎么写才能让 parse 拿到数据」段的 Python 模板），重新跑。

### 4. 验证修复

修完策略后跑一遍：

```bash
jqcli backtest <策略.py> --start ... --end ... --capital 100000
jqcli backtest history <回测ID> | grep .log               # 找到这次回测对应的日志
jqcli backtest parse result_jq/<策略>_<戳>/run.log --no-output --markdown
```

期望：stdout 出现"交易记录（共 N 条）"表格 + N ≥ 期望频率（一般 ≥ 5 笔）。

### 5. 防回归的单元测试

`tests/test_log_parser.py` 已存在，重点 case 直接搬过来当 smoke test：

```python
# tests/test_log_parser.py 里的关键样例
PREFIX = "[2026-06-01 15:30:00] [INFO] "
# [交易] 9 字段全 → parse_trades 返回 1 条
# [盘后] + N 行持仓 → parse_holdings 返回 1 个 snapshot
# 只有 [INFO] 没有 [交易] → parse_trades 返回 []
# 字段不全的 [交易] → parse_trades 静默返回 []
```

写完策略后，把自己的 `log.info('[交易]...')` 模板拼一行 → 跑 `python3 tests/test_log_parser.py` → 看自己模板能不能被正确解析。


## 常见错误

| 错误 | 原因 | 解决 |
|------|------|------|
| "策略名称与文件名不匹配" | 历史 setup_log_sync() 参数与文件名不一致 | 已废弃，无需处理 |
| "策略文件校验失败" | 缺少 jqtool 导入 | 添加 `from jqtool import *` |
| "日期格式无效" | 日期格式不正确 | 使用 YYYY-MM-DD 格式 |
| HTTP 400（backtest all）| 通常是 cookie 过期或 token 失效 | 重新 `jqcli auth login` |

## JSON 输出

所有命令支持 `--json` 输出结构化结果：

```bash
jqcli --json backtest run /path/to/strategy.py --start 2026-01-01 --end 2026-06-11
jqcli --json backtest all
jqcli --json strategies result <回测ID>
```

## 与 jqdata 的关系

| 数据源 | 回测方式 | 说明 |
|--------|---------|------|
| jqdata | `jqcli backtest run` | 聚宽平台回测，使用聚宽数据 |
| lingdata | 本地回测 | 本地数据源，LINGDATA 子模块 |

策略中 `from jqdata import *` 使用聚宽数据时，必须通过 `jqcli backtest run` 执行。
