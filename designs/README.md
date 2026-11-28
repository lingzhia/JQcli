# designs/ — JQCLI 设计方案

本目录只放**设计方案**：系统如何分层、模式如何调度、模块职责边界、扩展方式。  
**不放**版本更新记录、实施计划、验收步骤、命令手册——那些属于 `docs/`、git 历史或工作记录。

## 文档地图（从上到下阅读顺序）

| 文档 | 回答什么 | 权威性 |
|------|----------|--------|
| [01-overview.md](01-overview.md) | 项目是什么、覆盖哪些能力、给谁用 | 定位 |
| [02-principles.md](02-principles.md) | 必须遵守的设计原则与硬约束 | 约束 |
| [03-structure.md](03-structure.md) | 目录怎么组织、各模块职责、如何加功能 | 结构 |
| [04-architecture.md](04-architecture.md) | 4 层架构如何协作、一次调用怎么走 | 架构 |
| [05-dispatch.md](05-dispatch.md) | hybrid/http/browser 如何决策、白名单 | **模式选择唯一权威** |
| [06-transports.md](06-transports.md) | HTTP / 浏览器两条实现路径的设计 | 实现 |
| [07-jqtools.md](07-jqtools.md) | 策略侧 jqtool 与日志标签设计（代码已迁到 LingStrategies） | 策略侧 |
| [08-jqtools-config.md](08-jqtools-config.md) | jqtools 库配置怎么由 jqcli 按功能开关收集、注入并上传 | 配置管理 |
| [09-config-command.md](09-config-command.md) | `jqcli config` 如何统一查看/编辑全部配置项 | 配置管理 |
| [10-tools-command.md](10-tools-command.md) | `jqcli tools` 如何检查、补充配置并上传自定义库 | 自定义库 |
| [11-browser-as-spec.md](11-browser-as-spec.md) | 浏览器操作如何当作「人类操作规格」被录制，并用 `jqcli probe` 与 HTTP 实现对照 | **HTTP 实现对照基准** |

## 与其他文档的边界

| 目录 | 放什么 |
|------|--------|
| `designs/` | 设计方案（本目录） |
| `docs/` | 使用手册、测试验收、运维速查 |
| `SKILL.md` / `skills/` | Agent 怎么用命令（不重复架构细节） |
| `AGENTS.md` | 仓库协作约定（测试、commit、禁忌） |

## 权威边界

- **传输模式 / 调度白名单**以 [05-dispatch.md](05-dispatch.md) 为唯一权威；其他文档只引用不复述。
- Skill 文档（`SKILL.md` / `skills/*.md`）不承载模式细节，Agent 无需关心。
- 命令是否仍与 `--help` 一致，以代码 + `tests/test_help_consistency.py` 为准，不以文档命令表为准。
