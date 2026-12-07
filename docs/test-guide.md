# JQCLI 命令测试指南

## 测试环境准备

确保以下条件满足：
- 已安装 jqcli（`pip install -e .`）
- 已配置账号（`~/.jqcli/config.ini`）
- 已登录（`jqcli auth status` 显示已认证）

上面的配置与登录可以用一条 `jqcli setup` 完成，见下节。

---

# 初始化命令

## setup（只读体检）

**功能**：不改任何配置，只检查环境、依赖、Chromium、账号、登录态与接口连通性

**测试命令**：
```bash
jqcli setup --check
jqcli setup --check --json
```

**测试成功标准**：
- 文本模式逐项打勾，末尾一句「初始化完成，可以开始使用。」
- 自检项包含 `query_score`、`strategies_list`、`research_list` 三项
- `--json` 输出 `{ready, code, interactive, account, steps, checks, warnings, next}`
- 环境就绪时返回 0

**异常场景**：
```bash
JQCLI_HOME=/tmp/空目录 jqcli setup --check --json
```
- 返回 1，`code` 为 `CONFIG_INVALID`

---

## setup（非交互配齐）

**功能**：用参数一次写入账号并登录，全程不提问

**测试命令**：
```bash
printf '%s\n' '你的密码' | jqcli setup --yes --json \
  -u 13800000000 --account-name 测试号 --password-stdin
```

**测试成功标准**：
- 不出现任何提问，进程不会卡住
- 账号写入 `~/.jqcli/config.ini` 的 `[account_N]`，文件权限 600
- 登录成功时继续跑自检；返回 0，`ready: true`
- 密码不出现在标准输出与 `--json` 里

**异常场景**：
- 无参数且 stdin 非终端：返回 1，`code` 为 `NEED_CREDENTIALS`，不生成空配置
- 密码错误：返回 1，`code` 为 `AUTH_FAILED`
- 需要验证码且无浏览器：返回 1，`code` 为 `NEED_CAPTCHA`
- `--accounts-file` 指向不存在的文件：返回 1，`code` 为 `CONFIG_INVALID`

---

## setup（交互引导）

**功能**：人类用户在终端里逐步回答，完成配置、登录与自检

**测试命令**：
```bash
jqcli setup
```

**测试成功标准**：
- 依次询问手机号、账号名称、密码（密码不回显）
- 完成后打印每步结果与自检项，返回 0

---


# 研究环境命令

## research list

**功能**：列出研究环境指定目录下的文件和文件夹

**测试命令**：
```bash
jqcli research list
jqcli research list logs
```

**测试成功标准**：
- 输出文件列表，每行一个文件，格式为 `[类型] 文件名`
- 返回 0（无报错）

**冷启动场景（需自然触发，无法主动构造）**：
研究环境（JupyterHub 单用户 server）长时间不用会被回收。首次调用时会自动
触发启动，客户端按 15 / 30 / 45 秒（共 3 次）等待重试：

- 启动期间进度输出形如 `研究环境启动中（list_research_files），第 1/3 次重试，等待 15 秒`
- 观察到研究环境可达后自动继续，最终输出文件列表并返回 0
- 日志中 `login_with_password` 出现次数应为 **0**（冷启动不是登录问题，不该重登）
- 超过 90 秒仍未就绪才报失败，文案为 `等研究环境就绪超时（已重试 3 次，累计等待 90 秒）`

> 验证方法：让研究环境空闲到被回收后再跑（通常需数小时，无法用命令主动关闭）。
> 日常回归只能确认热启动路径不受影响。

---

## research show

**功能**：查看研究环境中单个文件的内容，直接输出到终端，不写入本地

**测试命令**：
```bash
jqcli research show README.md
```

**测试成功标准**：
- 终端直接输出文件的完整内容
- 返回 0（无报错）

---

## research create

**功能**：在研究环境中创建一个新的空文件

**测试命令**：
```bash
jqcli research create test_create.txt
```

**测试成功标准**：
- 输出类似 `文件创建成功: test_create.txt`
- 用 `jqcli research list` 能看到该文件

---

## research rename

**功能**：重命名研究环境中的文件

**测试命令**：
```bash
jqcli research rename test_create.txt test_renamed.txt
```

**测试成功标准**：
- 输出类似 `重命名完成: test_create.txt -> test_renamed.txt`
- 用 `jqcli research list` 能看到新名字，旧名字消失

---

## research upload

**功能**：将本地文件上传到研究环境

