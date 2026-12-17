---
name: jqcli
description: |
  聚宽（JoinQuant）AI Agent Skill。通过 jqcli CLI 命令实现积分任务、策略回测、研究环境文件操作、社区浏览与克隆、账号管理。
  触发场景：
  - 用户要求初始化环境 / 检查登录态与功能是否正常（setup）
  - 用户要求执行积分任务（签到+阅读）
  - 用户要求运行/取消回测
  - 用户要求查询积分
  - 用户要求管理平台策略
  - 用户要求操作研究环境文件
  - 用户要求浏览社区帖子 / 克隆社区策略
keywords: jqcli, score, query, backtest, cancel, strategy, research, community, joinquant, 聚宽, 社区
---

# JQCLI - 聚宽 AI Agent Skill

## 本文件的挂载方式

本文件与 `skills/jqcli-*.md` 都是标准 Agent Skill（YAML frontmatter 含 `name` / `description` / `keywords`）。
装进 Agent 的 skills 目录即可被自动加载（以 Claude Code / DSH 的 `~/.claude/skills/` 为例，在仓库根执行）：

```bash
mkdir -p ~/.claude/skills/jqcli
cp SKILL.md     ~/.claude/skills/jqcli/
cp skills/*.md  ~/.claude/skills/jqcli/
```

其他框架换成各自的 skills 目录。不挂载也能用——让 Agent 直接读本文件即可。

- 分模块工作流：`skills/jqcli-{auth,score,strategy,backtest,research,community}-workflow.md`
- 全部命令与参数：`docs/CLI-REFERENCE.md`（11 个顶层命令、52 个子命令）
- 人类用户手册：`docs/USAGE.md`

## Agent 使用流程

### 1. 优先直接调用 jqcli

Agent 应该直接调用 `jqcli` 命令：

```bash
jqcli score              # 执行积分任务
jqcli query             # 查询积分
jqcli backtest <文件> --start YYYY-MM-DD --end YYYY-MM-DD  # 回测
jqcli strategies list   # 策略列表
jqcli research list     # 研究环境文件
```

### 2. 安装与配置

> **自适应**：按顺序跑，每步检查当前状态决定是否跳过：
> 1. `jqcli --help` 失败 → 先安装（见下）
> 2. `jqcli setup --check --json` 看 `ready` 字段；`true` 则配置齐备，直接干活
> 3. `ready` 为 `false` → 按下面的 code 处理，或直接让用户跑 `jqcli setup`

**一条命令配齐（推荐）**：`jqcli setup` 会检查依赖与 Chromium、生成
`~/.jqcli/config.ini`、写入账号、登录，并跑一遍自检（积分查询、策略列表、
研究环境文件列表）。人类用户看到的是逐步提问；Agent 用参数一次性配齐，
stdin 不是终端时不会提问：

```bash
printf '%s\n' "$JQCLI_PASSWORD" | jqcli setup --yes --json \
  -u 13800000000 --account-name 主力 --password-stdin

jqcli setup --check --json     # 只读体检，不改配置；返回 {ready, code, checks[]}
```

**jqtools 自定义库**（可选）：库里需要填的配置（飞书告警、交易桥地址/密钥）也由
setup 管理——按功能开关收集，只问已开启功能的配置项，写进 `config.ini` 的
`[jqtools]`，登录后把注入好的 `jqtool.py` / `jqtrade.py` 上传到研究环境。
非交互时用 `--jqtools-feishu ...`、`--jqtools-trade-bridge qmt|mini|ths|zx`、
`--jqtools-qmt-server ...` 等参数，或通用 `--jqtools-set KEY=VALUE`；
`--no-jqtools` 跳过、`--no-jqtools-upload` 只存配置不上传。

`code` 取值：`OK` / `NEED_CREDENTIALS` / `NEED_CAPTCHA` / `AUTH_FAILED` /
`MISSING_DEPENDENCY` / `CONFIG_INVALID` / `NETWORK_ERROR` / `TIMEOUT`。
退出码 `0` 已就绪、`1` 未就绪、`2` 参数错误。

**安装**（要求 Python 3.10+）：

macOS / Linux：

```bash
cd /path/to/JQcli               # 项目根目录
python3 -m pip install -e .     # 装完 jqcli 就在 PATH 里
jqcli --help                    # 能打印子命令列表即成功
```

