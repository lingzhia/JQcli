# 05 模式调度（唯一权威）

> **本文是项目模式选择（HTTP vs 浏览器、调度白名单）实现细节的唯一权威来源。**  
> `SKILL.md` / `skills/*.md` 不承载这些细节。其他设计文档只引用本页，不复述名单内容。

对应实现：`api/transport/dispatcher.py`（`TransportDispatcher`）。

## 模式一览

| mode | 触发 | 行为 |
|------|------|------|
| **hybrid（默认）** | 不传 flag | HTTP 优先；失败后按 `FALLBACK_WHITELIST` 决定是否浏览器兜底 |
| `http` | `--http` | 只走 HTTP，失败直接报错，不降级 |
| `browser` | `--browser` / `--cdp` / `--agent` | 只走浏览器（启动方式不同，调度层同属 browser） |

浏览器模式内部有两种实现，**语义不能混**：

| 子模式 | flag | 窗口 | 结束后 | 定位 |
|--------|------|------|--------|------|
| **Agent（默认）** | `--browser` / `--agent` / 不传 flag 时的浏览器兜底 | 无头 | **自动关闭** | 常规入口：Playwright 内置 Chromium，独立 context，用完即走 |
| **CDP（开发模式）** | `--cdp` | **可见** | **保留浏览器** | 开发调试：可接管本地 9222 上的 Chrome（含手动登录的会话），人工干预 |

**程序与系统 Google Chrome 解耦**：默认路径只用 `playwright install chromium` 装的内置
Chromium；内置缺失时直接报错并给出安装指引，不再静默回退 `channel="chrome"`——否则
「机器上装没装 Chrome」会变成隐藏的运行差异，本地与 CI 跑出两套行为。需要复现真实
Chrome 指纹时，设 `JQCLI_PLAYWRIGHT_CHANNEL=chrome` 显式指定，属于开发者主动选择。

CDP 的「保留」不看浏览器是谁拉起的：接管已开的 Chrome 当然留着，自己 `subprocess.Popen`
起来的那个同样留着——用户要能回看它操作了哪些页面。9222 端口被占着是正常状态，
下次命令直接接管复用登录态。Agent 走 `init_browser_cookie_mode`，`launch_persistent_context`
创建的 context 由 Playwright 托管，退出时必须 `close()`。

CLI / Python 均可强制指定；危险 flag 需用户明确指示（见 [02-principles.md](02-principles.md)）。

## 路由决策

收到 `_dispatch(op, http_func, browser_func)` 后：

1. **先查** `BROWSER_ONLY_OPERATIONS`：命中则**任何 mode** 都跳过 HTTP，直接 `browser_func()`。
2. 再按 `self._mode`：
   - **`browser`**：直接 `browser_func()`。
   - **`http`**：只 `http_func()`，失败/不支持 → 返回错误。
   - **`hybrid`**：`http_func()`；成功则返回；失败或 HTTP 不支持该功能 → 查 `FALLBACK_WHITELIST`，在名单内则 `browser_func()`，否则返回错误。

### 模式映射表

| mode | op ∈ BROWSER_ONLY | HTTP 成功 | HTTP 失败 | HTTP 不支持 |
|------|-------------------|----------|----------|------------|
| hybrid | 直接浏览器 | 返回 HTTP 结果 | 在 FALLBACK 则浏览器，否则错误 | 同左 |
| http | 直接浏览器 | 返回 HTTP 结果 | 返回错误 | 返回错误 |
| browser | 直接浏览器 | （不调用） | （不调用） | 直接浏览器 |

## 两个名单

语义互补，**不要合并成一个**：

```python
class TransportDispatcher:
    # ① hybrid 下 HTTP 失败允许 fallback 浏览器
    FALLBACK_WHITELIST: set[str] = {
        "update_auth",             # 登录/cookie：HTTP 可能被验证码拦，浏览器滑块可兜底
        "get_backtest_trades",
        "get_backtest_positions",
        "run_score_task",          # 积分：HTTP 全流程已实现，限频/风控时降级浏览器
    }

    # ② HTTP 不该尝试 / 无意义，任何 mode 强制浏览器
    BROWSER_ONLY_OPERATIONS: set[str] = set()   # 2026-11-28 起为空
```

| 名单 | 触发时机 | 行为 | 典型场景 |
|------|---------|------|---------|
| `BROWSER_ONLY_OPERATIONS` | 路由前 | 跳过 HTTP | 当前无（`run_score_task` 已改为 HTTP 优先） |
| `FALLBACK_WHITELIST` | HTTP 失败后（仅 hybrid） | 降级浏览器 | cookie 更新、边界失败的交易/持仓、积分任务风控 |

**为什么默认不全量 fallback**：浏览器慢且重；名单让 fallback 可控、可审计、可测试。

### 无浏览器化现状（2026-11-28）

除显式 `--browser` / `--cdp` 外，**全部 op 都有纯 HTTP 实现**，浏览器只剩开发期探测手段：

| 曾经的浏览器独占点 | 现在的 HTTP 实现 |
|---|---|
| 登录滑块（`105` 风控） | 取图 → `point` 负偏移还原背景 → `hqImg` 44×44 区域在还原图上做 `matchTemplate`（背景保留拼图原图内容，不挖空）→ `axisX = 匹配x - 6` → `/common/verifyCode/validate` 得 token → `doLoginByText` 带 `valideCode` 重放 |
| 签到 / 阅读领奖 | 访问积分页建上下文 → `getTaskInfo` 判断 `login`/`post_view` 状态 → `getToken` + appSecret（token 三段重排取 md5）→ `receiveCredits`，需验证码时内联求解 |
| 积分数字展示 | `getUserInfo` 的 `amount` / `totalAmount` |