**测试命令**：
```bash
echo "test content" > /tmp/test_upload.txt
jqcli research upload /tmp/test_upload.txt
```

**测试成功标准**：
- 输出类似 `文件上传成功: test_upload.txt`
- 用 `jqcli research show test_upload.txt` 内容为 `test content`

---

## research download

**功能**：将研究环境中的文件下载到本地指定目录

**测试命令**：
```bash
jqcli research download test_renamed.txt /tmp/
```

**测试成功标准**：
- 输出类似 `文件已下载: /tmp/test_renamed.txt`
- 本地文件存在且内容与研究环境一致

---

## research delete

**功能**：删除研究环境中的文件（默认移入回收站）

**测试命令**：
```bash
jqcli research delete test_renamed.txt
```

**测试成功标准**：
- 输出类似 `删除完成: 1 个文件已删除`
- 用 `jqcli research list` 该文件不再出现

---

# 策略管理命令

## strategies list

**功能**：列出聚宽平台上所有已创建的策略

**测试命令**：
```bash
jqcli strategies list
```

**测试成功标准**：
- 输出策略列表，每行一个策略，格式为 `策略名 | 修改时间`
- 返回 0（无报错）

---

## strategies create

**功能**：在聚宽平台上创建一个新策略

**测试命令**：
```bash
jqcli strategies create test_strategy
```

**测试成功标准**：
- 输出类似 `策略创建成功: test_strategy`
- 用 `jqcli strategies list` 能看到该策略

---

## strategies show

**功能**：直接在终端打印聚宽平台上的策略代码，不写入本地文件

**测试命令**：
```bash
jqcli strategies show test_strategy
```

**测试成功标准**：
- 终端直接输出策略代码内容
- 返回 0（无报错）

---

## strategies code

**功能**：将聚宽平台上的策略代码下载到本地文件

**测试命令**：
```bash
jqcli strategies code test_strategy /tmp/test_strategy.py
```

**测试成功标准**：
- 输出类似 `策略代码已保存: /tmp/test_strategy.py`
- 本地文件存在且内容不为空

---

## strategies replace

**功能**：用本地文件替换聚宽平台上的策略代码

**测试命令**：
```bash
jqcli strategies replace test_strategy /tmp/test_strategy.py
```

**测试成功标准**：
- 输出类似 `策略代码替换成功: test_strategy`
- 用 `jqcli strategies show test_strategy` 验证内容一致

---

## strategies rename

**功能**：重命名聚宽平台上的策略

**测试命令**：
```bash
jqcli strategies rename test_strategy test_renamed
```

**测试成功标准**：
- 输出类似 `策略重命名成功: test_strategy -> test_renamed`
- 用 `jqcli strategies list` 能看到新名字，旧名字消失

---

## strategies run

**功能**：运行聚宽平台上已有策略的回测（不上传代码）

**测试命令**：
```bash
jqcli strategies run test_renamed --start 2026-01-01 --end 2026-01-10
```

**测试成功标准**：
- 输出回测完成信息，包含：`backtest_id`、`状态`、`日期范围`、`策略收益`、`年化收益`、`最大回撤`
- 返回 0（无报错）

---

## strategies delete

**功能**：删除聚宽平台上的策略

**测试命令**：
```bash
jqcli strategies delete test_renamed
```

**测试成功标准**：
- 输出类似 `策略删除成功: test_renamed`
- 用 `jqcli strategies list` 该策略不再出现

---

# 策略回测历史命令

> 以下命令需要先有回测记录，可用 `jqcli backtest` 或 `jqcli strategies run` 生成。

## strategies history

**功能**：按策略列出回测记录（必填 `--strategy <名称>`）

**测试命令**：
```bash
jqcli strategies history --strategy <策略名>
```

**测试成功标准**：
- 输出该策略的回测记录列表，每行包含：回测ID、策略名、状态、时间段、收益
- 返回 0（无报错）

---

## strategies history ls

**功能**：按条件筛选回测记录

**测试命令**：
```bash
jqcli strategies history ls --strategy <策略名> --status done
```

**测试成功标准**：
- 输出筛选后的记录列表
- 返回 0（无报错）

---

## strategies history stats

**功能**：查看回测统计指标

**测试命令**：
```bash
jqcli strategies history stats <回测ID>
```

**测试成功标准**：
- 输出年化收益、最大回撤、夏普比率等指标
- 返回 0（无报错）

---

## strategies history log

**功能**：查看回测日志

**测试命令**：
```bash
jqcli strategies history log <回测ID>
```

**测试成功标准**：
- 输出回测运行日志内容
- 返回 0（无报错）

