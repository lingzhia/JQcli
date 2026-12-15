# JQCLI 命令参考

逐条列出全部 **11 个顶层命令、52 个子命令** 的参数。每节由 `jqcli <命令> --help` 的输出整理，帮助文本以代码为准。

## 全局选项

可写在命令前（影响账号与访问方式）或命令后（影响输出），个别选项位置敏感时见各命令说明。

| 选项 | 说明 |
|---|---|
| `-h, --help` | 显示帮助并退出 |
| `--account N` | 临时指定账号（索引/名称/手机号），必须放在命令之前 |
| `--http` | 强制 HTTP 模式（失败直接返回） |
| `--cdp` | 开发模式：接管/启动可见 Chrome，结束后保留（需系统 Chrome，按各平台常见路径查找；与 `--browser` 的内置 Chromium 无关） |
| `--browser` | 强制浏览器模式（默认用内置 Chromium，无头） |
| `--agent` | 同 --browser（保留兼容） |
| `--trace-network` | 录制浏览器网络请求到 traces/*.har |
| `--debug` | 调试模式（保存截图） |
| `--json` | 以 JSON 输出（脚本/Agent 友好） |
| `--cookies-file FILE` | 指定 cookies 文件（默认 joinquant_cookies.json） |

## 退出码与输出

| 场景 | 退出码 | 说明 |
|---|---|---|
| 成功 | `0` | 人读文本，或 `--json` 的结构化数据 |
| 失败 | `1` | stderr 给出原因；`--json` 时 `success` 为 `false` |
| `setup --check` 发现缺口 | `1` | 只读体检，不会修改任何文件 |

`--json` 输出统一为：

```json
{ "success": true, "data": { }, "error": null, "metadata": { } }
```

## 命令总览

| 命令 | 作用 | 需要联网 |
|---|---|---|
| `setup` | 初始化环境、账号、自定义库配置并登录自检 | 是 |
| `config` | 查看/修改本地配置项 | 否 |
| `tools` | 自定义库（jqtools）检查、配置与上传 | 上传时是 |
| `score` | 每日积分任务（签到 + 阅读） | 是 |
| `query` | 查询积分余额 | 是 |
| `auth` | 账号登录、状态、增删改查切换 | 登录时是 |
| `strategies` | 平台策略与回测记录管理 | 是 |
| `backtest` | 本地策略一键回测、日志解析 | 是 |
| `research` | 研究环境文件管理 | 是 |
| `community` | 社区帖子浏览与策略克隆 | 是 |
| `probe` | 浏览器规格录制与 HTTP 对照（前端逆向用） | 是 |

## `setup`

初始化配置、登录与自检

```
jqcli setup [-h] [-y] [-u USERNAME] [-p PASSWORD] [--password-stdin] [-n ACCOUNT_NAME] [--accounts-file PATH] [--set-default | --no-set-default] [--no-login] [--check] [--full] [--force] [--timeout SECONDS] [--no-jqtools] [--no-jqtools-upload] [--jqtools-feishu | --no-jqtools-feishu] [--jqtools-trade-bridge {none,qmt,mini,ths,zx}] [--jqtools-feishu-app-id JQTOOLS_FEISHU_APP_ID] [--jqtools-feishu-app-secret JQTOOLS_FEISHU_APP_SECRET] [--jqtools-feishu-receive-id JQTOOLS_FEISHU_RECEIVE_ID] [--jqtools-feishu-receive-id-type JQTOOLS_FEISHU_RECEIVE_ID_TYPE] [--jqtools-qmt-server JQTOOLS_QMT_SERVER] [--jqtools-qmt-api-key JQTOOLS_QMT_API_KEY] [--jqtools-qmt-account JQTOOLS_QMT_ACCOUNT] [--jqtools-ths-server JQTOOLS_THS_SERVER] [--jqtools-ths-token JQTOOLS_THS_TOKEN] [--jqtools-zx-server JQTOOLS_ZX_SERVER] [--jqtools-zx-token JQTOOLS_ZX_TOKEN] [--jqtools-set KEY=VALUE] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `-y, --yes` | 不提问，用参数直接配齐（stdin 非终端时自动生效） |
| `-u, --username USERNAME` | 聚宽手机号 |
| `-p, --password PASSWORD` | 密码（会出现在进程列表，建议改用 --password-stdin） |
| `--password-stdin` | 从标准输入读一行作为密码（推荐 Agent 使用） |
| `-n, --account-name ACCOUNT_NAME` | 账号显示名称，默认「主要账号」 |
| `--accounts-file PATH` | 批量账号文件（JSON 或 INI，'-' 表示从标准输入读） |
| `--set-default` | 把新写入的账号设为默认（默认行为） |
| `--no-set-default` | 不改变当前默认账号 |
| `--no-login` | 只写配置，不登录 |
| `--check` | 只体检：不写配置文件、不登录，只报告现状（优先级高于 --yes） |
| `--full` | 自检扩展到全部模块（含社区、回测历史库） |
| `--force` | 覆盖已存在的同名账号 |
| `--timeout SECONDS` | 单项网络检查超时秒数，默认 10 |

**jqtools 库配置**

| 参数 | 说明 |
|---|---|
| `--no-jqtools` | 跳过 jqtools 配置收集与上传 |
| `--no-jqtools-upload` | 只把配置写进 config.ini，不上传库 |
| `--jqtools-feishu` | 启用飞书告警（需再给 app id / secret / 接收方） |
| `--no-jqtools-feishu` | 关闭飞书告警 |
| `--jqtools-trade-bridge {none,qmt,mini,ths,zx}` | 启用交易桥并选类型；none 表示关闭 |
| `--jqtools-feishu-app-id JQTOOLS_FEISHU_APP_ID` | 飞书应用 ID |
| `--jqtools-feishu-app-secret JQTOOLS_FEISHU_APP_SECRET` | 飞书应用 Secret |
| `--jqtools-feishu-receive-id JQTOOLS_FEISHU_RECEIVE_ID` | 飞书接收方 ID |
| `--jqtools-feishu-receive-id-type JQTOOLS_FEISHU_RECEIVE_ID_TYPE` | 接收方类型：chat_id / open_id |
| `--jqtools-qmt-server JQTOOLS_QMT_SERVER` | QMT 服务端地址 |
| `--jqtools-qmt-api-key JQTOOLS_QMT_API_KEY` | QMT API Key |
| `--jqtools-qmt-account JQTOOLS_QMT_ACCOUNT` | QMT 账户号（仅 qmt） |
| `--jqtools-ths-server JQTOOLS_THS_SERVER` | 同花顺跟单器地址 |
| `--jqtools-ths-token JQTOOLS_THS_TOKEN` | 同花顺跟单器 Token |
| `--jqtools-zx-server JQTOOLS_ZX_SERVER` | 中信跟单器地址 |
| `--jqtools-zx-token JQTOOLS_ZX_TOKEN` | 中信跟单器 Token |
| `--jqtools-set KEY=VALUE` | 通用覆盖任意 jqtools 配置项，可重复 |

## `score`

执行积分任务（签到 + 阅读）

```
jqcli score [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

## `query`

查询当前积分

```
jqcli query [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

## `config`

查看/修改配置项（无需登录）

```
jqcli config [-h] [--mask] [--verbose] [--debug] [--json] [--cookies-file COOKIES_FILE] <动作> ...
```

| 子命令 | 说明 |
|---|---|
| `list` | 列出全部配置项 |
| `get` | 查看单个配置项 |
| `set` | 修改单个配置项 |
| `unset` | 删除单个配置项（恢复默认） |
| `edit` | 交互逐项编辑 |
| `path` | 显示配置文件路径 |

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 隐藏敏感值（默认显示明文） |
| `--verbose` | 附加每项的用途说明 |

### `list`

列出全部配置项

```
jqcli config list [-h] [--mask] [--verbose] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 隐藏敏感值（默认显示明文） |
| `--verbose` | 附加每项的用途说明 |

### `get`

查看单个配置项

```
jqcli config get [-h] [--mask] [--debug] [--json] [--cookies-file COOKIES_FILE] key
```

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 隐藏敏感值（默认显示明文） |

### `set`

修改单个配置项

```
jqcli config set [-h] [--mask] [--debug] [--json] [--cookies-file COOKIES_FILE] key value
```

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 回显时隐藏敏感值 |

### `unset`

删除单个配置项（恢复默认）

```
jqcli config unset [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] key
```

### `edit`

交互逐项编辑

```
jqcli config edit [-h] [--mask] [--all] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 敏感项隐藏 |
| `--all` | 未开启功能的配置项也强制编辑 |

### `path`

显示配置文件路径

```
jqcli config path [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

## `tools`

自定义库检查、配置与上传

```
jqcli tools [-h] [--mask] [--debug] [--json] [--cookies-file COOKIES_FILE] <动作> ...
```

| 子命令 | 说明 |
|---|---|
| `check` | 检查配置与库文件是否就绪 |
| `show` | 预览将注入的常量 |
| `config` | 补充自定义库配置 |
| `upload` | 注入配置并上传到研究环境 |

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 隐藏敏感值（默认明文） |

### `check`

检查配置与库文件是否就绪

```
jqcli tools check [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `show`

预览将注入的常量

```
jqcli tools show [-h] [--mask] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--mask` | 隐藏敏感值（默认明文） |

### `config`

补充自定义库配置

```
jqcli tools config [-h] [--set KEY=VALUE] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--set KEY=VALUE` | 非交互写入，可重复；键可省略 jqtools. 前缀 |

### `upload`

注入配置并上传到研究环境

```
jqcli tools upload [-h] [--dry-run] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--dry-run` | 只打印上传计划，不联网 |

## `probe`

浏览器规格录制与 HTTP 对照

```
jqcli probe [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] <动作> ...
```

| 子命令 | 说明 |
|---|---|
| `list` | 列出已登记的规格与基线状态 |
| `show` | 打印某个操作的人类动作记录 |
| `record` | 用真实浏览器录制基线 |
| `compare` | HTTP 实现与基线比对 |

### `list`

列出已登记的规格与基线状态

```
jqcli probe list [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `show`

打印某个操作的人类动作记录

```
jqcli probe show [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] op
```

### `record`

用真实浏览器录制基线

```
jqcli probe record [-h] [--yes] [--debug] [--json] [--cookies-file COOKIES_FILE] op
```

**选项**

| 参数 | 说明 |
|---|---|
| `--yes` | 确认执行（会真实改变账户状态） |

### `compare`

HTTP 实现与基线比对

```
jqcli probe compare [-h] [--yes] [--debug] [--json] [--cookies-file COOKIES_FILE] op
```

**选项**

| 参数 | 说明 |
|---|---|
| `--yes` | 确认执行（会真实改变账户状态） |

## `auth`

账号认证与切换

```
jqcli auth [-h] {status,update,login,logout,list,add,switch,delete,rename} ...
```

| 子命令 | 说明 |
|---|---|
| `status` | 检查认证状态 |
| `update` | 检查登录状态和手机号，更新缓存；失效自动登录 |
| `login` | 强制重新登录，更新 cookie 和登录状态 |
| `logout` | 清除登录态缓存（logout） |
| `list` | 列出所有账号 |
| `add` | 添加账号 |
| `switch` | 切换账号 |
| `delete` | 删除账号 |
| `rename` | 重命名账号 |

### `status`

检查认证状态

```
jqcli auth status [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `update`

检查登录状态和手机号，更新缓存；失效自动登录

```
jqcli auth update [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `login`

强制重新登录，更新 cookie 和登录状态

```
jqcli auth login [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `logout`

清除登录态缓存（logout）

```
jqcli auth logout [-h] [--cookies] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--cookies` | 同时清除 cookies 文件 |

### `list`

列出所有账号

```
jqcli auth list [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `add`

添加账号

```
jqcli auth add [-h] [-n NAME] -u USERNAME -p PASSWORD [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `-n, --name NAME` | 账号名称（自定义） |
| `-u, --username USERNAME` | 用户名（手机号） |
| `-p, --password PASSWORD` | 密码 |

### `switch`

切换账号

```
jqcli auth switch [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] index
```

### `delete`

删除账号

```
jqcli auth delete [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] index
```

### `rename`

重命名账号

```
jqcli auth rename [-h] -n NAME [--debug] [--json] [--cookies-file COOKIES_FILE] index
```

**选项**

| 参数 | 说明 |
|---|---|
| `-n, --name NAME` | 新名称 |

## `strategies`

策略管理与回测历史

```
jqcli strategies [-h] {list,create,history,run,show,code,replace,rename,delete,cancel,result,error} ...
```

| 子命令 | 说明 |
|---|---|
| `list` | 列出所有策略 |
| `create` | 创建策略 |
| `history` | 回测历史与记录管理 |
| `run` | 运行策略回测 |
| `show` | 显示策略代码 |
| `code` | 保存策略代码到本地文件 |
| `replace` | 替换策略代码 |
| `rename` | 重命名策略 |
| `delete` | 删除策略（支持单个或多个） |
| `cancel` | 取消正在运行的回测 |
| `result` | 查看回测结果 |
| `error` | 查看失败回测的错误日志 |

### `list`

列出所有策略

```
jqcli strategies list [-h] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

### `create`

创建策略

```
jqcli strategies create [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name [type]
```

### `history`

回测历史与记录管理

```
jqcli strategies history [-h] [--strategy STRATEGY] [--status STATUS] [--limit LIMIT] [--all] [--debug] [--json] [--cookies-file COOKIES_FILE] {ls,stats,log,trades,positions,delete,detail} ...
```

| 子命令 | 说明 |
|---|---|
| `ls` | 按策略列出回测记录 |
| `stats` | 查看回测统计指标 |
| `log` | 查看回测日志（返回数据可能不全） |
| `trades` | 查看回测交易记录（返回数据可能不全） |
| `positions` | 查看回测每日持仓（返回数据可能不全） |
| `delete` | 删除回测记录 |
| `detail` | 查看回测详情（含源码） |

**选项**

| 参数 | 说明 |
|---|---|
| `--strategy STRATEGY` | 策略名称（必填，handler 检查） |
| `--status STATUS` | 状态筛选 (all/done/failed/running) |
| `--limit LIMIT` | 返回数量 |
| `--all` | 返回该策略下的全部回测（不限 limit） |

#### `ls`

按策略列出回测记录

```
jqcli strategies history ls [-h] --strategy STRATEGY [--status STATUS] [--limit LIMIT] [--all] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--strategy STRATEGY` | 策略名称（必填） |
| `--status STATUS` | 状态筛选 (all/done/failed/running) |
| `--limit LIMIT` | 返回数量 |
| `--all` | 返回该策略下的全部回测（不限 limit） |

#### `stats`

查看回测统计指标

```
jqcli strategies history stats [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

#### `log`

查看回测日志（返回数据可能不全）

```
jqcli strategies history log [-h] [--offset OFFSET] [--error] [--no-all] [--max-pages MAX_PAGES] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

**选项**

| 参数 | 说明 |
|---|---|
| `--offset OFFSET` | 分页偏移（默认 0） |
| `--error` | 只看错误日志 |
| `--no-all` | 不拉全部，只取单页（默认拉全部） |
| `--max-pages MAX_PAGES` | 最大页数（默认 50） |

#### `trades`

查看回测交易记录（返回数据可能不全）

```
jqcli strategies history trades [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

#### `positions`

查看回测每日持仓（返回数据可能不全）

```
jqcli strategies history positions [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

#### `delete`

删除回测记录

```
jqcli strategies history delete [-h] [--compile] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

**选项**

| 参数 | 说明 |
|---|---|
| `--compile` | 仅删除编译记录 |

#### `detail`

查看回测详情（含源码）

```
jqcli strategies history detail [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

### `run`

运行策略回测

```
jqcli strategies run [-h] [--start START] [--end END] [--capital CAPITAL] [--frequency FREQUENCY] [--debug] [--json] [--cookies-file COOKIES_FILE] name
```

**选项**

| 参数 | 说明 |
|---|---|
| `--start START` | 开始日期 YYYY-MM-DD |
| `--end END` | 结束日期 YYYY-MM-DD |
| `--capital CAPITAL` | 起始资金 |
| `--frequency FREQUENCY` | 频率 (daily/minute/tick) |

### `show`

显示策略代码

```
jqcli strategies show [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name
```

### `code`

保存策略代码到本地文件

```
jqcli strategies code [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name save_path
```

### `replace`

替换策略代码

```
jqcli strategies replace [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name file_path
```

### `rename`

重命名策略

```
jqcli strategies rename [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name new_name
```

### `delete`

删除策略（支持单个或多个）

```
jqcli strategies delete [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] names [names ...]
```

### `cancel`

取消正在运行的回测

```
jqcli strategies cancel [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

### `result`

查看回测结果

```
jqcli strategies result [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

### `error`

查看失败回测的错误日志

```
jqcli strategies error [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] backtest_id
```

## `backtest`

一键回测本地策略、查平台回测记录、解析日志。**第一个位置参数决定走哪条路**：

| 第一个参数 | 行为 |
|---|---|
| `xxx.py` | 上传代码并跑回测，等价于 `backtest run xxx.py` |
| `run <file>` | 显式写法，与上一条完全等价 |
| `history [<回测ID>]` | 不带 ID 列出平台回测记录，带 ID 看单条详情 |
| `parse <日志>` | 解析本地日志，提取 `[交易]` / `[盘后]` 记录 |
| `all` | 平台最近 10 条回测（HTTP） |

跑平台上已有的策略（不上传本地代码）用 `jqcli strategies run <名称>`。

**回测参数（仅 `backtest [run] <file>` 生效）**

| 参数 | 说明 |
|---|---|
| `--start YYYY-MM-DD` | 开始日期 |
| `--end YYYY-MM-DD` | 结束日期 |
| `--capital N` | 起始资金，默认 100000 |
| `--frequency daily\|minute\|tick` | 回测频率 |
| `--use-credit` | 免费时长不足时消耗积分继续；**会扣积分，需人工确认** |

**history 参数（仅 `backtest history …` 生效）**

| 参数 | 说明 |
|---|---|
| `--strategy 名称` | 策略名，建议必填 |
| `--status STATUS` | `done` / `failed` / `running` |
| `--limit N` | 返回条数，默认 50 |
| `--sort SORT` | 排序字段，默认 `created_at` |
| `--order asc\|desc` | 排序方向，默认 `desc` |

**parse 参数（仅 `backtest parse …` 生效）**

| 参数 | 说明 |
|---|---|
| `--markdown` | 输出 Markdown 表格（配合 `--no-output`） |
| `--no-output` | 不写 `.json`，只输出到 stdout |

**示例**

```bash
jqcli backtest ./my_strategy.py --start 2026-01-01 --end 2026-06-11 --capital 100000
jqcli backtest history --strategy my_strategy --limit 20
jqcli backtest history <回测ID>
jqcli backtest parse result_jq/my_strategy_xxx/run.log
jqcli backtest all
```

## `community`

社区浏览

```
jqcli community [-h] {latest,detail,clone-strategy} ...
```

| 子命令 | 说明 |
|---|---|
| `latest` | 浏览社区最新帖子 |
| `detail` | 查看帖子详情 |
| `clone-strategy` | 从社区克隆策略 |

### `latest`

浏览社区最新帖子

```
jqcli community latest [-h] [--page-size PAGE_SIZE] [--max-pages MAX_PAGES] [--until UNTIL] [--list-type LIST_TYPE] [--tags TAGS] [--since-id SINCE_ID] [--debug] [--json] [--cookies-file COOKIES_FILE]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--page-size PAGE_SIZE` | 每页条数 |
| `--max-pages MAX_PAGES` | 最多读取页数 |
| `--until UNTIL` | 读取到该发布时间为止，支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS |
| `--list-type LIST_TYPE` | 社区 listType，1 为文章 |
| `--tags TAGS` | 标签 ID，多个用逗号分隔 |
| `--since-id SINCE_ID` | 遇到该文章 ID 后停止，用于增量拉取 |

### `detail`

查看帖子详情

```
jqcli community detail [-h] [--reply-page REPLY_PAGE] [--reply-pages REPLY_PAGES] [--all-replies] [--with-backtest-stats] [--debug] [--json] [--cookies-file COOKIES_FILE] post_id
```

**选项**

| 参数 | 说明 |
|---|---|
| `--reply-page REPLY_PAGE` | 讨论区起始页 |
| `--reply-pages REPLY_PAGES` | 读取讨论区页数 |
| `--all-replies` | 读取全部讨论区页 |
| `--with-backtest-stats` | 同时读取回测指标 |

### `clone-strategy`

从社区克隆策略

```
jqcli community clone-strategy [-h] [--backtest-id BACKTEST_ID] [--reply-id REPLY_ID] [--yes] [--debug] [--json] [--cookies-file COOKIES_FILE] post_id
```

**选项**

| 参数 | 说明 |
|---|---|
| `--backtest-id BACKTEST_ID` | 文章内回测 ID |
| `--reply-id REPLY_ID` | 回复中附带回测的回复 ID |
| `--yes` | 确认执行克隆 |

## `research`

研究环境文件

```
jqcli research [-h] {list,show,create,delete,rename,download,upload} ...
```

| 子命令 | 说明 |
|---|---|
| `list` | 列出文件 |
| `show` | 查看文件内容（不写入本地） |
| `create` | 创建文件 |
| `delete` | 删除文件 |
| `rename` | 重命名文件 |
| `download` | 下载文件 |
| `upload` | 上传文件 |

### `list`

列出文件

```
jqcli research list [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] [subdir ...]
```

### `show`

查看文件内容（不写入本地）

```
jqcli research show [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name
```

### `create`

创建文件

```
jqcli research create [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name [type]
```

### `delete`

删除文件

```
jqcli research delete [-h] [--permanent] [--debug] [--json] [--cookies-file COOKIES_FILE] names [names ...]
```

**选项**

| 参数 | 说明 |
|---|---|
| `--permanent` | 永久删除 |

### `rename`

重命名文件

```
jqcli research rename [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] old_name new_name
```

### `download`

下载文件

```
jqcli research download [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] name [save_dir ...]
```

### `upload`

上传文件

```
jqcli research upload [-h] [--debug] [--json] [--cookies-file COOKIES_FILE] local_path
```
