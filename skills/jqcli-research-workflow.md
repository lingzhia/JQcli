---
name: jqcli-research-workflow
description: |
  聚宽研究环境文件操作工作流。通过 jqcli research 命令管理研究环境中的文件。
  命令：list/show/upload/download/create/delete/rename
keywords: jqcli, research, 研究环境, 文件操作, jqcli research
---

# JQCLI 研究环境文件工作流

## 概述

研究环境文件操作用于管理聚宽研究环境中的文件：
- 列出文件（支持多级子目录路径）
- 查看文件内容 / 上传到根目录 / 从根目录下载
- 创建文件（按后缀自动判断类型）、删除（默认回收站）、重命名
- `jqcli research show` / `download` 支持子目录语法（如 `logs/file.log`）

## 命令一览

```bash
# 列出文件（subdir 是 *列表*，可省；多级子目录如 logs/2026）
jqcli research list                       # 列出根目录
jqcli research list logs                  # 列出 logs 子目录
jqcli research list data/prices           # 列出 data/prices 子目录

# 查看文件内容（支持子目录语法 logs/file.log）
jqcli research show README.md
jqcli research show logs/run.log

# 创建文件（省略类型则按后缀自动判断：.ipynb→notebook，其他→text）
jqcli research create 新策略.ipynb notebook
jqcli research create 新文件夹 folder
jqcli research create notes.py            # 默认 text

# 删除文件（支持通配符；--permanent 永久删除）
jqcli research delete file1.ipynb file2.txt
jqcli research delete "logs/*.log"
jqcli research delete file.ipynb --permanent

# 重命名（支持子目录路径）
jqcli research rename old.py new.py
jqcli research rename logs/old.log logs/new.log

# 下载文件（save_dir 可省，默认当前目录）
jqcli research download analysis.ipynb                # 下载到当前目录
jqcli research download logs/file.log ./output

# 上传文件（**仅上传到根目录**，同名文件会覆盖；不支持指定子目录）
jqcli research upload ./strategy.py
jqcli research upload ./utils.py ./config.json        # 多个文件可连续上传
```

> ⚠️ **`upload` 只能上传到根目录**——子目录上传要先 upload 到根目录再 `rename` 移过去；或直接在研究环境手动拖拽。

## 文件类型

创建文件时**省略类型**则按后缀自动判断：`.ipynb` → `notebook`，其他 → `text`。显式指定可传第二参。

| 类型 | 说明 |
|------|------|
| `notebook` | Jupyter notebook |
| `text` | 文本文件（默认） |
| `folder` | 文件夹 |

## 常用工作流


### 1. 同步本地文件到研究环境

```bash
# 上传单个文件
jqcli research upload ./strategy.py

# 上传多个文件
jqcli research upload ./utils.py
jqcli research upload ./config.json
```

### 2. 备份研究环境文件

```bash
# 列出根目录
jqcli research list

# 列出子目录
jqcli research list logs

# 下载文件
jqcli research download logs/data.csv ./backup/
```

### 3. 清理旧日志

```bash
# 列出日志
jqcli research list logs

# 删除旧日志（先确认）
jqcli research delete logs/old_log_2025.log
```

## 路径说明

```
# 根目录文件
file.ipynb

# 子目录文件
logs/data.csv
logs/2026/strategy.log
```

## 注意事项

1. **文件大小**：上传大文件可能需要较长时间
2. **同名文件**：上传同名文件会覆盖
3. **回收站**：默认删除放入回收站，用 `--permanent` 永久删除
4. **通配符**：删除时支持 `*` 通配符

## JSON 输出

所有命令支持 `--json` 输出结构化结果：

```bash
jqcli --json research list
jqcli --json research list logs
```
