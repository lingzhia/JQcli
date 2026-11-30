---
name: jqcli-strategy-workflow
description: |
  聚宽策略管理工作流。通过 jqcli strategies 命令管理平台上的策略。
  命令：list / create / show / code / run / replace / rename / delete / history / cancel / result / error
keywords: jqcli, strategy, 策略, jqcli strategies, 取消回测, cancel
---

# JQCLI 策略管理工作流

## 概述

策略管理功能用于管理聚宽平台上的策略：
- 列出、创建、查看策略代码
- 下载/替换/重命名/删除策略
- 运行回测 + 取消运行中回测
- 查看回测历史、统计、结果、错误

## 命令一览

```bash
# 列出所有策略
jqcli strategies list

# 创建策略
jqcli strategies create <名称> [类型]

# 显示策略代码（输出到终端）
jqcli strategies show <名称>

# 保存策略代码到文件
jqcli strategies code <名称> <保存路径>

# 运行策略回测（平台已有策略）
jqcli strategies run <名称> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--capital N] [--frequency daily]

# 替换策略代码
jqcli strategies replace <名称> <本地文件>

# 重命名策略
jqcli strategies rename <名称> <新名称>

# 删除策略（支持模糊匹配 + 批量）
jqcli strategies delete <名称> [<名称> ...]

# 取消正在运行的回测
jqcli strategies cancel <回测ID>

# 查看回测历史（history 子命令组；history 本身默认 = history ls）
jqcli strategies history --strategy xxx [--status done|failed|running]   # 列出（默认 50 条）
jqcli strategies history ls --strategy xxx [--status ...] [--all]         # 同上，显式 ls
jqcli strategies history stats <回测ID>     # 查看统计指标
jqcli strategies history log <回测ID> [--error] [--no-all] [--offset N] [--max-pages N]   # 查看日志
jqcli strategies history trades <回测ID>    # 查看每笔交易
jqcli strategies history positions <回测ID> # 查看每日持仓
jqcli strategies history detail <回测ID>    # 查看详情（含源码）
jqcli strategies history delete <回测ID> [--compile]    # 删除记录；--compile 仅删编译记录

# ⚠️  history log 单页受 API 限制，长回测常截断；--max-pages 默认 50 页
# ✅  完整日志请用 jqcli backtest <策略文件> 一键回测，日志自动落到 result_jq/ 目录

# trades/positions：分别查看每笔成交（日期/代码/方向/价格/数量）和每日持仓快照
# 数据来自 /algorithm/backtest/result，HTTP 一次请求拿全

# 查看回测结果
jqcli strategies result <回测ID>

# 查看错误日志
jqcli strategies error <回测ID>
```


创建策略时可指定类型：

| 类型 | 说明 |
|------|------|
| `empty` | 空策略（默认） |
| `stock` | 股票策略 |
| `future` | 期货策略 |
| `margin` | 融资融券策略 |
| `multi_factor` | 多因子策略 |
| `portfolio` | 组合策略 |

## 命令详解

### 创建策略

```bash
# 创建空策略（默认类型）
jqcli strategies create 我的策略

# 创建股票策略
jqcli strategies create 我的股票策略 stock

# 创建期货策略
jqcli strategies create 我的期货策略 future
```

### 显示策略代码

```bash
# 在终端显示策略代码（不保存）
jqcli strategies show 我的策略
```

### 运行策略回测

```bash
# 运行已创建策略的回测
jqcli strategies run 我的策略

# 指定回测参数
jqcli strategies run 我的策略 --start 2026-01-01 --end 2026-06-11 --capital 100000

# 指定频率
jqcli strategies run 我的策略 --frequency daily   # 日频（默认）
jqcli strategies run 我的策略 --frequency minute  # 分钟级
jqcli strategies run 我的策略 --frequency tick    # tick 级


```bash
# 默认走 HTTP 模式（POST /algorithm/index/cancel + window.tokenData，0.9s 完成）
jqcli strategies cancel <回测ID>

# 强制走浏览器三步流程（点取消 → 弹窗确认 → 等状态）
jqcli --browser strategies cancel <回测ID>
```

- 仅能取消 running 状态的回测；done/cancelled/failed 状态会早退报"不在运行中"
- 历史 API 状态更新有 30+ 秒延迟，但平台页面实时显示"已取消，实际耗时XX"
- 回测时长按"实际耗时"扣免费配额，立即取消几乎不消耗


## 常用工作流


### 1. 下载并修改策略

```bash
# 1. 列出策略
jqcli strategies list

# 2. 保存策略代码
jqcli strategies code "目标策略" /tmp/strategy.py

# 3. 本地修改代码...
# 编辑 /tmp/strategy.py

# 4. 替换平台策略代码
jqcli strategies replace "目标策略" /tmp/strategy.py

# 5. 运行回测
jqcli backtest "目标策略" --start 2026-01-01 --end 2026-06-11
```

### 2. 备份所有策略

```bash
# 列出策略
jqcli strategies list

# 逐个保存代码
jqcli strategies code "策略1" ./backups/策略1.py
jqcli strategies code "策略2" ./backups/策略2.py
```

### 3. 清理策略

```bash
# 删除单个策略
jqcli strategies delete "不需要的策略"

# 删除时谨慎操作，删除后不可恢复
```

## 注意事项

1. **模糊匹配**：仅 `delete` 命令支持按名称模糊匹配多个策略；`replace` / `rename` / `code` / `show` / `run` 都需要**精确策略名**
2. **不可逆操作**：删除策略不可恢复，请谨慎操作
3. **代码安全**：替换代码前建议先下载备份
4. **无 `strategies open` 子命令**：浏览器/编辑器打开策略请用 `code <名称> <保存路径>` 下载到本地后用编辑器打开

## JSON 输出

所有命令支持 `--json` 输出结构化结果：

```bash
jqcli --json strategies list
```