---

## strategies history detail

**功能**：查看回测详情（含源码）

**测试命令**：
```bash
jqcli strategies history detail <回测ID>
```

**测试成功标准**：
- 输出回测配置、源码、结果等完整信息
- 返回 0（无报错）

---

## strategies history delete

**功能**：删除回测记录

**测试命令**：
```bash
jqcli strategies history delete <回测ID>
```

**测试成功标准**：
- 输出删除成功
- `jqcli strategies history --strategy <名称>` 该记录消失
- 返回 0（无报错）

---

## strategies cancel

**功能**：取消正在运行的回测（HTTP 模式默认，0.9s 完成；浏览器模式走 BacktestCanceller 三步流程）

**测试命令**：
```bash
# 1. 触发新回测（先要有 running 状态的回测）
jqcli strategies run <名称> --start YYYY-MM-DD --end YYYY-MM-DD --frequency minute

# 2. 拿 backtest_id（从 jqcli strategies history 看 status=running 的）
jqcli strategies history --strategy <名称>

# 3. 立即取消
jqcli strategies cancel <回测ID>
```

**测试成功标准**：
- 输出 `✅ 回测已取消: <回测ID前12字符>...`
- 返回 0
- 耗时 < 2s（HTTP 模式 0.9s）
- jqcli strategies history --strategy <名称> 该记录 30-60s 后变 status=cancelled

**边界 case**：
- 取消已 cancelled 的回测 → 返回错误"不在运行中"（HTTP 模式或浏览器模式均如此）
- 浏览器模式 `jqcli --browser strategies cancel <id>` 走 BacktestCanceller（点击 + 弹窗 + 状态轮询），3-5s 完成

**实现细节**：
- HTTP 模式：[`transport/backtest.py:486`](transport/backtest.py) `cancel_backtest_via_http`（先 GET detail 拿 `window.tokenData.value`，再 POST `/algorithm/index/cancel`）
- 浏览器模式：[`modules/algorithm/backtest_canceller.py`](modules/algorithm/backtest_canceller.py) `BacktestCanceller.cancel`（三步流程）
- 测试覆盖：[`tests/test_http_cancel_backtest.py`](tests/test_http_cancel_backtest.py)（5 个用例）+ [`tests/test_cancel_backtest_dispatcher.py`](tests/test_cancel_backtest_dispatcher.py)（3 个用例）+ [`tests/test_backtest_reader_cancelled.py`](tests/test_backtest_reader_cancelled.py)（4 个用例，含回归）

---

## strategies history trades

**功能**：查看回测每笔交易（日期/代码/方向/价格/数量）

**测试命令**：
```bash
jqcli strategies history trades <回测ID>
```

**测试成功标准**：
- 输出交易记录列表
- 返回 0（无报错）
- ⚠️ HTTP 接口可能截断数据（只返回部分交易日），完整数据见策略日志

---

## strategies history positions

**功能**：查看回测每日持仓快照（日期/股票/市值）

**测试命令**：
```bash
jqcli strategies history positions <回测ID>
```

**测试成功标准**：
- 输出每日持仓列表
- 返回 0（无报错）
- ⚠️ HTTP 接口可能截断数据，完整数据见策略日志

---

## strategies result

**功能**：查看回测结果详情（汇总指标）

**测试命令**：
```bash
jqcli strategies result <回测ID>
```

**测试成功标准**：
- 输出策略收益、年化收益、最大回撤等汇总指标
- 返回 0（无报错）

---

## strategies error

**功能**：查看失败回测的错误日志

**测试命令**：
```bash
jqcli strategies error <失败的回测ID>
```

**测试成功标准**：
- 输出错误信息和堆栈
- 返回 0（无报错）

---

# 回测命令

## backtest / backtest run（一键回测）

**功能**：自动创建策略、上传本地代码、运行回测，回测结果和日志保存到策略文件所在目录的 `result_jq/` 子目录。`backtest` 和 `backtest run` 功能完全相同，两种写法均可。

**测试命令**：
```bash
jqcli backtest /path/to/strategy.py --start 2026-01-01 --end 2026-01-10
jqcli backtest run /path/to/strategy.py --start 2026-01-01 --end 2026-01-10
```

**测试成功标准**：
- 输出回测完成信息，包含：`backtest_id`、`状态`、`日期范围`、`策略收益`、`年化收益`、`最大回撤`
- 策略文件所在目录生成 `result_jq/` 目录，包含回测结果和日志文件
- 返回 0（无报错）

---