Windows（CMD / PowerShell，`python` 需在 PATH）：

```bat
cd C:\path\to\JQcli
python -m pip install -e .
python -m cli -h
```

页面交互（浏览器模式）需要内置 Chromium，**不依赖系统 Google Chrome**：`playwright install chromium`（Windows 用 `python -m playwright install chromium`）。`jqcli score` 与滑块登录已走纯 HTTP（依赖 opencv-python + Pillow，numpy 由 opencv 自动带入，随包安装），连浏览器内核都不需要。只有 `--cdp` 开发模式才去找系统 Chrome。
不方便装包时在项目根目录用模块方式跑：`python3 -m cli <命令>`（Windows 用 `python -m cli <命令>`），功能与 `jqcli` 完全一致。

手工分步的话，依次做这三步：

**添加账号**

```bash
jqcli auth add -n account1 -u 你的用户名 -p 你的密码
```

**登录**

```bash
jqcli auth login    # 生成 cookies 到 ~/.jqcli/
```

**验证**

```bash
jqcli auth status    # 显示"已登录"即登录态有效
jqcli query          # 返回当前积分（辅助冒烟）
```

## 一键回测

> **最常用的命令。** 本地策略文件 → 自动建策略 → 跑回测 → 下载日志 → 落盘到 **策略文件同目录的 `result_jq/`**，所有产物自带。

```bash
jqcli backtest ./my_strategy.py \
    --start 2026-01-01 \
    --end 2026-06-11 \
    --capital 100000
```

- **结果目录**：`./result_jq/backtest_<策略名>_<运行时间>_<起>_<止>_<资金>/` 下含 `.log` 与策略代码快照（合格凭据），以及 `summary.json` / `.trades.json` / `.holdings.json`（日志派生物）；**不生成 HTML 报告**。
- **完整流程**详见 `skills/jqcli-backtest-workflow.md`（含 `backtest all` / `parse` 等子用法）。
- **必备导入**：策略文件首行 `from jqtool import *`，否则报"策略文件校验失败"。
- **找不到日志时的兜底**：若 `result_jq/` 下没 `.log`（偶发：轮询/下载超时），日志其实还在聚宽研究环境 `logs/` 目录，可手动捞回来：
  ```bash
  jqcli research list logs                      # 在研究环境 logs/ 里找匹配文件
  jqcli research download logs/<log_name>.log ./   # 下载回当前目录
  ```
### 策略侧日志打印规范（让 `parse` 能解析）

`from jqtool import *` 之后，写交易/持仓到日志用下面的固定格式 —— `jqcli backtest parse` 正是按这套格式从 `.log` 抽数据：

```
# [交易] — 每个交易日每笔交易一行
log.info(f"[交易] 日期={date} 时间={HH:MM} 方向={买入|卖出|止损|重试} 代码={code} 价格={price} 数量={qty} 收益率={ret} 持仓天数={days} 原因={reason}")

# [盘后] — 每个交易日收盘一段；段头后紧跟 N 行持仓缩进行
log.info(f"[盘后] 日期={date} 持仓数={N} 总资产={value} 现金={cash} 当日收益={ret}")
for code, pos in positions.items():
    log.info(f"  {code}: 成本={cost} 现价={price} 浮盈={pnl} 持仓={days}天")
```

> 字段标签必须字面匹配（大小写/全半角），`{date}` 用 `YYYY-MM-DD`、`{HH:MM}` 用 24h 时分；`方向` 是自由文本（正则按 `\S+` 取），常见取值买入/卖出/止损/重试。完整字段清单见 [modules/parse/log_parser.py](modules/parse/log_parser.py) 的 3 条正则（`_TRADE_RE` / `_HEADER_RE` / `_HOLD_RE`）。
> 告警标签（同花顺桥如 `[THS委托成功]` / `[THS派发异常]`）由交易桥自己打，与 `from jqtool import *` 一并启用；jqtools 代码就在本仓库 `jqtools/`，标签全集见 [designs/07-jqtools.md](designs/07-jqtools.md)。

### `jqcli backtest parse` 解析逻辑

对上述 `[交易]` / `[盘后]` 行**逐行 re.search**（不锚定行首 —— 容忍 `[INFO]` 前缀），命中进 JSON；不规范行自动跳过、`return []` 不报错。

