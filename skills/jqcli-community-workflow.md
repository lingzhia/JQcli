---
name: jqcli-community-workflow
description: |
  聚宽社区帖子浏览与策略克隆工作流。通过 jqcli community 命令浏览帖子、查看详情、克隆策略。
  命令：latest/detail/clone-strategy
keywords: jqcli, community, 社区, 帖子, 克隆策略, jqcli community
---

# JQCLI 社区浏览与策略克隆工作流

## 概述

社区命令用于浏览聚宽社区帖子（找策略灵感、看讨论）以及把帖子里的策略代码克隆到自己的策略库：
- 列出最新帖子
- 查看帖子详情（正文、回复、回测统计）
- 克隆帖子关联的策略代码

## 命令一览

```bash
# 列出帖子
jqcli community latest
jqcli community latest --page-size 20 --max-pages 3
jqcli community latest --tags 101,102 --since-id 10000
jqcli community latest --until 2025-12-31            # 拉取到指定截止时间
jqcli community latest --list-type 2                  # 切换社区列表类型

# 查看详情
jqcli community detail <帖子ID>
jqcli community detail <帖子ID> --reply-pages 3
jqcli community detail <帖子ID> --all-replies
jqcli community detail <帖子ID> --with-backtest-stats

# 克隆策略
jqcli community clone-strategy <帖子ID>
jqcli community clone-strategy <帖子ID> --backtest-id <回测ID>
jqcli community clone-strategy <帖子ID> --reply-id <回复ID> --yes
```


## 常用工作流


### 1. 浏览最新帖子
```bash

# 默认拉第 1 页
jqcli community latest

# 拉前 3 页（每页 20 条）
jqcli community latest --page-size 20 --max-pages 3

# 按标签筛选（标签 ID 用逗号分隔）
jqcli community latest --tags 101,102

# 增量拉取（ID 之后）
jqcli community latest --since-id 10000

# 截止时间（支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS）
jqcli community latest --until 2025-12-31
jqcli community latest --until "2025-12-31 18:00:00"

# 切换列表类型（默认 1=文章，其他值含义见聚宽社区页面）
jqcli community latest --list-type 2
```

### 2. 查看帖子详情与回测

```bash
# 基本详情
jqcli community detail 12345

# 看前 3 页回复
jqcli community detail 12345 --reply-pages 3

# 拉全部回复
jqcli community detail 12345 --all-replies

# 顺便带回测统计指标
jqcli community detail 12345 --with-backtest-stats
```

### 3. 克隆策略到本地

```bash
# 基本克隆（帖子只有一个策略时直接用）
jqcli community clone-strategy 12345

# 指定某个回测对应的代码版本
jqcli community clone-strategy 12345 --backtest-id 67890

# 从回复里克隆作者附的代码
jqcli community clone-strategy 12345 --reply-id 54321

# 跳过二次确认
jqcli community clone-strategy 12345 --yes
```

## 常用筛选参数

| 参数 | 适用命令 | 作用 |
|------|----------|------|
| `--page-size N` | `latest` | 每页条数 |
| `--max-pages N` | `latest` | 最多拉几页（**不传则一直拉到平台尽头**） |
| `--until TIME` | `latest` | 截止时间，支持 `YYYY-MM-DD` 或 `YYYY-MM-DD HH:MM:SS` |
| `--list-type N` | `latest` | 社区 listType（默认 1=文章） |
| `--tags <tag_id,...>` | `latest` | 标签 ID 列表（逗号分隔） |
| `--since-id <ID>` | `latest` | 增量拉取 |
| `--reply-page N` | `detail` | 讨论区起始页（默认 1） |
| `--reply-pages N` / `--all-replies` | `detail` | 回复页数 / 拉全部 |
| `--with-backtest-stats` | `detail` | 带回测统计 |
| `--backtest-id ID` | `clone-strategy` | 选特定回测对应的代码 |
| `--reply-id ID` | `clone-strategy` | 从回复里克隆代码 |
| `--yes` | `clone-strategy` | 跳过交互确认 |
## 注意事项

1. **帖子 ID 是数字**：`detail` / `clone-strategy` 需要帖子 ID（从 `latest` 输出获取），不是标题
2. **克隆二次确认**：默认会提示选择回测/回复；CI/批处理加 `--yes`
3. **同名处理**：`clone-strategy` 会在平台创建新策略，若重名会冲突，需先用 `strategies list` 排查

## JSON 输出

所有命令支持 `--json` 输出结构化结果：

```bash
jqcli --json community latest
jqcli --json community detail 12345
```