实现集中在 `core/slider.py`（滑块）与 `api/transport/http_transport.py`（`login_with_password` 的 105 分支、`run_score_task`）。
残留的自然风险是服务端风控（限频、行为指纹），靠 `FALLBACK_WHITELIST` 的浏览器兜底处理，而非硬编码浏览器路径。

#### 签到协议（2026-11-28 浏览器实测，非推测）

用 Playwright 真实点击「签到」→ 拖动滑块 → 抓到的完整请求：

```
POST /common/verifyCode/captchar          （取图）
POST /common/verifyCode/validate  axisX=236
  → {"result":true,"token":"b007d3400b1a85d13400229dc23a97de","action":"normal"}
POST /credits/task/receiveCredits
  appKey=f1e1a6777749718b62e3bd2e229d8cc6304397aab17f5219fc292cc7ddf79059
  appSecret=e9b1e748a841baa91c1b837aa527dc05
  ruleKey=login
  valideCode=b007d3400b1a85d13400229dc23a97de
  → {"data":[],"status":"0","code":"00000","msg":""}
```

三个必须知道的细节：

1. **字段名是 `appKey`，不是 `token`**。发错字段名时服务端不报参数错误，而是返回
   `20000 "Are You Ok!"`（风控话术），极难排查。
2. `appSecret = md5(token[r:] + token[n:r] + token[:n])`，其中 `n = L - ⌊2L/3⌋`、
   `r = L - ⌊L/3⌋`。已用真实请求逐字节核对通过。
3. **`taskList.login` 只在签到成功后才出现**；未签到时该键完全缺失。因此「查不到 login」
   必须视为「未签到」，不能视为「已完成」（早期实现据此谎报"签到已完成"）。
   重复签到返回 `{"code":"20000","msg":"今日已签到!"}`，属业务结果而非失败。

#### 阅读积分协议（2026-11-28 浏览器实测）

点「浏览社区文章 → 去看看」**只打开社区列表页，不产生任何任务状态**——这也是早期实现
"浏览完仍领不到积分"的原因。真正生效的是打开一篇文章的详情页：

```
GET  /community/post/listV2?limit=20&page=1&cate=3&type=isNew   → data.list[].postId
GET  /view/community/detail/<postId>
POST /community/post/postView
     appKey=<getToken 返回的 token>&appSecret=<三段重排 md5>&postId=<postId>
  → {"code":"00000"}
```

上报成功后 `getTaskInfo` 才出现 `post_view:{"status":0,"expireInfo":{"date":"...","count":"1"}}`
（已完成、待领取），卡片按钮变为「立即领取」。领取走与签到相同的接口：
`receiveCredits {appKey, appSecret, ruleKey:"post_view", valideCode}`。

实现要点：**上报失败就不要发领取请求**——那必然被拒，还平白多一条可疑流量。

#### 端到端实测（2026-11-29 新任务日，账号 139****8520）

任务重置后 `taskList` 里 `login`/`post_view` 两键均缺失，跑一次 `jqcli --account 0 score`：

```
07:57:00 [Dispatcher] run_score_task，尝试 HTTP
07:57:20 [Dispatcher] run_score_task，HTTP 成功

  签到: 已完成
  阅读: 已完成
  本次获得积分: +2
  当前总积分: 84
```

全程 20 秒、零浏览器。服务端真实状态核对：`{"post_view":{"status":1}, ..., "login":{"status":1}}`，
积分 72/82 → 74/84。随后立即重跑一次：11 秒、`+0`、状态不变（幂等，不重复领取）。

### 修改名单

```python
TransportDispatcher.FALLBACK_WHITELIST.add("xxx")
TransportDispatcher.BROWSER_ONLY_OPERATIONS.add("yyy")
```

改名单必须：说明入选理由 → 补 dispatcher 决策测试 → 不在业务代码里写 mode 分支。

## 不参与调度的本地方法

`parse_log_trades` / `parse_log_holdings` 等纯本地解析不调用 `_dispatch`。

## 特殊调度：回测

回测是混合操作（HTTP 提交流 + 后续日志/报告），**禁止**「HTTP 失败再整段 fallback 浏览器」的普通 hybrid 语义，使用专用 `dispatch_run_backtest`：

- `mode == browser` → 只走浏览器实现。
- `http` / `hybrid` → 只走 HTTP；失败或不支持 → 返回错误/空，**不回退**。

设计原因：避免「HTTP 提交成功但后处理失败时又整段用浏览器重跑」造成重复回测或状态不一致。

## 默认策略（新代码）

1. 新 op **默认纯 HTTP**，失败报错。
2. 不自动加入任何名单。
3. 仅当出现「HTTP 结构性做不到」或「HTTP 偶发失败且浏览器可验证兜底」时，再评估进哪个名单。
4. 回测类混合流程优先专用调度函数，而不是塞进普通 fallback。

## 与测试的关系

dispatcher 家族测试覆盖：hybrid 命中/未命中名单、http 不降级、browser-only 跳过 HTTP、回测专用路径不 fallback。改名单或路由分支必须先改/加测试。