- **输出文件**：`<log>.trades.json` + `<log>.holdings.json` 两个 JSON（默认写入策略同目录；`--no-output` 时不写盘，仅 stdout）
- **stdout 形态**：默认打印 JSON 摘要；`--no-output --markdown` 改成 Markdown 表格


## 核心命令

| 任务 | 命令 |
|------|------|
| 初始化引导 / 体检 | `jqcli setup [--check] [--yes -u 手机号 --password-stdin]` |
| 执行积分任务 | `jqcli score` |
| 查询积分 | `jqcli query` |
| 一键回测 | `jqcli backtest <文件> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--capital N] [--frequency daily\|minute\|tick]` |
| 取消运行中回测 | `jqcli strategies cancel <回测ID>` |
| 策略管理 | `jqcli strategies <子命令>` |
| 研究环境 | `jqcli research <子命令>` |
| 自定义库（检查/配置/上传） | `jqcli tools <子命令>` |
| 浏览器规格录制 / HTTP 对照 | `jqcli probe <子命令>` |
| 社区浏览/克隆 | `jqcli community {latest\|detail\|clone-strategy}` |
| 账号管理 | `jqcli auth <子命令>` |
| 模式选择（顶层） | 默认 hybrid（HTTP 优先，白名单内失败才降级浏览器）；`--http` 强制 HTTP；`--browser`/`--agent`（等价）强制浏览器，内置 Chromium、无头、结束关闭；`--cdp` 开发模式：可见、可接管、结束保留（需系统 Chrome）；`--trace-network` 录 HAR |

### 积分任务

```bash
jqcli score              # 执行积分任务（签到 + 阅读文章），纯 HTTP，无需浏览器
jqcli query             # 查询当前积分
```

### 浏览器规格对照（probe）

浏览器那套操作是「人类在网页上该点哪里」的可执行规格，`probe` 把它录成基线，
再拿 HTTP 实现去对，暴露「HTTP 少发了哪个请求 / 字段名对不对」。

```bash
jqcli probe list                            # 已登记的规格与基线状态
jqcli probe show run_score_task             # 该操作进哪个页面、点哪些按钮、必须发哪些请求
jqcli probe record run_score_task --yes     # 真实浏览器跑一遍，写基线（会改变账户状态）
jqcli probe compare run_score_task --yes    # HTTP 跑一遍，与基线比对（退出码 1 = 有缺失）
```

`missing` 只按规格里的**关键请求**判定，`extra` 只提示 HTTP 多发的 POST；
当日任务已完成时签到/阅读请求本就不会发出，属正常。
基线落在 `probe/baselines/`，可用 `JQCLI_PROBE_DIR` 指向别处。

### 配置管理

```bash
jqcli config                                  # 列出全部配置项（敏感值明文）
jqcli config get jqtools.feishu               # 查看单项
jqcli config set jqtools.feishu true          # 修改单项（按功能开关）
jqcli config set account_0.username 15500000000
jqcli config unset jqtools.feishu_app_secret  # 删除该键，回到默认值
jqcli config edit                             # 交互逐项编辑（未开启功能自动跳过）
jqcli config path                             # 配置文件路径与权限
```

键统一写成 `section.option`（`settings.active_index`、`jqtools.trade_bridge_vendor`、
`account_0.username`）。`config` 不联网、不需要登录；批量初始化仍用 `jqcli setup`。

### 自定义库（tools）

`jqtools/` 里的 `jqtool.py` 与四个交易桥之一要先注入配置再上传到研究环境。这套流程原先只在
`jqcli setup` 里跑，改完密钥想重传就得重跑初始化；`jqcli tools` 把它独立出来：

```bash
jqcli tools check                 # 只读体检：功能开关、配置是否齐全、库文件是否就位
jqcli tools show                  # 预览：每个目标文件会写入哪些常量（默认明文，--mask 隐藏）
jqcli tools config                # 按功能开关逐项询问，补配置
jqcli tools config --set feishu=true --set feishu_app_secret=xxx   # 非交互写入
jqcli tools upload                # 注入配置并上传（需登录），同名覆盖
jqcli tools upload --dry-run      # 只打印计划，不联网
```

`tools check` 有缺口时退出码 1，可直接用于脚本判断；`tools upload` 任一文件失败退出码 1。

### 登录

```bash
jqcli auth login            # 默认走 HTTP，刷新 cookie 与登录态
jqcli --cdp auth login      # 滑块连续解不开时，用可见窗口手动过一次
```

