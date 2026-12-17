# JQCLI 用户使用手册

## 目录

1. [项目概述](#1-项目概述)
2. [安装与配置](#2-安装与配置)
3. [Python API 速查表](#3-python-api-速查表)
4. [CLI 命令详解](#4-cli-命令详解)
5. [回测完整流程](#5-回测完整流程)
6. [浏览器与传输模式（开发者参考）](#6-浏览器与传输模式开发者参考)
7. [jqtools 上传工具](#7-jqtools-上传工具)
8. [常见问题](#8-常见问题)
9. [AI Agent 集成（Skill 安装）](#9-ai-agent-集成skill-安装)

---

## 1. 项目概述

JQCLI 是聚宽（JoinQuant）平台的操作工具集，覆盖积分、策略、研究环境、回测、社区等场景。底层采用 **4 层架构**（CLI → 业务编排 → 调度 → 实现），默认是 **hybrid 模式**：HTTP 优先 + 浏览器降级。模式决策集中在 `api/transport/dispatcher.py`，业务层（`api/client.py`）不知道当前 mode。

| 模式 flag | 行为 |
|----------|------|
| **（默认）** | hybrid：HTTP 优先，失败按 `FALLBACK_WHITELIST` 决定是否降级浏览器 |
| `--http` | 强制 HTTP（失败直接报错，不降级） |
| `--browser` / `--agent` | 强制浏览器：Playwright 内置 Chromium、无头、独立 context，结束后自动关闭，不依赖系统 Chrome |
| `--cdp` | **开发模式**，非常规入口：窗口可见，可接管本地 9222 上的 Chrome（含手动登录的会话），结束后保留浏览器。需要系统 Chrome |

`BROWSER_ONLY_OPERATIONS = {}` — 当前没有浏览器独占操作（积分任务已于 2026-11-28 改为纯 HTTP）。
`FALLBACK_WHITELIST = {"update_auth", "get_backtest_trades", "get_backtest_positions", "run_score_task"}` — 这些 op 在 hybrid 模式 HTTP 失败时 fallback 浏览器。

**哪些命令必须开浏览器、哪些只是可能降级**，见 README 的「哪些功能必须用浏览器」一节。这里强调两点：

- `login` **不在**白名单里，但 HTTP 登录已能自己解滑块：服务端返回 `105`（登录次数过多）时自动取验证码、模板匹配定位缺口、带 `valideCode` 重放，全过程不开浏览器。只有连续求解失败时才需要 `jqcli --cdp auth login` 在可见窗口里手动兜底。
- `score` 不再需要浏览器：HTTP 路径会先访问积分页建立上下文，读 `getTaskInfo` 判断签到/阅读是否已完成，领奖走 `receiveCredits`（`appKey` + `appSecret` + 滑块 `valideCode`）。
  注意签到状态以 `taskList.login.status == 1` 为准——**未签到时 `login` 键根本不存在**，不能当作"已完成"。
  阅读任务会先打开一篇文章详情页并上报 `postView`（只打开社区列表页无效），上报失败则不发领取请求。

### 核心功能

| 模块 | 功能 |
|------|------|
| **积分任务** | 自动签到 + 阅读文章领取积分 |
| **策略管理** | 创建、打开、下载策略代码、运行回测 |
| **研究环境** | 文件操作（上传/下载/删除/列出） |
| **回测执行** | 本地策略文件一键回测；回测历史（本地 SQLite 与平台）查询、统计、日志、交易、持仓 |
| **社区** | 浏览最新帖子、查看详情、克隆带回测的社区策略 |
| **结果分析** | 收益曲线、交易明细、持仓数据 |

---

## 2. 安装与配置

### 2.1 安装

要求 Python 3.10 及以上。装法只有一种：pip 安装后统一用 `jqcli` 入口。

**macOS / Linux**

```bash
cd /path/to/JQcli          # 项目根目录
python3 -m pip install -e .
```

**Windows**（CMD 或 PowerShell，`python` 需在 PATH 中）

```bat
cd C:\path\to\JQcli
python -m pip install -e .
```

`-e` 是 editable 安装：改动源码立即生效，适合自己用和二次开发。

临时试用、不想装包时，可以在项目根目录用模块方式运行，功能与 `jqcli` 完全一致：

```bash
cd /path/to/JQcli
python3 -m cli query       # Windows 用 python -m cli query
```

装完验证（Windows 若 `jqcli` 不在 PATH，把命令里的 `jqcli` 换成 `python -m cli`）：

```bash
jqcli --help          # 打印全部子命令
jqcli setup --check   # 只读体检：环境、配置、账号、登录态、接口连通性
```

浏览器模式需要 Playwright 内置 Chromium（**不需要系统 Google Chrome**），首次执行一次即可：

```bash
playwright install chromium              # macOS / Linux
python -m playwright install chromium    # Windows（playwright 可能不在 PATH）
```

卸载：`pip uninstall jqcli`，再按需删掉 `~/.jqcli/`（配置、登录态、日志都在那里）。

### 2.2 配置

一条命令配齐（推荐）：

```bash
jqcli setup
```

它会检查依赖与 Chromium、生成配置文件、写入账号、登录，然后跑一遍自检（积分查询、
策略列表、研究环境文件列表）。重复执行安全，已就绪的步骤会跳过。没有交互终端时
（Agent / CI）用参数一次配齐，不会提问：

```bash
printf '%s\n' "$JQCLI_PASSWORD" | jqcli setup --yes --json \
  -u 13800000000 --account-name 主力 --password-stdin

jqcli setup --check --json    # 只读体检，返回 {ready, code, checks[]}
```

| 参数 | 说明 |
|---|---|
| `--yes` | 关闭提问；stdin 不是终端时也会自动关闭 |
| `-u/--username`、`-n/--account-name` | 账号手机号与显示名 |
| `--password-stdin` | 从 stdin 读密码，避免进 shell 历史与进程列表 |
| `-p/--password` | 直接传密码，会出现在进程列表，仅兜底 |
| `--accounts-file` | 批量导入账号（JSON 或 INI，`-` 读 stdin） |
| `--check` | 只读体检，不改任何配置 |
| `--force` | 覆盖同名账号 |
| `--no-login` | 只写配置不登录 |
| `--full` | 自检追加社区最新帖与本地回测历史库 |
| `--set-default` / `--no-set-default` | 是否把本次写入的账号设为默认（默认设为默认） |
| `--timeout` | 单步网络超时秒数 |

密码取值优先级：`--password-stdin` > 环境变量 `JQCLI_PASSWORD` > `--password` > 交互输入。
退出码：`0` 已就绪、`1` 未就绪（`--json` 的 `code` 给出原因）、`2` 参数错误。

也可以手工配。配置文件固定位于 **`~/.jqcli/config.ini`**，首次运行任意命令时从模板
生成一个只有 `[settings]`/`[paths]`/`[transport]` 的空骨架（模板在
`core/config.ini.example`），账号需要自己加或用 `jqcli setup`。路径可用环境变量
`JQCLI_HOME` 整体改掉。

**日常改配置用 `jqcli config`**（见 4.0.2）：它能列出并修改全部配置项，不联网、不需要登录，
比手工编辑 INI 安全（自动校验、写后 chmod 600）。下面的手工方式只在特殊场景下用。

手工填法：

```bash
# 推荐：命令行写入，自动处理索引与格式
jqcli auth add -n account1 -u 你的手机号 -p 你的密码
```

```ini
# 或者直接编辑 ~/.jqcli/config.ini
# 注意：下面的 username / password 是占位示例，原样照抄会被识别为「未配置账号」，请换成真实值
[settings]
active_index = 0                 # 当前默认账号的序号（0 表示 account_0）
max_verification_attempts = 5    # 登录验证码最大尝试次数

[account_0]
name = 主要账号
username = 155xxxxxxxx
password = your_password

[account_1]                      # 多账号依次追加
name = 备用账号
username = 139xxxxxxxx
password = your_password

[paths]                          # 相对路径基于 ~/.jqcli 解析
hk_img_path = img/xy_img.png
bg_img_path = img/yzm.png

[transport]
# 可选：手工指定 HTTP 模式的 cookie，一般不用填，登录后自动管理
# http_cookie = your_cookie_here
```

改完配置后跑 `jqcli auth login` 登录，之后 `jqcli query` 能返回积分即配置正确。

### 2.3 多账号切换

```bash
# 使用默认账号（auth status 当前激活的账号）
jqcli score

# 临时切换到其他账号执行本次命令（不改默认账号）
jqcli --account account2 score
jqcli --account 1 strategies list              # 按索引
jqcli --account 15500000000 strategies list   # 按手机号
```

**`--account` vs `auth switch`：** `--account` 是临时性的，本次命令用指定账号执行，不改默认账号配置。`auth switch` 会改默认账号（写 `active_index` + `.jqcli_state.json`），后续命令都走新账号直到下次切换。临时下载/查看用 `--account`；要长期切到新账号才用 `auth switch`。

### 2.4 依赖说明

| 依赖 | 用途 | 何时用得上 |
|------|------|-----------|
| httpx | 直连聚宽接口 | 几乎所有命令（默认路径） |
| playwright | 浏览器自动化 | 浏览器模式与自动降级的操作（内置 Chromium，不依赖系统 Chrome） |
| opencv-python | 滑块缺口识别 | 登录 + 积分领奖 |
| Pillow | 图片处理 | 登录 + 积分领奖 |
| ddddocr | 文字识别 | 浏览器登录兜底 |

> `opencv-python` + `Pillow` 现在是 HTTP 登录与积分任务的必需依赖（滑块识别用模板匹配）；
> `ddddocr` 仍只服务浏览器路径的文字识别。

---

## 3. Python API 速查表

> `JQClient` 是唯一 Python API 入口；完整方法签名见 [`api/client.py`](../api/client.py)。

### 认证 / 会话

| 方法 | 说明 |
|------|------|
| `client.login()` | 执行登录（HTTP 优先）。`login` 不在降级白名单，失败即返回错误；滑块已能 HTTP 自解，连续失败时才用 `--cdp` 手动过一次 |
| `client.logout()` | 关闭浏览器，结束会话 |
| `client.keep_alive()` | 保持会话活跃（延长浏览器生命周期） |
| `client.check_auth_status()` | 检查当前认证状态 |
| `client.update_auth()` | 检查登录态 + 手机号，失效自动重新登录（降级白名单中的操作之一，另两个是回测交易与持仓查询） |
| `client.save_cookies(cookies_file?)` | 保存当前 cookies 到文件 |
| `client.har_path` | 最近一次 HAR 文件路径（需启用 `trace_network=True`，否则 `None`） |

### 积分模块

| 方法 | 说明 |
|------|------|
| `client.run_score_task()` | 执行积分任务（签到 + 阅读，纯 HTTP） |
| `client.query_score()` | 查询当前总积分 |

### 策略管理

| 方法 | 说明 |
|------|------|
| `client.list_strategies()` | 列出所有策略 |
| `client.create_strategy(name, type)` | 创建策略（`type`：`empty` / `stock` / `future` / `margin` / `multi_factor` / `portfolio`） |
| `client.open_strategy(name)` | 打开策略（返回元信息） |
| `client.get_strategy_code(name, save_path?)` | 获取策略代码（传 `save_path` 则写入本地文件） |
| `client.replace_strategy_code(name, file_path)` | 用本地文件替换策略代码 |
| `client.rename_strategy(name, new_name)` | 重命名策略 |
| `client.delete_strategy(name)` | 删除单个策略 |
| `client.delete_strategies(names)` | 批量删除策略（HTTP 模式一次请求完成） |
| `client.run_backtest(name?, file_path?, ...)` | 一键回测：传 `file_path` 则先上传再跑；只传 `name` 则跑已有策略 |
| `client.run_strategies(name, start_date?, ...)` | 直接跑平台上已有策略的回测（不负责上传代码） |

### 回测管理

| 方法 | 说明 |
|------|------|
| `client.get_strategy_history(name)` | 获取策略的回测历史 |
| `client.list_backtests(strategy_name, status?)` | 列出指定策略的回测记录（strategy_name 必填） |
| `client.get_backtest_statistics(backtest_id)` | 获取回测统计指标 |
| `client.get_backtest_logs(backtest_id, offset?)` | 获取回测运行日志 |
| `client.get_backtest_detail(backtest_id)` | 获取回测详情（含源码） |
| `client.get_backtest_result(backtest_id)` | 获取回测结果（汇总指标 + 数据结构） |
| `client.get_backtest_error(backtest_id)` | 获取失败回测的错误日志 |
| `client.delete_backtest_record(backtest_id, compile_only?)` | 删除平台侧回测记录（`compile_only` 只删编译记录） |
| `client.parse_log_trades(log_path)` | 解析本地日志，提取所有 [交易] 行（纯本地） |
| `client.parse_log_holdings(log_path)` | 解析本地日志，提取所有 [盘后] 段（纯本地） |

### 研究环境文件

| 方法 | 说明 |
|------|------|
| `client.list_research_files(subdir?)` | 列出文件（支持子目录） |
| `client.show_research_file(name)` | 查看文件内容（不写入本地） |
| `client.create_research_file(name, type)` | 创建文件（`type`：`notebook` / `text` / `folder` / `terminal`；不传则按后缀判断，`.ipynb` 视为 notebook，其余为 text） |
| `client.delete_research_files(names, permanent?)` | 删除文件（`permanent=True` 不进回收站） |
| `client.rename_research_file(old, new)` | 重命名文件 |
| `client.download_file(name, save_dir?)` | 下载文件 |
| `client.upload_file(local_path)` | 上传文件 |

### 社区模块

| 方法 | 说明 |
|------|------|
| `client.list_community_posts(page_size?, max_pages?, until?, tags?, since_id?)` | 列出社区帖子（支持分页 / 标签 / 增量拉取） |
| `client.get_community_post_detail(post_id, reply_page?, reply_pages?, with_backtest_stats?)` | 获取帖子详情（含讨论区） |
| `client.clone_community_strategy(post_id, backtest_id?, reply_id?)` | 从帖子（或回复）克隆策略 |

---

## 4. CLI 命令详解

本章讲用法与典型组合；**全部命令与参数的逐条清单见 [CLI-REFERENCE.md](CLI-REFERENCE.md)**（11 个顶层命令、52 个子命令，由 `--help` 输出整理）。

### 4.0 命令分类

CLI 命令分为**纯本地命令**和**网络相关命令**两类：

#### 本地命令（主要操作本地配置与缓存）

这些命令不需要平台接口就能完成；个别命令（如 `auth status`）在有 cookie 时会顺带联网校验一次：

| 命令 | 说明 |
|------|------|
| `auth status` | 检查认证状态（主要查本地 cookies；有 cookie 时会联网校验一次有效性） |
| `auth list` | 列出所有已配置账号 |
| `auth logout` | 清除登录态缓存 |
| `auth switch <索引>` | 切换账号 |
| `auth delete <索引>` | 删除账号 |
| `auth rename <索引> -n <新名>` | 重命名账号 |
| `auth add -n <名称> -u <用户名> -p <密码>` | 添加账号（仅写本地配置） |
| `backtest history` | 列出本地回测历史（SQLite） |
| `backtest history <回测ID>` | 查看本地单条回测记录详情 |
| `backtest parse <log-file>` | 解析本地日志（提取 [交易] + [盘后]） |
| `backtest parse trades <log-file>` | 只解析交易记录 |
| `backtest parse holdings <log-file>` | 只解析每日持仓 |
| `config [list\|get\|set\|unset\|edit\|path]` | 查看/修改全部配置项（不联网、无需登录） |
| `tools [check\|show\|config\|upload]` | 自定义库的配置检查、补充与上传 |
| `probe [list\|show\|record\|compare]` | 浏览器操作规格录制 + HTTP 实现对照 |

#### probe：拿浏览器当规格

浏览器那套操作不是"备用实现"，而是**人类在网页上该怎么点的可执行规格**。`probe` 把它录成
基线（请求序列），再让 HTTP 实现对着跑一遍，直接暴露"少发了哪个请求 / 字段名对不对"。

```bash
jqcli probe list                        # 已登记的操作与基线状态
jqcli probe show run_score_task         # 进哪个页面、点哪些按钮、必须发哪些请求
jqcli probe record run_score_task --yes # 真实浏览器跑一遍，写基线（会改变账户状态）
jqcli probe compare run_score_task --yes # HTTP 跑一遍并与基线比对
```

- `missing` 只按规格里的**关键请求**判定（基线里混着页面加载的辅助 XHR，不参与判定）；
  `extra` 只提示 HTTP 多发的 **POST**。
- 当日任务已完成时签到/阅读请求本就不会发出，此时出现 missing 属正常。
- 基线在 `probe/baselines/`，可用 `JQCLI_PROBE_DIR` 改位置；两种模式都会真实改变账户状态，
  所以必须显式 `--yes`。
- 平台改版后先 `record` 再改 HTTP 实现，顺序别反。

#### 网络相关命令

需要连接聚宽平台，包括：`score`、`query`、`strategies`（大部分）、`backtest`（`run` / `all`）、`community`、`research`、`login` 等。

`backtest all` 查的是平台上的回测记录（HTTP 优先，`--browser` 走页面抓取），跟查本地 SQLite 的 `backtest history` 是两回事。

`setup` 是混合命令：写本地配置 + 联网登录与自检，详见下节。

### 4.0.1 初始化与自检

```bash
jqcli setup                     # 交互引导：环境 → 配置 → 账号 → 库配置 → 登录 → 库上传 → 自检
jqcli setup --check             # 只读体检，不改任何配置
jqcli setup --check --json      # 同上，输出结构化结果给脚本/Agent
```

`--check` 只读，`ready: false` 时用退出码 1 表示未就绪。

自检项分必备与可选：可选的有内置 Chromium、研究环境、社区接口、回测历史库。可选缺失不会让自检失败，但阶段行会降级成 `!`、汇总里写明「可选 N 项不可用」，每项 detail 都会点出具体影响（例如缺 Chromium 时提示「浏览器模式（--browser/--agent）、回测交易记录/持仓的浏览器抓取、auth update 的浏览器兜底均不可用（--cdp 另有系统 Chrome 前提，与此项无关）」）。

`--json` 结构：

```json
{
  "ready": true,
  "code": "OK",
  "interactive": false,
  "account": {"name": "主力", "username": "138****0000", "is_default": true},
  "steps": [{"id": "config", "status": "ok", "detail": "..."}],
  "checks": [{"id": "strategies_list", "status": "ok", "value": "397 个策略"}],
  "warnings": [],
  "next": "jqcli query"
}
```

`steps[].status` 取值 `ok`/`created`/`skipped`/`failed`/`unverified`；
`code` 取值 `OK` / `NEED_CREDENTIALS` / `NEED_CAPTCHA` / `AUTH_FAILED` / `MISSING_DEPENDENCY` / `CONFIG_INVALID` / `NETWORK_ERROR` / `TIMEOUT`。

**jqtools 自定义库**：`jqtool.py`（日志同步/飞书告警）和交易桥 `jqtrade*.py` 里需要
手工填的配置也归 setup 管。流程是先问「是否开启某功能」，开启才追问它对应的项
（如飞书 app id/secret/接收方、QMT 服务端/密钥/账户），写进 `config.ini` 的
`[jqtools]`，登录后把注入好配置的库副本上传到研究环境根目录（本地源文件不动）。

```bash
# 非交互：开启飞书 + QMT 交易桥并一次配齐
jqcli setup --yes -u 13800000000 --password-stdin \
  --jqtools-feishu --jqtools-feishu-app-id cli_xxx --jqtools-feishu-app-secret xxx \
  --jqtools-feishu-receive-id oc_xxx \
  --jqtools-trade-bridge qmt --jqtools-qmt-server http://127.0.0.1:60010 \
  --jqtools-qmt-api-key xxx --jqtools-qmt-account 8800000001

jqcli setup --check         # 体检里会显示各功能开关与配置是否完整
jqcli setup --no-jqtools    # 完全跳过 jqtools
jqcli setup --no-jqtools-upload   # 只存配置，不上传库
```

### 4.0.2 配置管理（config）

`setup` 负责一次性初始化，`config` 负责日常改配置：不发网络请求、不需要登录。

```bash
jqcli config                                   # 列出全部配置项（敏感值明文）
jqcli config list --json --verbose             # 结构化 + 每项用途说明
jqcli config get jqtools.feishu                # 查看单项
jqcli config set jqtools.feishu true           # 布尔项接受 true/false/yes/no/1/0
jqcli config set jqtools.trade_bridge_vendor qmt  # 只能 qmt/mini/ths/zx
jqcli config set paths.hk_img_path img/hk.png
jqcli config set account_0.name 主力           # 账号字段形如 account_N.<field>
jqcli config unset jqtools.feishu_app_secret   # 删除该键，恢复默认值
jqcli config edit                              # 交互逐项编辑，未开启功能自动跳过
jqcli config path                              # 配置文件路径、是否存在、权限
```

键统一写成 `section.option`，覆盖 `[settings]`、`[paths]`、`[transport]`（预留项）、
`[jqtools]`、`[account_N]` 全部配置。敏感项默认**明文显示**（本机命令行，配置本身就是给人看和维护的），需要隐藏时加 `--mask`。
校验失败退出码为 1；账号字段不支持 `unset`（清空账号用 `jqcli auth delete`）。

### 4.0.3 自定义库（tools）

`jqtools/` 下的 `jqtool.py`（基础库）与四个交易桥之一（上传时改名 `jqtrade.py`）需要先把
功能配置注入源码、再上传到聚宽研究环境根目录。`setup` 会顺带做一次，`tools` 让你随时重做：

```bash
jqcli tools check                  # 只读体检（不需登录）：功能开关、缺失配置、库文件、将上传清单
jqcli tools check --json           # 同一份结果的机器可读版本
jqcli tools show                   # 预览注入：目标文件 + 每个常量（默认明文，--mask 打码）
jqcli tools config                 # 交互补充配置：先问是否启用功能，启用的才问配置项
jqcli tools config --set feishu=true --set feishu_app_secret=sk-xxx
jqcli tools upload                 # 注入配置并上传（需登录，同名覆盖）
jqcli tools upload --dry-run       # 只打印计划，不建 client、不联网
```

判据：

- `tools check` 全部就绪 → 退出码 0；有缺口（开启的功能缺配置 / 库文件缺失）→ 退出码 1，
  并打印 `jqcli tools config` 提示。
- `tools upload` 全部成功 → 0；任一文件失败 → 1，错误逐条列出。
- 非交互环境（stdin 不是终端）下 `tools config` 必须带 `--set`，否则退出码 1。
- 库目录默认取仓库内 `jqtools/`，也可用 `JQCLI_JQTOOLS_DIR` 指向别处。

### 4.1 积分任务

```bash
# 执行积分任务（签到 + 阅读）
jqcli score

# 调试模式（保存截图）
jqcli score --debug

# 临时切到 account2（注意：必须在子命令前）
jqcli --account account2 score

# 查询当前积分
jqcli query
```

### 4.2 策略管理

```bash
# 列出所有策略
jqcli strategies list

# 创建策略
jqcli strategies create <名称> [类型]
# 类型: empty(默认) / stock / future / margin / multi_factor / portfolio

# 显示策略代码
jqcli strategies show <名称>

# 保存策略代码到文件
jqcli strategies code <名称> <保存路径>

# 运行策略回测
jqcli strategies run <名称> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--capital N]

# 查看回测历史（history 子命令组，--strategy 必填）
jqcli strategies history ls --strategy <名称> [--status all|done|failed|running] [--limit N] [--all]
jqcli strategies history stats <回测ID>    # 查看统计指标
jqcli strategies history detail <回测ID>   # 查看详情(含源码)
jqcli strategies history log <回测ID>       # 查看日志
jqcli strategies history trades <回测ID>    # 查看交易记录
jqcli strategies history positions <回测ID> # 查看每日持仓
jqcli strategies history delete <回测ID>   # 删除记录

# 查看回测结果
jqcli strategies result <回测ID>

# 查看错误日志
jqcli strategies error <回测ID>

# 替换策略代码
jqcli strategies replace <名称> <本地文件>

# 重命名策略
jqcli strategies rename <名称> <新名称>

# 删除策略
jqcli strategies delete <名称>

# 取消正在运行的回测（HTTP 模式默认，0.9s 完成；--browser 走 BacktestCanceller 三步流程）
jqcli strategies cancel <回测ID>
```

#### 取消回测（strategies cancel）

```bash
# 默认 HTTP 模式
jqcli strategies cancel <回测ID>

# 强制浏览器模式（走 BacktestCanceller）
jqcli --browser strategies cancel <回测ID>
```

| 行为 | HTTP 模式 | 浏览器模式 |
|------|----------|-----------|
| 实现 | `POST /algorithm/index/cancel?ajax=1` + window.tokenData 解析 | 点击 `#cancel-backtest-button` + 弹窗"确认" + 状态轮询 |
| 耗时 | ~0.9s | ~3-5s |
| 依赖 | jqcli cookies + token | jqcli cookies + 浏览器（内置 Chromium） |
| 取消 running 回测 | ✅ | ✅ |
| 取消 done/cancelled 回测 | ❌ 早退报"不在运行中" | ❌ 早退报"不在运行中" |
| 实测验证 | 2026-07-06 0.9s 成功 | 2026-07-06 8min 取消成功 |

注意：
- 仅能取消 `running` 状态的回测；其他状态直接报"不在运行中"
- history API 状态更新有 30+ 秒缓存延迟，但平台页面实时显示"已取消，实际耗时XX"
- 免费时长按"实际耗时"扣，立即取消几乎不消耗

### 4.3 一键回测与回测管理

`backtest` 有 4 个子命令: `run` / `history` / `all` / `parse`。

#### 4.3.1 `backtest run` 一键回测

```bash
# 一键回测（兼容旧用法）：本地策略文件，自动建策略 + 跑 + 下载日志
jqcli backtest /path/to/strategy.py --start 2026-01-01 --end 2026-06-11 --capital 100000

# 跑平台上已有的策略（不上传代码）——用 strategies run，不是 backtest
jqcli strategies run <策略名> --start 2026-01-01 --end 2026-06-11 --capital 100000

# 免费时长不足时消耗积分运行回测
jqcli backtest /path/to/strategy.py --start 2024-01-01 --end 2025-12-31 --use-credit

# 参数说明
--start YYYY-MM-DD     # 开始日期
--end YYYY-MM-DD       # 结束日期
--capital N            # 起始资金（默认 100000）
--frequency daily      # 频率：daily / minute / tick
--use-credit           # 免费时长不足时消耗积分

# 回测本地策略文件
jqcli backtest <策略文件路径> [--start ... --end ... --capital ... --frequency ... --use-credit]

# 回测平台上已有策略
jqcli strategies run <策略名> [--start ... --end ... --capital ... --frequency ...]
```

#### 4.3.2 `backtest history` 本地 SQLite 回测历史

查本地 SQLite 落盘记录（回测跑完后 result_jq/ 目录自动写入）。纯本地操作。

```bash
jqcli backtest history                                # 列最近 50 条
jqcli backtest history --strategy my_strategy --limit 20  # 按策略筛选
jqcli backtest history --status failed                # 只看失败
jqcli backtest history <回测ID>                       # 单条详情
jqcli backtest history --sort created_at --order desc  # 排序
```

参数：`--strategy`/`--status`/`--limit`/`--sort`/`--order`。

#### 4.3.3 `backtest all` 聚宽平台最近 10 条回测

查聚宽平台账号下最近 10 条回测记录（不是本地 SQLite，而是平台完整数据）。

```bash
jqcli backtest all                  # HTTP 模式 (default)
jqcli --http backtest all           # 强制 HTTP
jqcli --browser backtest all        # 浏览器模式 (抓 backtest/all 页面)
```

两种实现:
- **HTTP 模式 (default/--http)**: 调 `/algorithm/backtest/items` + `/statsList` 端点，速度快
- **浏览器模式 (--browser)**: 抓 https://www.joinquant.com/algorithm/backtest/all 页面 HTML 解析

HTTP 失败时不 fallback 浏览器，会显式报错。

字段: 策略名 / 创建时间 / 时间范围 / 资金 / 状态 / 收益 / 回撤 等。

#### 4.3.4 `backtest parse` 解析本地回测日志

从本地 `.log` 文件提取 `[交易]` 和 `[盘后]` 数据。

```bash
jqcli backtest parse <log_file>                    # 解析交易+持仓,写入 .json
jqcli backtest parse trades <log_file>             # 只解析交易
jqcli backtest parse holdings <log_file>           # 只解析持仓
jqcli backtest parse <log_file> --no-output --markdown  # 输出到 stdout (Markdown)
```

### 4.4 研究环境文件

```bash
# 列出文件
jqcli research list [子目录]

# 查看文件内容
jqcli research show <文件名>

# 创建文件
jqcli research create <名称> [类型]
# 类型: notebook / text / folder / terminal（不传则按后缀判断：.ipynb→notebook，其余→text）

# 删除文件
jqcli research delete <名称...>
jqcli research delete file1.ipynb file2.ipynb --permanent  # 永久删除

# 重命名
jqcli research rename <旧名> <新名>

# 下载文件
jqcli research download <名称> [保存目录]

# 上传文件
jqcli research upload <本地文件路径>
```

### 4.4.1 社区浏览与策略克隆

```bash
# 列出最新帖子（默认按发布时间倒序）
jqcli community latest [--page-size N] [--max-pages N] [--until YYYY-MM-DD]
                       [--tags 标签ID,...] [--since-id 帖子ID]

# 看帖子详情（正文 + 讨论区）
jqcli community detail <帖子ID> [--reply-page N] [--reply-pages N] [--all-replies] [--with-backtest-stats]

# 把帖子里的策略（连同回测）克隆到自己的策略库
jqcli community clone-strategy <帖子ID> [--backtest-id ID] [--reply-id ID] --yes
```

`--since-id` 用于增量拉取（遇到该 ID 就停）。`clone-strategy` 会在你的账号下新建策略，
属于有副作用操作，必须显式 `--yes`。

### 4.4.2 账号管理

`auth` 管"这台机器上记着哪些账号、当前默认用哪个"，不改平台侧任何数据。

```bash
jqcli auth status                 # 当前账号与登录态
jqcli auth list                   # 所有已配置账号（带索引）
jqcli auth add -n account1 -u 手机号 -p 密码
jqcli auth switch <索引>           # 改默认账号（写 active_index），索引看 auth list
jqcli auth rename <索引> -n 新名
jqcli auth delete <索引>           # 只删本地记录，不登出当前会话
jqcli auth login                  # 强制重新登录，刷新 cookie
jqcli auth update                 # 检查登录态，失效自动重登
jqcli auth logout                 # 清除本地登录态缓存
```

只想这一次用别的账号，加 `--account`（见 2.3），不要动 `auth switch`——
后者会持久改变默认账号。

### 4.5 传输模式切换

```bash
# 默认 = hybrid：HTTP 优先，仅白名单内的 op 在 HTTP 失败后才降级浏览器
jqcli strategies list
jqcli score                  # 积分任务（纯 HTTP，自动解滑块）

# 强制浏览器（--browser 与 --agent 完全等价）：内置 Chromium、无头、结束关闭
jqcli --browser strategies list
jqcli --agent strategies list
jqcli --browser --cookies-file /path/to/cookies.json score

# 开发模式：可见窗口，可接管本地 9222 上的 Chrome，结束后保留（需系统 Chrome）
jqcli --cdp strategies list

# 强制 HTTP（直接 httpx 调 API，最快最稳，无浏览器，失败不降级）
jqcli --http query
jqcli --http strategies list

```

四种模式：**默认 hybrid** / `--http`（强制 HTTP）/ `--browser`、`--agent`（强制浏览器，两者等价）/ `--cdp`（开发模式，强制浏览器且窗口可见）。
只有 `--cdp` 需要系统 Chrome；`--browser` 与 hybrid 的降级路径都用 Playwright 内置 Chromium。

必须开浏览器的情况只剩两类：显式加 `--browser` 的命令，以及四个会自动降级的
操作（`auth update`、回测交易记录、回测持仓、`score` 在服务端限频时的兜底）——
这些走的是内置 Chromium，不需要系统 Chrome。
`score` 与 `auth login` 的滑块都已 HTTP 化，连浏览器内核都不碰。完整对照表见 README 的「哪些功能必须用浏览器」。

### 4.6 全局参数

| 参数 | 说明 |
|------|------|
| `--debug` | 开启调试模式，截图存到 `~/.jqcli/img/` |
| `--account <账号>` | 临时指定账号（**不改默认账号**）。支持索引/名称/手机号。**必须在子命令前**：`jqcli --account 1 strategies list` |
| `--browser` | 强制浏览器模式：Playwright 内置 Chromium、无头、独立 context，结束后自动关闭 |
| `--agent` | 同 `--browser`（保留兼容，两者完全等价） |
| `--cdp` | 开发模式：可见窗口，可接管本地 9222 上的 Chrome，结束后保留浏览器（需要系统 Chrome，按各平台常见路径查找）。排查页面交互时用 |
| `--http` | 强制 HTTP 模式（纯 httpx,不调浏览器,失败不降级） |
| `--cookies-file <路径>` | 指定 cookies 文件（更底层的兜底，--account 走不通时再用） |
| `--trace-network` | 录制浏览器请求到 `~/.jqcli/traces/*.har`（调试用） |
| `--json` | JSON 格式输出（Agent 推荐）。**写在子命令之后**：`jqcli query --json`。放前面会被子命令的默认值覆盖，静默失效 |

> `--account` 与模式 flag（`--http`/`--browser`/`--cdp`/`--agent`）只能写在子命令之前；
> `--json` / `--debug` 写在子命令之后。写错位置不一定报错，但可能不生效。
>
> 常规功能默认使用 hybrid 模式（HTTP 优先 + 浏览器降级），模式决策集中在 `api/transport/dispatcher.py`。Agent 一般无需关心模式，遇问题时加 `--debug` 看截图排查。

### 4.7 JSON 输出格式

所有 CLI 命令支持 `--json` 参数，输出结构化 JSON 数据：

```bash
# 获取 JSON 输出
jqcli query --json
jqcli score --json
jqcli strategies list --json
jqcli backtest /path/to/strategy.py --start 2026-01-01 --end 2026-06-11 --json

# 输出结构
{
  "success": true,            # 是否成功
  "data": 253,                # 成功时的业务数据（各命令不同）
  "error": null,              # 失败时的错误信息
  "metadata": {               # 附加信息，如积分总额
    "score": 253,
    "total": 415
  }
}
```

**AI Agent 建议**：使用 `--json` 参数获取结构化输出，便于解析和自动化处理。

---

## 5. 回测完整流程

### 5.1 策略文件要求

策略文件必须包含以下内容才能被正确执行和日志收集：

```python
from jqtool import *
# import 阶段自动 setup，策略结束时自动 flush，无需手动调用

# 策略主逻辑...
```

### 5.2 一键回测流程

```bash
# 1. 执行一键回测
jqcli backtest /path/to/my_strategy.py --start 2026-01-01 --end 2026-06-11 --capital 100000

# 2. 查看回测结果
# 回测会自动完成以下步骤：
#   - 自动创建策略（如果不存在）
#   - 替换策略代码
#   - 设置回测参数（日期、资金）
#   - 启动回测并监控状态
#   - 回测完成后下载日志到 result_jq/ 目录
#   - 生成 HTML 可视化报告

# 3. 查看日志
ls result_jq/my_strategy_*/

# 4. 查看回测结果
jqcli strategies result <backtest_id>
```

### 5.3 回测结果目录结构

```
strategy_directory/
├── my_strategy.py              # 策略文件
└── result_jq/
    └── backtest_my_strategy_YYYYMMDD_HHMMSS_YYYYMMDD_YYYYMMDD_100000/
        ├── my_strategy.py            # 策略代码快照
        ├── summary.json              # 回测指标摘要（日志派生）
        ├── <目录名>.trades.json       # 交易明细（日志派生）
        ├── <目录名>.holdings.json     # 每日持仓（日志派生）
        └── <目录名>.log               # 回测日志
```

> 不再生成 `report.html`；结果目录的合格凭据是「日志 + 策略代码快照」，其余 JSON 都是日志派生物。

### 5.4 注意事项

- **日志配置**：策略必须导入 `jqtool`（`from jqtool import *`），import 阶段自动完成 setup 和 flush
- **日期校验**：开始时间和结束时间必须在今天之前

---

## 6. 浏览器与传输模式（开发者参考）

> **Agent 不需要读这一节**——`jqcli` 默认参数即可使用，无需指定模式。Agent 跑命令遇问题时，加 `--debug` 看截图排查。

模式选择实现细节（`BROWSER_ONLY_OPERATIONS` / `FALLBACK_WHITELIST`）见 [designs/05-dispatch.md](../designs/05-dispatch.md)。

`JQClient` 默认使用 **hybrid**：HTTP 优先；仅名单内 op 在 HTTP 失败后降级浏览器。`BROWSER_ONLY_OPERATIONS` 当前为空——积分任务与滑块登录都已有纯 HTTP 实现。不要假设「写操作必须浏览器」——以调度名单为准。

---

## 7. jqtools 上传工具

> **代码位置**：`jqtools/` 就在本仓库根目录，随包一起分发（editable 与 wheel 安装都包含）。
> 需要改配置或重新上传时用 `jqcli tools`（见 4.0.3），不必手工改源码。

上传时放两个文件：基础库 `jqtool.py`（不用改名）+ 四套交易桥之一改名 `jqtrade.py`。

| 仓库内文件 | 上传后 | 交易通道 |
|------|------|------|
| `jqtool.py` | `jqtool.py` | 基础库：日志同步 + 飞书 + 模式开关 |
| `jqtrade_qmt.py` / `jqtrade_mini.py` / `jqtrade_ths.py` / `jqtrade_zx.py` | `jqtrade.py` | 大 QMT / miniQMT / 同花顺 / 中信，四选一 |

策略侧只需一行导入：

```python
from jqtool import *
# import 阶段自动 setup，策略结束时自动 flush，无需手动调用
```

`jqcli backtest` 会校验这行导入，缺失时直接报「策略文件校验失败」。
没上传交易桥也能跑（只有日志同步与飞书）；此时 `get_asset` / `get_positions` /
`get_orders` / `get_trades` / `check_*_jq_sync` 这些名字**不存在**，调会 NameError。

### 7.1 日志格式（决定 `backtest parse` 能否解析）

`jqcli backtest parse` 靠两条固定格式的行抽数据，字段标签必须字面匹配：

```
[交易] 日期=2026-01-05 时间=09:35 方向=买入 代码=000001.XSHE 价格=10.20 数量=1000 收益率=0.0 持仓天数=0 原因=突破
[盘后] 日期=2026-01-05 持仓数=3 总资产=1000000 现金=250000 当日收益=0.012
  000001.XSHE: 成本=10.00 现价=10.20 浮盈=200 持仓=1天
```

- `[交易]` 每个交易日的每笔交易一行，`[盘后]` 每个交易日一段，段头后紧跟 N 行持仓缩进行。
- 大小写与全半角都要一致；`日期` 用 `YYYY-MM-DD`、`时间` 用 24 小时制。
- 正则定义见 `modules/parse/log_parser.py`，完整字段说明见 [SKILL.md](../SKILL.md)。

### 7.2 告警标签

交易桥内置一批告警标签（同花顺桥如 `[THS委托成功]`、`[THS派发异常]`），随 `from jqtool import *` 一起启用，用于把跟单信号与异常写进回测日志、必要时推送飞书。标签全集与配置见 [designs/07-jqtools.md](../designs/07-jqtools.md)。

---

## 8. 常见问题

### Q1: 提示 "浏览器初始化失败"

**原因**：默认浏览器模式用 Playwright 内置 Chromium，多半是没执行过 `playwright install chromium`。
如果用的是 `--cdp` 开发模式，则是本地 9222 上没有可接管的 Chrome。

**解决**：
1. 装内置浏览器内核：`playwright install chromium`
2. `--cdp` 模式想接管已有 Chrome 的话，用它启动并开调试端口：`chrome --remote-debugging-port=9222`
3. 加 `--debug` 跑一次，看 `~/.jqcli/img/` 下的截图定位卡在哪一步

### Q2: 提示 "策略名称与文件名不匹配"

**原因**：历史版本的 `setup_log_sync("策略名称")` 参数与文件名不一致。

**解决**：该错误已废弃（`log_to_research` 模块已移除），当前 `from jqtool import *` 不再产生此错误。

### Q3: 回测失败，提示 "未导入 jqtool"

**原因**：策略文件缺少必要的导入语句。

**解决**：在策略文件开头添加：
```python
from jqtool import *
```

### Q4: cookies 模式提示 "cookies 已过期"

**解决**：程序会自动尝试重新登录。如果失败，用 `jqcli auth update` 刷新；滑块连续解不开时用 `jqcli --cdp auth login` 在可见窗口里手动过一次。

### Q5: 调试模式在哪看截图

**解决**：截图保存在 `~/.jqcli/img/`（改 `JQCLI_HOME` 可整体换位置），文件名如 `captcha_page.png`、`login_failed.png`。日志在同目录的 `log/` 下。

---

## 9. AI Agent 集成（Skill 安装）

本仓库自带一套 Agent Skill，作用是让 AI 直接按正确姿势驱动 `jqcli`，
不必每次现读帮助、试错参数。

| 文件 | 覆盖能力 |
|------|----------|
| `SKILL.md` | 主 skill：命令表、全局参数、策略文件要求、Agent 行为约定 |
| `skills/jqcli-auth-workflow.md` | 登录、登录态、多账号 |
| `skills/jqcli-score-workflow.md` | 每日积分任务（签到 + 阅读） |
| `skills/jqcli-strategy-workflow.md` | 策略管理与回测记录 |
| `skills/jqcli-backtest-workflow.md` | 一键回测与日志解析 |
| `skills/jqcli-research-workflow.md` | 研究环境文件 |
| `skills/jqcli-community-workflow.md` | 社区浏览与策略克隆 |

这些文件都带 YAML frontmatter（`name` / `description` / `keywords`），是标准 skill 格式，
主流 Agent 框架（Claude Code、DSH 等）可直接识别，无需转换。

### 9.1 安装到 Agent 的 skills 目录

以 Claude Code / DSH 的 `~/.claude/skills/` 为例，在仓库根执行：

```bash
mkdir -p ~/.claude/skills/jqcli
cp SKILL.md      ~/.claude/skills/jqcli/
cp skills/*.md   ~/.claude/skills/jqcli/
```

装好后，Agent 遇到「跑个回测」「领今天积分」「看下策略列表」这类请求会自动加载这个 skill。
其他框架（Cursor、Cline、自建 Agent）换成各自的 skills 目录，目录名建议 `jqcli`。

### 9.2 不安装也能用

把仓库路径告诉 Agent，让它先读 `SKILL.md`，效果与安装一致。
只想要单一能力时，把对应的 `skills/jqcli-<模块>-workflow.md` 单独交给它即可。

### 9.3 给 Agent 的三条硬约定

`SKILL.md` 里已写死，这里重复一遍，因为它们直接决定成败：

1. **参数位置**：`--account` 必须写在命令之前（`jqcli --account 1 sf`），`--json` 必须写在命令之后；写错位置不报错，但静默不生效。
2. **回测日志格式**：策略里必须 `from jqtool import *`，并用 `log.info("[交易] ...")` / `log.info("[盘后] ...")` 打印，否则日志无法解析成交易与持仓。
3. **危险 flag**：`--use-credit`（扣积分）、`--cdp`（会开可见窗口并接管本地 Chrome）必须由人确认后再用。
