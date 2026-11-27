# 03 目录结构与模块职责

## 顶层目录树

```
JQCLI/
├── designs/                       # 设计方案（本系列文档）
├── docs/                          # 使用手册 / 测试验收 / 运维速查
├── SKILL.md                       # AI Agent 用法主文档
├── skills/                        # 各模块 Agent 工作流
├── AGENTS.md                      # 仓库协作约定
├── README.md                      # 人类快速入口
├── TODO.md                        # 待办与已知问题
│
├── scripts/                       # Shell 薄包装（免安装可跑）
│   ├── jq_install / jq_score / jq_query / jq_login
│   ├── jq_backtest / jq_strategies / jq_research
│
├── cli/                           # ① CLI 层
│   ├── __main__.py                # argparse 注册 + main()
│   ├── _output.py                 # @output_handler
│   ├── _formatters.py             # 跨命令打印函数
│   └── commands/                  # auth / backtest / community / research / score / strategies
│
├── api/                           # ② 编排层 + ③ 调度 + ④ Transport 门面
│   ├── client.py                  # JQClient（唯一 Python API 入口）
│   ├── decorators.py              # @dispatch_op
│   ├── models.py                  # StrategyInfo / BacktestResult / …
│   ├── result.py                  # ApiResult
│   └── transport/
│       ├── base.py                # Transport 抽象基类（接口约束）
│       ├── dispatcher.py          # TransportDispatcher（mode 决策）
│       ├── http_transport.py      # HttpTransport
│       └── browser_transport.py   # BrowserTransport
│
├── transport/                     # HTTP 驱动层（被 HttpTransport 调用）
│   ├── client.py                  # ApiClient（httpx 会话 / 反检测 / cookie 刷新）
│   ├── auth.py / strategy.py / backtest.py
│   ├── community.py / research.py / errors.py
│
├── core/                          # 基础设施（最底层）
│   ├── playwright_manager.py      # CDP / Cookies 双模式
│   ├── login.py / captcha.py / logger.py / state.py
│   ├── paths.py                   # 运行期目录解析（~/.jqcli）
│   ├── config.py                  # config.ini 读写、账号增改、手机号脱敏
│   ├── doctor.py                  # 自检项执行体（环境/依赖/登录/接口）
│   ├── setup_flow.py              # setup 六阶段编排
│
├── modules/                       # 浏览器路径功能实现
│   ├── algorithm/                 # 策略生命周期 / 代码 / 回测运行与取消
│   ├── score/                     # 签到 / 阅读 / 积分查询
│   ├── research/                  # 研究环境文件
│   ├── history/                   # 回测历史 SQLite
│   └── parse/                     # 本地日志解析（纯离线）
│
├── (策略侧 jqtools/ 已迁到 LingStrategies 仓库，本仓库不再包含)
│
├── tests/                         # 单元 + 集成测试
├── reference/                     # 历史参考实现（不参与构建测试）
│
├── pyproject.toml                 # 打包；jqcli = cli.__main__:main
└── requirements.txt
```

运行期产物按性质分两处：含账号信息或在项目目录里会被误提交的（`log/`、`img/`、`traces/`、`browser_data/`、`config.ini`、cookies、`backtest_history.db`）统一在 `~/.jqcli/` 下；回测产物 `result_jq/` 落在策略文件所在目录，研究环境下载默认落当前目录——两者都是用户主动要的产出，跟策略文件放一起更好找。

## 模块职责一览

| 路径 | 职责 |
|------|------|
| `cli/__main__.py` | 子命令注册、全局参数、入口 |
| `cli/_output.py` | client 生命周期 + JSON/人类输出 + 退出码 |
| `cli/commands/*` | 各命令组的 args → JQClient 调用 |
| `api/client.py` | 业务方法、校验、后处理、少数复杂调度 |
| `api/decorators.py` | `@dispatch_op` 去掉 http/browser 闭包样板 |
| `api/transport/dispatcher.py` | mode 路由、两个名单、回测专用调度 |
| `api/transport/http_transport.py` | 调 `transport/*` 完成 HTTP 语义 |
| `api/transport/browser_transport.py` | 调 `modules/*` / `core/*` 完成浏览器语义 |
| `transport/client.py` | ApiClient：headers、UA、XSRF、cookie 刷新、冷启动重试 |
| `core/paths.py` | 运行期数据目录解析（`~/.jqcli/` 下各子目录，`JQCLI_HOME` 可覆盖） |
| `core/config.py` | `~/.jqcli/config.ini` 读写、账号 upsert、权限收紧、手机号脱敏 |
| `core/doctor.py` | 自检项（依赖/Chromium/登录/积分/策略/研究环境），超时降级为 unverified |
| `core/setup_flow.py` | `jqcli setup` 六阶段编排，返回 `SetupReport`（human/json 共用） |
| `core/playwright_manager.py` | 启动/连接 Chrome |
| `core/login.py` / `captcha.py` | 登录流与滑块 |
| `modules/algorithm/*` | 策略 CRUD、代码、回测 submit/poll/fetch、取消三步 |
| `modules/score/*` | 签到、阅读、积分 |
| `modules/research/*` | 研究环境文件操作 |
| `modules/history/*` | `~/.jqcli/backtest_history.db` |
| `modules/parse/log_parser.py` | 提取 `[交易]` / `[盘后]` |
| `LingStrategies/jqtools/jqtool.py` | 策略侧 `from jqtool import *`（本仓库不再包含） |

## 一键回测数据流（端到端）

```
jqcli backtest <file>
  → 建策略 → 上传代码 → 提交回测 → 轮询
  → 下载日志 → log_parser 解析
  → result_jq/<策略>_<时间戳>_<起>_<止>_<资金>/
        summary.json / trades.json / holdings.json
        report.html / *.log / 策略代码快照
  → 写入本地 SQLite（modules/history）
```

## 如何新增功能（检查清单）

1. **定 op 名**（如 `list_xxx`），决定是否需要网络。
2. **HTTP**：`transport/` 实现端点 → `HttpTransport` 注册。
3. **浏览器**（若需要）：`modules/` 实现 → `BrowserTransport` 注册。
4. **编排**：`JQClient` 加 `@dispatch_op` 或手写方法；后处理放在编排层。
5. **调度名单**：仅当明确需要时改 `FALLBACK_WHITELIST` / `BROWSER_ONLY_OPERATIONS`（见 [05-dispatch.md](05-dispatch.md)）。
6. **CLI**：`commands/` + `__main__.py` 注册；保持 `--help` 与测试一致。
7. **测试**：dispatcher 决策、传输层、CLI help、业务后处理按家族补测。