`login` 不在自动降级白名单里，但 HTTP 登录已能自己解滑块：服务端返回 `105`
（登录次数过多）时，自动取验证码图、模板匹配定位缺口、带 `valideCode` 重放同一个
登录请求，全程不开浏览器。只有连续求解失败时才需要 `jqcli --cdp auth login` 在可见
窗口里手动过一次；登录成功后 cookie 落盘到 `~/.jqcli/`，后续 HTTP 命令直接复用。

更多认证管理（status / update / list / switch / add 等）见 `skills/jqcli-auth-workflow.md`。

### 回测历史


```bash
# backtest 有 4 个子命令: run / history / all / parse
jqcli backtest history               # 列出本地回测历史（SQLite 落盘记录）
jqcli backtest history <回测ID>      # 查看单条记录详情
jqcli backtest all                   # 聚宽平台最近 10 条回测
                                       # 字段: 策略名 / 创建时间 / 时间范围 / 资金 / 状态 / 收益 / 回撤 等
jqcli backtest parse <log_file>      # 解析本地 .log 提取 [交易] 和 [盘后] 数据
```

### 策略管理

```bash
jqcli strategies list                    # 列出所有策略
jqcli strategies create <名称> [类型]    # 创建策略
jqcli strategies show <名称>             # 终端打印策略代码
jqcli strategies code <名称> <保存路径>  # 下载策略代码到本地文件
jqcli strategies replace <名称> <文件>    # 替换策略代码
jqcli strategies rename <名称> <新名>    # 重命名策略
jqcli strategies delete <名称...>       # 删除策略（支持单个或多个）
jqcli strategies run <名称> [--start ...] # 运行回测
jqcli strategies cancel <回测ID>          # 取消正在运行的回测
jqcli strategies history [OPTIONS]        # 回测历史管理（见下方）
jqcli strategies result <回测ID>          # 查看回测结果
jqcli strategies error <回测ID>           # 查看错误日志
```

#### 回测历史（history 子命令）

```bash
jqcli strategies history --strategy <策略名>     # 列出该策略的回测记录
jqcli strategies history stats <回测ID>      # 查看统计指标
jqcli strategies history log <回测ID>        # 查看日志
jqcli strategies history trades <回测ID>     # 查看每笔交易（买卖/价格/数量）
jqcli strategies history positions <回测ID>  # 查看每日持仓（日期/股票/市值）
jqcli strategies history detail <回测ID>     # 查看详情（含源码）
jqcli strategies history delete <回测ID>     # 删除记录
```

> ⚠️ **`strategies history log / trades / positions` 返回数据可能不全**
>
> - 三个接口（日志/交易明细/每日持仓）后端都可能截断数据，返回条数少于实际回测区间
> - **完整数据建议用 `jqcli backtest <策略文件> --start ... --end ...` 一键回测**，日志会自动落盘到 `result_jq/` 目录下
> - 也可在策略代码中用 `log.info()` 输出关键数据（order/持仓/信号），回测后从落盘日志解析

### 取消回测

```bash
jqcli strategies cancel <回测ID>    # 取消正在运行的回测
```

- 默认走 POST `/algorithm/index/cancel?ajax=1` + `window.tokenData` token，0.9s 完成
- 仅能取消 running 状态的回测；done/cancelled/failed 状态会早退报"不在运行中"
- 历史 API 状态更新有 30+ 秒延迟，但平台页面实时显示"已取消，实际耗时XX"
- 回测时长按"实际耗时"扣免费配额，立即取消几乎不消耗
- 实现见 [transport/backtest.py:488](transport/backtest.py) `cancel_backtest_via_http`

### 研究环境文件

```bash
jqcli research list [子目录]            # 列出文件
jqcli research show <文件名>            # 查看文件内容
jqcli research upload <本地文件>         # 上传文件
jqcli research download <文件名> [目录]  # 下载文件
```

## 全局参数