## backtest history

**功能**：列出本地回测历史记录

**测试命令**：
```bash
jqcli backtest history
```

**测试成功标准**：
- 输出回测记录列表，每行包含：`回测ID`、`策略名`、`状态`、`时间段`、`收益`
- 返回 0（无报错）

---

## backtest all

**功能**：查询聚宽平台账号下最近 10 条回测记录（不是本地 SQLite 落盘的，是平台完整数据）

**测试命令**：
```bash
jqcli backtest all                  # HTTP 模式 (default), 最近 10 条
jqcli --http backtest all           # 强制 HTTP
jqcli --browser backtest all        # 浏览器模式 (抓 backtest/all 页面)
```

**测试成功标准**：
- 标题显示「聚宽平台最近 10 条回测 (完成 N 条)」
- 每行包含：`#`、`策略名`、`创建时间`、`时间范围`、`资金`、`状态`、`收益`、`回撤`
- 返回 0（无报错）
- 默认走 HTTP 模式（hybrid 也走 HTTP，HTTP 失败不 fallback 浏览器）
- `--browser` 模式也支持：浏览器抓 backtest/all 页面 HTML 解析（同样拿 10 条）
- 当前固定抓首页 10 条（聚宽 backtest/all 翻页机制待研究，已移除 --max-pages）

**两种实现方式**：
- **HTTP 模式 (default/--http)**：调 `/algorithm/backtest/items` + `/statsList` 端点，速度快
- **浏览器模式 (--browser)**：抓 https://www.joinquant.com/algorithm/backtest/all 页面 HTML 解析

**HTTP 实现细节**（三阶段请求）：
1. `GET /algorithm/backtest/all` → 解析 `window.tokenData.value` 拿 token
2. `GET /algorithm/backtest/items?page=1&limit=10&token=...` → 基础列表
3. `POST /algorithm/backtest/statsList?backtestIds=...,...&ajax=1` → 每条详细指标
4. 合并 items + statsList → 18 列 dict

> ⚠️ 注意: `backtestIds` 必须在 URL query 里（`params`），放 body 会 400

**字段说明**：
| 字段 | 来源 | 说明 |
|------|------|------|
| 策略名 | items.name | 聚宽策略名 |
| 创建时间 | items.addTime | `YYYY-MM-DD HH:MM:SS` |
| 时间范围 | items.startTime + endTime | `YYYY-MM-DD ~ YYYY-MM-DD` |
| 资金 | items.baseCapital | 整数（元） |
| 状态 | items.statusText | 完成 / 失败 / 运行中 / 已取消 / 未开始 |
| 收益 | statsList.stat.algorithm_return × 100 | 带正负号的百分数 |
| 回撤 | statsList.stat.max_drawdown × 100 | 百分数 |

**常见错误**：
- HTTP 400：通常是 cookie 过期或 token 失效，重新 `jqcli auth login` 即可
- "list_all_backtests 已迁移..."：用 `--browser` 模式但代码异常（不应出现，已修复）

---

## backtest parse

**功能**：解析本地回测日志文件，提取 [交易] 和 [盘后] 两类数据，分别写入 `<file>.trades.json` / `<file>.holdings.json`

**测试命令**：
```bash
jqcli backtest parse <日志文件>
```

**测试成功标准**：
- 同目录下生成 `<file>.trades.json` 和 `<file>.holdings.json`
- 命令行输出 `已写入 ... (N 条)`，N 等于 JSON 中的记录数
- 返回 0（无报错）

---

## backtest parse trades

**功能**：仅解析日志中的 [交易] 记录（不解析 [盘后]）

**测试命令**：
```bash
jqcli backtest parse trades <日志文件>
```

**测试成功标准**：
- 同目录下生成 `<file>.trades.json`
- 返回 0（无报错）

---

## backtest parse holdings

**功能**：仅解析日志中的 [盘后] 持仓记录（不解析 [交易]）

**测试命令**：
```bash
jqcli backtest parse holdings <日志文件>
```

**测试成功标准**：
- 同目录下生成 `<file>.holdings.json`
- 返回 0（无报错）

---

# 社区命令

## community latest

**功能**：列出聚宽社区最新帖子

**测试命令**：
```bash
jqcli community latest
```

**测试成功标准**：
- 输出帖子列表，每行包含：帖子ID、标题、作者、发布时间
- 返回 0（无报错）

---

## community detail

**功能**：查看帖子详情（正文、回复）

**测试命令**：
```bash
jqcli community detail <帖子ID>
```

