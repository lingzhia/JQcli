# Repository Guidelines

聚宽（JoinQuant）平台 CLI 工具（Python）。自动化积分任务、策略 CRUD、一键回测、研究环境文件操作、社区浏览。入口：`jqcli <cmd>` 或 `from jqcli import JQClient`。命令用法以 `SKILL.md` + `<cmd> --help` 为准（`tests/test_help_consistency.py` 强制 --help 与代码一致，文档里的命令表会过期）。

## Architecture & Data Flow

4 层架构，模式选择细节的**唯一权威来源是 `designs/05-dispatch.md`**（方案全在 `designs/`）：

```
CLI 层      cli/__main__.py + cli/commands/*（@output_handler）
  → 编排层  api/client.py 的 JQClient 门面（~31 个 @dispatch_op 方法，全返回 ApiResult）
  → 调度层  api/transport/dispatcher.py（TransportDispatcher，mode 决策集中化）
  → 实现层  api/transport/http_transport.py（httpx 直连 joinquant.com）
            或 api/transport/browser_transport.py（Playwright DOM）
```

- **传输模式**：默认 hybrid = HTTP 优先；`BROWSER_ONLY_OPERATIONS`（如 `run_score_task`）强制浏览器；`FALLBACK_WHITELIST`（`update_auth`/`get_backtest_trades`/`get_backtest_positions`）HTTP 失败才降级浏览器；`--http/--browser/--cdp/--agent` 强制指定。
- **HTTP 端点层**：`transport/*.py`（`backtest.py`/`strategy.py`/`research.py`/`community.py`）；`transport/client.py` 是 httpx 会话引擎（UA 反检测、cookie jar、OAuth 链、cookie 自动刷新、冷启动重试）。
- **浏览器实现层**：`modules/algorithm/*`（策略生命周期/代码管理/回测运行/取消）、`modules/score/*`、`modules/research/*`。
- **旁路**：`modules/history/`（回测历史 SQLite 落盘 `~/.jqcli/backtest_history.db`）、`modules/parse/log_parser.py`（日志解析）、`jqtools/`（**已迁到 LingStrategies 仓库**，策略侧 `from jqtool import *`：日志同步 + 信号转发 + 飞书告警）。

**一键回测数据流**：`jqcli backtest <file>` → 建策略 → 上传代码 → 运行 → 轮询 → 下载日志 → log_parser 解析 → `result_jq/backtest_<策略名>_<运行时间>_<起>_<止>_<资金>/` 下 `.log` / 策略代码快照（合格凭据）+ `summary.json` / `.trades.json` / `.holdings.json`（日志派生物）。**不生成 HTML 报告**。

## Key Directories

| 目录 | 职责 |
|------|------|
| `api/` | JQClient 门面 + ApiResult + `@dispatch_op` + `api/transport/`（dispatcher + 双运输层） |
| `cli/` | argparse 入口 + 7 组子命令（`cli/commands/`）+ `@output_handler` |
| `transport/` | HTTP 端点函数层 + ApiClient（httpx 会话引擎） |
| `modules/` | 浏览器操作（`algorithm/`/`score/`/`research/`）+ 历史落盘（`history/`）+ 日志解析（`parse/`） |
| `core/` | logger / state / login / playwright_manager / captcha / paths / config / doctor / setup_flow |
| `jqtools/` | 策略侧自定义库（`jqtool.py` + 4 个 `jqtrade_*.py`）；配置由 `jqcli tools` 管理并注入上传 |
| `tests/` | 49 个 `test_*.py`（含 1 个集成 `test_http_regression.py`） |
| `designs/` | 设计方案（概述/原则/结构/架构/调度权威/传输/jqtools） |
| `docs/` | CLI-REFERENCE（全量命令参数）/ USAGE（用法）/ test-guide（验收判据） |
| `skills/` | 各模块 Agent 工作流（`jqcli-*.md`，含 auth/backtest/strategy/research/score/community）；与 `SKILL.md` 一起构成可安装的 Agent Skill |


