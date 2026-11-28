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
