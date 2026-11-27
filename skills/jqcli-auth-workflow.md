---
name: jqcli-auth-workflow
description: |
  聚宽账号认证管理工作流。通过 jqcli auth 命令管理多账号配置、登录态与切换。
  命令：status/update/list/login/logout/switch/add/rename/delete
keywords: jqcli, auth, 认证, 账号, 登录, jqcli auth
---

# JQCLI 账号认证管理工作流

## 概述

认证管理命令用于维护本地多账号配置与登录态缓存：
- 检查 / 更新 / 强制重登录
- 多账号新增、重命名、切换、删除
- 登出清缓存（不改账号配置）

账号配置位于 `~/.jqcli/config.ini`，cookie 缓存在 `~/.jqcli/joinquant_cookies_<账号>.json`。

## 命令一览

```bash
# 检查 / 更新登录态
jqcli auth status           # 检查当前账号 cookie 是否有效
jqcli auth update           # 检查登录态 + 手机号；失效自动登录
jqcli auth login            # 强制重新登录（覆盖现有 cookie）

# 多账号管理
jqcli auth list             # 列出所有已配置账号
jqcli auth add [-n <名称>] -u <用户名> -p <密码>  # 添加新账号（-n 可选；省略时用 account<N>）
jqcli auth rename <索引> -n <新名>               # 重命名账号
jqcli auth switch <索引>                         # 切换活跃账号
jqcli auth delete <索引>                         # 删除账号配置
jqcli auth logout                              # 清除当前账号的登录态缓存（保留账号配置）
jqcli auth logout --cookies                     # 同时清除 cookies 文件（彻底清干净）
```

## 子命令分类

| 类别 | 命令 | 是否改账号配置 | 是否动 cookie |
|------|------|---------------|---------------|
| 状态查询 | `status`、`list` | 否 | 否 |
| 登录态刷新 | `update`、`login`、`logout` | 否 | 是 |
| 账号 CRUD | `add`、`rename`、`switch`、`delete` | 是 | 部分（switch 会复用新账号 cookie） |

## 常用工作流

### 1. 首次添加新账号

```bash
# 添加账号（带自定义名称）
jqcli auth add -n account2 -u myuser2 -p mypass2

# 添加账号（省略 -n，自动命名为 accountN）
jqcli auth add -u myuser3 -p mypass3

# 切到新账号
jqcli auth switch 2

# 触发登录拿 cookie
jqcli auth login

# 验证登录态
jqcli auth status
```

### 2. 当前账号 cookie 失效

```bash
# 先看状态
jqcli auth status            # 输出可能提示"未认证"或"已过期"

# 自动检测并登录（推荐）
jqcli auth update            # 检查登录态 + 手机号；失效自动重登

# 强制重登（update 失败时用）
jqcli auth login
```

### 3. 多账号快速切换

```bash
# 看所有账号
jqcli auth list              # 输出索引、名称、用户名

# 切到指定账号
jqcli auth switch 1

# 验证
jqcli auth status            # 应输出新账号名 + "有效"
```

### 4. 清理账号

```bash
# 只清登录态（保留账号配置，下次还能直接 login）
jqcli auth logout

# 删除账号配置（不可恢复）
jqcli auth delete 3
```

## 注意事项

1. **索引不是名称**：`switch` / `rename` / `delete` 用 `auth list` 显示的数字索引，不是账号名
2. **logout ≠ delete**：`logout` 只清 cookie，账号仍存在；`delete` 会移除账号配置
3. **测试会污染配置**：`auth add` / `rename` / `switch` / `delete` 改 `config.ini`，测试完需恢复原状

## JSON 输出

所有命令支持 `--json` 输出结构化结果：

```bash
jqcli --json auth status
jqcli --json auth list
```
```