## Development Commands

```bash
# 安装
pip install -e .            # dev 推荐（editable）
playwright install chromium # 浏览器模式才需要（积分/登录已纯 HTTP）

# 运行
jqcli --help
jqcli setup                 # 初始化引导：配齐配置与账号 + 自检（幂等）
jqcli setup --check         # 只读体检：环境/配置/登录/接口
jqcli query                 # 冒烟：验证登录态
jqcli score                 # 积分任务（签到+阅读）
jqcli backtest <策略文件> --start 2026-01-01 --end 2026-06-11 --capital 100000
python3 -m cli <args>             # 免安装：在项目根直接用模块方式跑

# 测试
pytest tests/test_*.py --ignore=tests/test_http_regression.py   # 单元测试全量
python3 tests/test_http_regression.py   # 集成：真实账号 + _reg_ 前缀 + 结束清理
python3 tests/test_qmt_jq_sync.py       # 单文件（多数文件自带 __main__，无需 pytest）

# lint：无配置——仓库无 ruff/black/mypy/flake8 等任何 lint/format 工具
```

## Code Conventions & Common Patterns

- **错误处理（强制约定）**：所有方法返回 `ApiResult`（`api/result.py`），先查 `result.success` 再访问 `result.data`/`result.metadata`。**不抛异常、不 try/except、不新建异常类**；错误统一 `ApiResult.err(...)`。
- **facade + 纯 HTTP 默认**：`api/client.py` 是唯一门面；新方法默认 `_ensure_http_client()` + 直调 `_http_transport.<method>()`，HTTP 失败直接报错，**不接 dispatcher fallback**（用户明确指示才注册）。
- **装饰器**：`@dispatch_op`（`api/decorators.py`）抽 http_func/browser_func + ensure + dispatch 样板；`@output_handler`（`cli/_output.py`）包 client 创建 + `--json` 打印 + 退出码。装饰器包装层统一「先调原版（mandatory）+ 可选扩展」。
- **日志**：用 `self._log.info(...)`，**不用 print**；`log/jqbot_*.log`（JQLogger 单例，`core/logger.py`）；请求入口 INFO 记 args/kwargs。
- **状态管理**：不跨会话缓存 —— 每次重读 `~/.jqcli/` 下 `.jqcli_state.json`（current_state）与 `joinquant_cookies_<账号>.json`；`config.ini` 首次运行自动从 `core/config.ini.example` 复制生成空骨架（不含账号），账号走 `jqcli setup` 或 `jqcli auth add` 写入（`core/config.py`，写后 chmod 600）。
- **账号切换**：临时用 `--account N`（必须放子命令前，支持索引/名称/手机号）；`auth switch` 持久改默认账号会污染后续操作，慎用；`--cookies-file` 是底层兜底。
- **改代码前查调用链**：facade 逻辑分散在 http_transport / browser_transport / transport/* / modules/algorithm/*，用 `lsp` references / `grep` / `.codegraph` 索引查清再改。
- **危险 flag**：`--use-credit`（扣积分）/ `--browser`/`--cdp`/`--agent`（改 cookie 文件、影响 token 生命周期）必须用户明确指示才用。
- **命名与 commit**：测试 `test_<feature>.py`、函数 `test_<行为>_<条件>`；commit message `type: 简短描述`（`fix:`/`feat:`/`refactor:`/`docs:`/`chore:`）；Bug 修复/功能/重构/文档 → 自动 commit **并 push 到当前分支**（不 tag，无需询问；push 失败照实报告，不用强制手段）；临时脚本与 `config.ini`/cookies 不 commit。

## Important Files

| 文件 | 说明 |
|------|------|
| `cli/__main__.py` | CLI 入口（`jqcli` console script = `cli.__main__:main`）；启动时 `sys.path.insert(0, repo_root)` |
| `api/client.py` | JQClient 门面（~2247 行）：登录/账号解析/cookies/全部业务方法 |
| `api/transport/dispatcher.py` | 传输模式决策（hybrid/http/browser + 白名单） |
| `transport/client.py` | httpx 会话引擎（反检测/OAuth/cookie 刷新/冷启动重试） |
| `core/config.ini.example` | 配置模板（随包分发）→ 首次运行生成 `~/.jqcli/config.ini`（`[settings]`/`[account_N]`/`[paths]`/`[transport]`） |
| `pyproject.toml` | setuptools 打包；`jqcli = cli.__main__:main`；Python >= 3.10 |
| `designs/05-dispatch.md` | 模式选择/调度白名单的唯一权威来源 |
| `docs/CLI-REFERENCE.md` | 全部 11 个命令、52 个子命令的逐条参数（改 CLI 参数必须同步，`tests/test_docs_reference.py` 守着） |
| `docs/test-guide.md` | 逐命令验收判据（输出文案 + 退出码） |
| `SKILL.md` | Agent 用法主文档（自适应安装/命令表/全局参数/策略文件要求） |

## Runtime/Tooling Preferences

- **Python >= 3.10**（仅 pyproject 声明；无 venv 提交、无 `.python-version`），开发机 macOS。
- **依赖**（pyproject 与 requirements.txt 一致）：`httpx[http2]>=0.24`、`h2>=4.0`、`playwright`（chromium 需手动 `playwright install chromium`）、`opencv-python`、`Pillow`、`ddddocr`（验证码）。
- **包管理**：setuptools；editable 安装为主；`pytest` 未声明在依赖中（依赖环境预装）。
- **打包**：`[tool.setuptools.packages.find]` 自动发现（`api*/cli*/core*/modules*/transport*/jqtools*`），新增子包无需改 pyproject；`jqtools/tests`、`jqtools/examples` 用 `packages.find.exclude` + `exclude-package-data` 排除，不随 wheel 分发；`core/config.ini.example` 作为 package-data 随包分发，非 editable 安装首次运行也能生成 `~/.jqcli/config.ini`。`jqcli.egg-info/` 与源码漂移（gitignored，下次构建自动重生成）。
- **外部约束**：配置/状态/cookies 统一落 `~/.jqcli/`；浏览器模式依赖 Playwright（CDP 连已有 Chrome 优先，失败则无头启动）。

## Testing & QA

- **双轨制，无统一 runner**：约半数 `unittest.TestCase`，约半数 pytest 风格裸函数；多数文件自带 `if __name__ == "__main__"` 顺序调用；无 conftest.py，靠文件头 `sys.path.insert(0, repo_root)` 使包未安装也可 import。
- **质量门**：改代码前先写测试看红（TDD red-first）；改后跑全部 48 个测试文件。回归测试在文件内注明 bug 背景/复现 commit。
- **集成测试**：`test_http_regression.py` 走真实账号（HTTP 全量回归：research/strategies CRUD/回测/history/community/auth+score），数据用 `_reg_` 前缀、结束 `cleanup()`；需 `~/.jqcli` 已配置登录 + 本机样本文件；必须 `python3` 单独跑（pytest 收集会因函数签名带必填参数而失败）。无真实账号时跳过。
- **测试分组**（主要家族）：dispatcher fallback 决策、回测日志名生成/查找/解析、push_order 合并下单链路、跟单桥信号投递（状态语义/告警/对账）、research 端点重试、HTTP 传输层（OAuth 链/冷启动/xsrf/状态隔离）、CLI help 一致性（subprocess）、jqtool 运行时上下文（初始化/缓存路由/buffer）。
- **无覆盖率门槛**：仓库无 coverage 配置；项目跟踪的是「测试用例全绿」而非覆盖率百分比。
- **验收判据**：`docs/test-guide.md`（871 行）逐命令「功能/测试命令/成功标准」，判据为「输出特定文案 + 返回 0」；异常场景要求「非 0 + 特定错误文案」。