**测试成功标准**：
- 输出帖子标题、正文内容
- 返回 0（无报错）

---

## community clone-strategy

**功能**：从社区帖子中克隆策略代码

**测试命令**：
```bash
jqcli community clone-strategy <帖子ID>
```

**测试成功标准**：
- 输出克隆的策略代码或提示选择回测/回复
- 返回 0（无报错）

---

# 积分与账户命令

## score

**功能**：执行聚宽积分任务（签到 + 阅读文章领取积分）

**测试命令**：
```bash
jqcli score
```

**测试成功标准**：
- 输出签到结果和阅读文章结果，包含领取积分数量
- 输出当前总积分
- 返回 0（无报错）
- 注意：每天只能执行一次，重复执行应提示已领取

---

## query

**功能**：查询当前总积分与账户状态

**测试命令**：
```bash
jqcli query
```

**测试成功标准**：
- 输出当前积分总数
- 返回 0（无报错）

---

# 认证管理命令

> 注意：auth 命令会修改本地配置，测试完需清理（删除测试账号、恢复原账号切换）。

## auth status

**功能**：检查当前认证状态（cookie 是否有效）

**测试命令**：
```bash
jqcli auth status
```

**测试成功标准**：
- 输出当前账号名和认证状态（有效/失效）
- 返回 0（无报错）

---

## auth list

**功能**：列出所有已配置账号

**测试命令**：
```bash
jqcli auth list
```

**测试成功标准**：
- 输出账号列表，每行显示索引、名称、用户名
- 返回 0（无报错）

---

## auth login

**功能**：强制重新登录，更新 cookie 和登录状态

**测试命令**：
```bash
jqcli auth login
```

**测试成功标准**：
- 输出 `登录成功`，包含账号名和状态
- 返回 0（无报错）

---

## auth update

**功能**：检查登录态+手机号，失效则自动登录

**测试命令**：
```bash
jqcli auth update
```

**测试成功标准**：
- 输出登录成功或已登录状态
- 返回 0（无报错）

---

## auth add

**功能**：添加新账号

**测试命令**：
```bash
jqcli auth add -n test_user -u test@example.com -p test123
```

**测试成功标准**：
- 输出添加成功提示
- `jqcli auth list` 能看到新账号

---

## auth rename

**功能**：重命名已有账号

**测试命令**：
```bash
jqcli auth rename <索引> -n test_renamed
```

**测试成功标准**：
- 输出重命名成功
- `jqcli auth list` 显示新名称

---

## auth switch

**功能**：切换当前活跃账号

**测试命令**：
```bash
jqcli auth switch <索引>
```

**测试成功标准**：
- 输出切换成功
- `jqcli auth status` 显示新账号

---

## auth delete

**功能**：删除账号

**测试命令**：
```bash
jqcli auth delete <索引>
```

**测试成功标准**：
- 输出删除成功
- `jqcli auth list` 该账号消失

---

## auth logout

**功能**：清除当前账号的登录态缓存（cookie）

**测试命令**：
```bash
jqcli auth logout
```

**测试成功标准**：
- 输出清除成功
- `jqcli auth status` 显示未认证

---

# 异常场景测试

## research list 不存在的目录

**测试命令**：
```bash
jqcli research list not_exist_dir
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `资源不存在` 或 `404`
- **应立即返回（秒级），不重试**：404 是确定性结果，重复请求只会白等

---

## research rename 不存在的文件

**测试命令**：
```bash
jqcli research rename not_exist.txt new.txt
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `资源不存在` 或 `404`

---

## research delete 不存在的文件

**测试命令**：
```bash
jqcli research delete not_exist.txt
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `资源不存在` 或 `404`

---

## strategies rename 不存在的策略

**测试命令**：
```bash
jqcli strategies rename not_exist_strategy new_name
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `未找到策略`

---

## strategies delete 不存在的策略

**测试命令**：
```bash
jqcli strategies delete not_exist_strategy
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `未找到策略`

---

## strategies run 不存在的策略

**测试命令**：
```bash
jqcli strategies run not_exist_strategy --start 2026-01-01 --end 2026-01-10
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `未找到策略`

---

## backtest 运行有错误的策略

**测试命令**：先创建一个有语法错误的策略文件，然后运行回测
```bash
echo "import not_exist_module" > /tmp/bad_strategy.py
jqcli backtest /tmp/bad_strategy.py --start 2026-01-01 --end 2026-01-10
```

**测试成功标准**：
- 返回非 0（报错）
- 输出包含 `失败` 或 `错误` 或 `error`
