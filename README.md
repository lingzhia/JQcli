# JQCLI — 聚宽平台命令行工具

**jqcli** 是一个命令行程序：用一条命令替代在聚宽（JoinQuant）网站上反复点鼠标 —— 查积分、跑签到与阅读任务、管理策略、一键回测、浏览研究环境文件、看社区帖子。面向人和 AI Agent 两种使用者，所有命令都有稳定的输出格式与退出码。

安装后你就有了 `jqcli` 这个命令，不需要写 Python 代码。

**先看哪份文档**：第一次用、想跑通完整流程 → [docs/USAGE.md](docs/USAGE.md)；
查某个命令的完整参数 → [docs/CLI-REFERENCE.md](docs/CLI-REFERENCE.md)；
让 AI Agent 来操作 → [SKILL.md](SKILL.md)（安装方式见[给 AI Agent 使用](#给-ai-agent-使用)）。

## 安装

### 环境要求

| 项 | 要求 |
|---|---|
| Python | 3.10 及以上（`python3 --version` 查看） |
| pip | 随 Python 自带 |
| 磁盘 | 依赖约 200MB（含 opencv、验证码识别） |
| Chromium | **可选**，只有浏览器模式（`--browser` / `--agent`）与 HTTP 失败降级时才需要；`--cdp` 另需系统 Chrome，不用 Chromium |

### 方式一：源码安装（推荐）

macOS / Linux：

```bash
cd /path/to/JQcli          # 项目根目录
python3 -m pip install -e .
jqcli --help
```

Windows（CMD 或 PowerShell）：

```bat
cd C:\path\to\JQcli
python -m pip install -e .
jqcli --help
```

`-e` 是 editable 安装：改动源码立即生效，适合自己用和二次开发。装完 `jqcli` 就在 PATH 里，任何目录都能调用。

### 浏览器模式准备（可选）

需要浏览器能力的路径统一用 Playwright 内置 Chromium（**不依赖系统 Google Chrome**）。
只有显式 `--browser` 或 HTTP 自动降级时才用到（具体判断见 [哪些功能必须用浏览器](#哪些功能必须用浏览器)）：

```bash
playwright install chromium              # macOS / Linux
python -m playwright install chromium    # Windows（playwright 可能不在 PATH）
```

`--cdp` 是开发模式，走的是系统 Chrome（可接管、可见），只给排查页面交互时用。
Windows 与 Linux 上按各平台常见安装路径、再退回 PATH 自动查找 Chrome/Chromium。

### 验证安装

```bash
jqcli --help          # 应打印子命令列表
jqcli setup --check   # 只读体检：环境、配置、账号、登录态、接口连通性
```

### 不安装也能跑

临时试用、或环境里不方便装包时，在项目根目录直接用模块方式运行，功能和 `jqcli` 完全一致：

```bash
cd /path/to/JQcli
python3 -m cli query
python3 -m cli backtest my_strategy.py --start 2026-01-01 --end 2026-06-11
```

Windows 把 `python3` 换成 `python`：

```bat
cd C:\path\to\JQcli
python -m cli query
```

### 卸载

```bash
python3 -m pip uninstall jqcli
rm -rf ~/.jqcli       # 连同配置、登录态、日志一起清掉
```

## 快速开始

```bash
jqcli setup                   # 首次使用：引导式配置，一条命令配齐并自检
jqcli query                   # 确认登录态，顺带查积分
jqcli score                   # 跑每日签到与阅读任务
```

`jqcli setup` 会依次检查依赖与 Chromium、生成 `~/.jqcli/config.ini`、写入账号、
登录，然后跑一遍功能自检（积分查询、策略列表、研究环境文件列表）。重复执行是
安全的：已经就绪的步骤会跳过。

Agent 或 CI 里没有交互终端时，用参数一次配齐，不会卡在任何提问上：

```bash
printf '%s\n' "$JQCLI_PASSWORD" | jqcli setup --yes --json \
  -u 13800000000 --account-name 主力 --password-stdin

jqcli setup --check --json      # 只读体检，返回 ready/code 供程序判断
```

- `--yes` 关闭提问；stdin 不是终端时也会自动关闭。
- 密码优先从 `--password-stdin` 读，其次环境变量 `JQCLI_PASSWORD`，最后 `--password`（会出现在进程列表，不推荐）。
- `--accounts-file` 可一次导入多个账号（JSON 或 INI，`-` 表示从 stdin 读）。
- 退出码：`0` 已就绪、`1` 未就绪（看 `--json` 里的 `code`）、`2` 参数错误。

回测一个本地策略文件：

```bash
jqcli backtest my_strategy.py --start 2026-01-01 --end 2026-06-11 --capital 100000
```

策略文件需要 `from jqtool import *`（库源码在本仓库 `jqtools/`，由 `jqcli tools upload` 注入配置后上传到研究环境），这样回测日志才能被解析成交易与持仓。

## 命令总览

```text
jqcli
├── setup          初始化引导：配置、账号、自定义库，并登录自检
├── config         查看 / 修改本地配置项（不需要登录）
├── tools          自定义库（jqtools）检查、配置与上传
├── score          执行每日积分任务（签到 + 阅读）
├── query          查询积分
├── auth           账号登录、状态、多账号增删改查
├── strategies     平台策略与回测记录
├── backtest       本地策略一键回测、日志解析
├── research       研究环境（Jupyter）文件
├── community      社区帖子与策略克隆
└── probe          浏览器规格录制与 HTTP 对照（开发用）
```

共 11 个顶层命令、52 个子命令。二级动作用 `jqcli <命令> --help` 查看，
完整参数见 [docs/CLI-REFERENCE.md](docs/CLI-REFERENCE.md)。

### 全局参数

参数位置有讲究，写错位置不会报错、但可能不生效：

```bash
jqcli --account 1 strategies list     # 账号与模式类参数：写在子命令之前
jqcli strategies list --json          # --json / --debug：写在子命令之后
```

`--json` 放在子命令之前会被子命令的默认值覆盖，静默失效——务必写在后面。

| 参数 | 作用 |
|---|---|
| `--account` | 临时指定账号，支持索引 / 名称 / 手机号，不改默认配置 |
| `--json` | 输出机器可读的 JSON |
| `--http` / `--browser` / `--cdp` / `--agent` | 强制指定访问方式，默认是 HTTP 优先、按需降级浏览器 |
| `--trace-network` | 把浏览器网络请求录成 HAR，排查问题时用 |
| `--cookies-file` | 指定 cookie 文件，绕过默认账号体系 |
| `--debug` | 打印调试日志 |

### 输出与退出码

- 成功返回 `0`，失败返回非 `0`，脚本里可以直接判断。
- 默认输出是给人看的中文文本，加 `--json` 变成结构化数据。
- 失败时标准错误会给出具体原因（未登录、文件不存在、平台接口报错等）。

## 哪些功能必须用浏览器

默认模式（HTTP 优先）下，**没有任何命令必须开浏览器**。会用到浏览器的只有两类，
都走 Playwright 内置 Chromium，不需要系统 Chrome：

| 触发方式 | 涉及功能 | 说明 |
|---|---|---|
| **HTTP 失败才自动降级** | `jqcli auth update`、`jqcli strategies history trades`、`jqcli strategies history positions`、`jqcli score` | 默认全走 HTTP；接口被风控/限频时才自动改用浏览器重试，不需要手动干预 |
| **显式加 flag 才用** | 其余全部命令（积分、策略增删改、一键回测、研究环境、社区） | 加 `--browser` 才会启浏览器；不加就走 HTTP。`--cdp` 是开发模式，走系统 Chrome，可见窗口 + 可接管 |

登录与积分的滑块验证码已在 HTTP 路径内自动求解（`core/slider.py`），无需浏览器。

浏览器路径需要 Chromium，装一次即可：

```bash
playwright install chromium          # macOS / Linux
python -m playwright install chromium  # Windows（playwright 可能不在 PATH）

只要不加 `--browser`、也不依赖上表的降级兜底，就始终不碰浏览器——不装也能跑全部 HTTP 路径。内置 Chromium 缺失时程序会直接报错并提示安装，不会偷偷改用系统 Chrome（唯一的系统 Chrome 入口是显式的 `--cdp`）。

**登录**：`auth login` 与 `auth update` 都走 HTTP，遇到滑块验证码（code 105）会自动取图、模板匹配、带 `valideCode` 重放，全程不开浏览器。只有连续失败（服务端限频）时才需要手动兜底：

```bash
jqcli --cdp auth login         # 开发模式：可见窗口里手动完成一次滑块登录
```

登录成功后 cookie 落盘到 `~/.jqcli/`，后续 HTTP 命令直接复用，不需要每次开浏览器。

## 技术架构

分四层，上层不关心下层用什么方式访问聚宽：

```
CLI 层        cli/            命令行解析、输出格式化、退出码
编排层        api/            JQClient 门面，所有方法统一返回 ApiResult
调度层        api/transport/  决定这次操作走 HTTP 还是浏览器
实现层        transport/      纯 HTTP 端点（httpx 直连，带 cookie 与重试）
             modules/        浏览器自动化（Playwright）
```

默认策略是 **HTTP 优先**：能直连接口就不开浏览器，省时间也省资源。签到与滑块登录都已 HTTP 化；少数接口在 HTTP 失败时自动降级到浏览器（走内置 Chromium，不依赖系统 Chrome）。可以用 `--http` / `--browser` / `--cdp` 手动指定，决策细节见 `designs/05-dispatch.md`。

其余支撑模块：日志解析（把回测日志变成结构化交易/持仓）、本地历史库（SQLite，记录每次回测的指标）、策略侧工具（`jqtools/`，运行在聚宽策略里，配置由 `jqcli tools` 管理）。

## 数据落盘

含账号信息、一定不能进 Git 的那部分运行期内容，都在 `~/.jqcli/` 下：

| 内容 | 位置 | 为什么单独放 |
|------|------|--------------|
| 配置与登录态 | `config.ini`、`.jqcli_state.json`、`joinquant_cookies_*.json` | 含账号密码与 cookie |
| 日志 | `log/` | 含手机号与接口参数 |
| 截图 | `img/` | 登录页、验证码、报错截图 |
| 浏览器 profile | `browser_data/` | 含登录 cookie |
| 抓包 | `traces/` | HAR 含完整请求头 |

首次运行会自动生成 `~/.jqcli/config.ini` 模板，填好账号密码再用 `jqcli auth login` 登录。想换位置可以设置环境变量 `JQCLI_HOME`。

回测产物是例外：`result_jq/` 落在策略文件所在目录，跟策略放一起便于归档。从研究环境下文件默认下载到当前目录，也可以用 `--save-dir` 指定。

仓库的 `.gitignore` 仍然保留这些目录名，作为误操作兜底。

## 给 AI Agent 使用

仓库自带一套 Agent Skill，让 AI 直接驱动 jqcli，而不是现学命令：

| 文件 | 覆盖能力 |
|------|----------|
| `SKILL.md` | 主 skill：命令表、参数、策略文件要求、Agent 行为约定 |
| `skills/jqcli-auth-workflow.md` | 登录、登录态、多账号 |
| `skills/jqcli-score-workflow.md` | 每日积分任务 |
| `skills/jqcli-strategy-workflow.md` | 策略管理与回测记录 |
| `skills/jqcli-backtest-workflow.md` | 一键回测与日志解析 |
| `skills/jqcli-research-workflow.md` | 研究环境文件 |
| `skills/jqcli-community-workflow.md` | 社区浏览与策略克隆 |

它们都是带 YAML frontmatter（`name` / `description` / `keywords`）的标准 skill 文件，
主流 Agent 框架可直接识别，不需要额外转换。

### 安装到 Agent

按所用 Agent 的 skill 目录放置即可。以 Claude Code / DSH 的 `~/.claude/skills/` 为例：

```bash
mkdir -p ~/.claude/skills/jqcli
cp SKILL.md          ~/.claude/skills/jqcli/
cp skills/*.md       ~/.claude/skills/jqcli/
```

其他框架（Cursor、Cline、自建 Agent 等）换成各自的 skills 目录，目录名用 `jqcli`。
装好后 Agent 在处理「跑回测」「领积分」「看策略」这类请求时会自动加载。

不安装也能用：把仓库路径告诉 Agent，让它先读 `SKILL.md`，效果一样。
只想给单一能力时，把对应的 `skills/jqcli-<模块>-workflow.md` 单独交给它即可。

### Agent 拿到后能做什么

- 零浏览器完成每日签到与阅读积分（HTTP 直连，滑块自动求解）
- 一键回测：上传策略 → 运行 → 轮询 → 下载日志 → 解析成 `trades.json` / `holdings.json` / `summary.json`
- 策略与研究环境文件的批量操作、社区策略克隆
- 所有命令支持 `--json`，便于程序化判断成功与否

## 文档

| 文档 | 给谁看 | 什么时候看 |
|------|--------|-----------|
| [docs/USAGE.md](docs/USAGE.md) | 使用者 | 第一次上手：安装、配置、多账号、回测完整流程、常见问题 |
| [docs/CLI-REFERENCE.md](docs/CLI-REFERENCE.md) | 使用者 / Agent | 要查某个命令有哪些参数、取值是什么 |
| [SKILL.md](SKILL.md) | AI Agent | 把 skill 装进 Agent，或让 Agent 读它来驱动 jqcli |
| `skills/jqcli-*.md` | AI Agent | 只关心单个模块（积分、回测、策略、研究环境、社区、登录） |
| [docs/test-guide.md](docs/test-guide.md) | 开发者 | 验证某条命令是否正常（期望输出 + 退出码） |
| [designs/](designs/) | 开发者 | 改架构前看设计取舍，`05-dispatch.md` 是传输模式唯一权威 |
| [AGENTS.md](AGENTS.md) | 贡献者 | 提交规范、测试要求、代码风格 |

命令行里随手查：`jqcli --help` 看全部命令，`jqcli <命令> --help` 看该命令的参数。

## 许可

[MIT License](LICENSE)。

本项目与聚宽（JoinQuant）官方无关，是第三方命令行工具。使用它产生的任何操作
结果由使用者自行承担；聚宽平台的服务条款、积分规则与接口行为可能随时变化，
工具不保证长期可用。请自行遵守平台的使用协议，不要用它做违反协议的事。