| 参数 | 用途 |
|------|------|
| `--json` | 所有命令支持，输出结构化 JSON（Agent 推荐）。**写在子命令之后**：`jqcli query --json`；放前面会被子命令默认值覆盖而静默失效 |
| `--account <账号>` | 临时指定账号执行本次命令（**不改默认账号配置**）。支持索引/名称/手机号（`1`/`account2`/`15500000000`），**必须在子命令前**：`jqcli --account 1 strategies list`（多命令支持，不止 `auth`） |
| `--cookies-file <路径>` | 指定 cookies 文件（更底层的兜底，--account 走不通时再用） |
| `--http` | 顶层 flag：纯 HTTP 模式（失败直接返回，不 fallback 到浏览器） |
| `--browser` / `--agent` | 顶层 flag：强制浏览器模式，两者完全等价。Playwright 内置 Chromium、无头、独立 context，命令结束**自动关闭**，不依赖系统 Chrome |
| `--cdp` | 顶层 flag：**开发模式**，不是常规入口。窗口可见、可接管本地 9222 上的 Chrome（含你手动登录的会话），命令结束后**不关闭浏览器**，留给开发期回看。需要系统 Chrome |
| `--debug` | 调试模式，截图存到 `~/.jqcli/img/` |
| `--trace-network` | 顶层 flag：浏览器模式下录制网络请求到 `~/.jqcli/traces/*.har`，用于排查 HTTP 实现 |
| `--use-credit` | backtest 子命令专属：**扣积分续跑**——免费时长用尽时消耗积分继续（默认不传=不扣；扣积分属于危险操作，用户明确指示才用） |

## 社区浏览与策略克隆

浏览聚宽社区帖子、查看详情（含回测统计）、克隆帖子里的策略到自己的策略库。详见 `skills/jqcli-community-workflow.md`。

```bash
jqcli community latest                              # 列出最新帖子
jqcli community detail <帖子ID> --with-backtest-stats
jqcli community clone-strategy <帖子ID> --yes        # 一键克隆到本地
```

## 策略文件要求

执行回测的策略文件必须包含日志配置：

```python
from jqtool import *
# import 阶段自动 setup，策略结束时自动 flush，无需手动调用
```

> **沙盒兼容**：`jqtool` 是聚宽平台沙盒里的固定命名，上传时文件就叫 `jqtool.py`（源码在本仓库 `jqtools/`，由 `jqcli tools upload` 注入配置后上传），按 `from jqtool import *` 即可。

> 回测的起止日期必须在今天之前，否则提交时会被平台拒绝。

## Agent 行为约定

- 默认不带额外 flag 直接调用命令；遇到走不通的情况，把现象和报错报告给用户，由用户决定下一步。
- `--use-credit`（扣积分）属于危险操作，只在用户明确要求时使用；`--cdp` 会开可见窗口并接管本地 Chrome（改动的是你自己的浏览器会话），没有明确要求时不要用，默认的 hybrid/`--browser` 就够。

## 目录结构

仓库结构与各目录职责：

```
JQcli/                            # 仓库根
├── SKILL.md                      # ← 本文档（Agent 用法主文档）
├── README.md                     # 面向人类用户的说明
├── cli/                          # CLI 入口与各子命令（cli/commands/）
├── api/                          # JQClient 门面 + 调度层（api/transport/）
├── transport/                    # HTTP 端点层（httpx 直连、cookies、重试）
├── core/                         # 配置 / 状态 / 日志 / 路径 / 浏览器管理
├── modules/                      # 浏览器实现与旁路
│   ├── algorithm/                # 策略管理 / 回测
│   ├── research/                 # 研究环境文件
│   ├── score/                    # 积分任务
│   ├── history/                  # 回测历史落库（SQLite，~/.jqcli/backtest_history.db）
│   └── parse/                    # 日志解析
├── jqtools/                      # 策略侧库（jqtool.py + 四套交易桥），由 jqcli tools 注入配置并上传
├── skills/                       # 各模块 Agent 工作流（jqcli-*.md）
├── docs/                         # 用法手册（USAGE.md）与验收判据（test-guide.md）
├── designs/                      # 设计文档，05-dispatch.md 是传输模式决策的权威
└── tests/                        # pytest 单元测试 + 1 个集成 test_http_regression.py
```

## 功能验证

当用户要求"判断 jqcli 各功能是否正常 / 跑一遍 smoke test / 帮我验证回测能不能跑通"等验证类请求时：

→ 参考 [docs/test-guide.md](docs/test-guide.md)，按其中的测试命令与成功标准逐项检查。

该手册覆盖：登录态、积分任务、查询积分、策略 CRUD、回测运行、回测历史、回测结果/错误、研究环境文件、认证管理等每个命令的预期输出与判据。
