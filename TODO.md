# TODO

## ~~Bug: cookies 文件无限累积 OAuth state → 请求头撑爆 nginx 回 400~~ 已修复 2026-11-24

**现象**：回测跑完拉不到日志，报「策略不存在 / 自动创建策略失败 / 日志未找到」，底层一律 `HTTP 400`。
`jqcli strategies list`、`jqcli research list` 也全 400，看起来像聚宽接口坏了。

**真实根因**：`~/.jqcli/joinquant_cookies_account_1.json` 堆了 447 条 cookie，其中 437 条是
`user-<uid>-oauth-state-<random>`——OAuth 授权链的一次性 state，名字每次都不同。
Cookie 请求头涨到 216,335 字节，Tengine/nginx 直接回 `400 Request Header Or Cookie Too Large`。
合并逻辑按 `(name, domain)` 去重，对"每次换名"的这类 cookie 完全无效，所以只增不减。

**修复**（commit 42ca607）：新增 `is_ephemeral_cookie` / `filter_persistable_cookies`，在四处路径
统一剔除 `oauth-state`——浏览器加载（[_load_cookies](core/playwright_manager.py)）、浏览器保存
（[save_cookies](core/playwright_manager.py)）、OAuth 回写（[on_change](api/client.py)）、
HTTP 请求头构造（[api/client.py](api/client.py)）。历史污染文件在读取时即被过滤。

**验证**：447 条 → 10 条，header 216KB → 752 字节；模拟连续 5 轮 OAuth，文件稳定 10 条不增长；
清理后 `jqcli research list logs` 正常返回 612 个文件。

**用户原话**：「你检查下jqcli的代码吧，这个问题需要修复」

## Bug: order_value 不传价 → 静默下 0 股（暂不修，等实际遇到再说）

**记录时间**：2026-07-16
**触发**：删 `_resolve_actual_price` 的 `_get_price` (get_current_tick) 兜底后

**现象**：
- `order_value(s, 500, 10.5)` 显式价 → 500/10.5=47 股，正常 ✓
- `order_value(s, 500, style=LimitOrderStyle(10.5))` 显式 style → OK ✓
- `order_value(s, 500)` **不传价** → `actual_price=0` → `amount = int(500/0)` 保护为 0 → `qmt_buy(s, 0, 0)` 静默下 **0 股**

**修复方案候选**（待定）：
- A. push_order 加 warn 日志 + early return，不下 0 股
- B. 维持现状，等用户反馈再处理

**约束**：jqtool 不查价是用户决定，元→股换算本身需要价格输入。

**决策**：暂不修，待策略实际遇到 0 股问题后再回头处理。

## ~~Bug: 长周期回测 timestamps 被截断~~ 已修复 2026-07-05

**原现象**：2020-01-01 ~ 2026-06-30 回测，summary.json 的 `end_time` 显示 `2024-02-20`。
**真实根因**：timestamps 来自 benchmark.time 首尾时间戳，聚宽 /algorithm/backtest/result API
对长周期截断 benchmark 时间序列（约 4 年上限）。原 TODO 写的 dateRange 分析是错误的
（stats API 返回结构里根本没有 dateRange 字段）。
**修复**：将命令行 --start/--end 从 _submit_poll_fetch 透传到 get_backtest_result 直接用作 timestamps。

## [待验证] 冷启动重试：真实环境端到端测试

**时间**：2026-07-06（明早验证）
**背景**：聚宽 Jupyter 长时间不用会关闭内核，冷启动期间首次请求返回 200 + HTML
（loading 页，body 不含"用户登录"）。修复前：request() 直接抛 "服务端返回了无效 JSON"，
dispatcher 不在 FALLBACK_WHITELIST 中 → 直接报错，用户体感是"莫名其妙 401/网络错误"。

**修复**（[transport/client.py:625](transport/client.py:625)）：request() 加冷启动重试循环，
按 `self._retry_waits`（默认 (3.0,) * 10 = 30s 总等待）持续重试，直到 JSON 解析成功或预算耗尽。

**已完成**：
- 5 个 unit test 覆盖（[tests/test_cold_start_retry.py](tests/test_cold_start_retry.py)）
- 端到端 mock 验证：2 次 HTML + 1 次 JSON → 自动重试到成功
- 107 个 unit test 全过
- account1（纯 HTTP 模式）3 次跑通，但 Jupyter 内核当时是热的

**待验证**（明天）：
1. 等 JupyterHub 内核自动关闭（聚宽那边控制，时长不固定，可能要几小时到几天）
2. 切换到 account1（HTTP-only）跑 `jqcli research list logs`
3. 观察是否触发"响应非 JSON，疑似冷启动 loading 页"日志（[`transport/client.py:672`](transport/client.py:672)）
4. 看是否在 30s 预算内自动恢复
5. 如果 30s 内不恢复 → 进一步扩大重试预算（考虑拉到 60s）
6. 验证通过后正式 commit + 更新父项目 submodule 指针

**当前 git 状态**：未 commit，2 个文件待提交：
- `transport/client.py`（request() 冷启动重试逻辑）
- `tests/test_cold_start_retry.py`（5 个新测试）

**注意**：明天测试时不能用浏览器模式（agent.md 禁忌），只能用 HTTP 模式。
