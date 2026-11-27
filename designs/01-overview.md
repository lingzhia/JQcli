# 01 项目概述

## 定位

JQCLI 是聚宽（JoinQuant）平台的操作工具集：用统一的 CLI / Python API 完成登录、积分、策略、回测、研究环境文件、社区浏览等平台操作，供人类与 AI Agent 调用。

```
人类 / AI Agent
    │
    ├── jqcli <cmd>          # CLI 入口
    └── from jqcli import JQClient   # Python API 入口
              │
              ▼
         聚宽平台（www.joinquant.com）
```

## 能力范围

| 模块 | 能力 |
|------|------|
| 积分 | 签到 + 阅读文章领积分；查询当前积分 |
| 策略 | 创建 / 列表 / 打开 / 改代码 / 重命名 / 删除 |
| 回测 | 一键回测（本地文件或已有策略）；结果 / 日志 / 交易 / 持仓；取消运行中回测 |
| 研究环境 | 文件 list / show / create / rename / upload / download / delete |
| 社区 | 帖子列表 / 详情 / 克隆策略 |
| 本地旁路 | 回测历史 SQLite；日志解析 `[交易]` / `[盘后]` |

## 使用者

| 角色 | 入口 | 关心什么 |
|------|------|----------|
| 人类 | `jqcli`、`scripts/jq_*` | 命令输出、回测报告 |
| AI Agent | `jqcli` / `JQClient`、`SKILL.md` | 稳定退出码、`ApiResult`、可脚本化 |
| 策略作者（平台侧） | `from jqtool import *`（模块在 LingStrategies/jqtools/） | 日志同步、交易信号转发（见 [07-jqtools.md](07-jqtools.md)） |

## 与聚宽平台的关系

- 不替代平台 UI，只自动化平台已有的页面与接口。
- 默认 **HTTP 优先**（快），必要时 **浏览器兜底**（验证码、JS 渲染、签到等）。
- 凭证与状态统一落在 `~/.jqcli/`（账号、cookies、状态、本地回测库）。
- 回测产物落到策略同目录 `result_jq/`，便于随策略一起归档。

## 非目标

- 不做策略回测引擎本身（回测在聚宽服务端跑）。
- 不做交易撮合；信号转发是策略侧旁路，见 [07-jqtools.md](07-jqtools.md)。
- 不保证聚宽页面改版后浏览器路径永久可用；HTTP 端点变化需同步维护 `transport/`。
