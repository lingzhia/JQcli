# 04 四层架构

模式选择细节见 [05-dispatch.md](05-dispatch.md)；传输实现细节见 [06-transports.md](06-transports.md)。  
本页只讲**分层如何协作**，以及一次调用从上到下怎么走。

## 总览

核心思想：**mode 决策集中化**——mode 相关判断只出现在调度层（和 CLI 初始化 transport 时），编排层与实现层对 mode 一无所知。

```
┌─────────────────────────────────────────────┐
│ ① CLI  cli/                                 │
│    argparse → @output_handler → JQClient    │
└───────────────────┬─────────────────────────┘
                    │
┌───────────────────▼─────────────────────────┐
│ ② 编排  api/client.py (JQClient)            │
│    @dispatch_op / 手写调度 + 业务后处理      │
└───────────────────┬─────────────────────────┘
                    │ _dispatch(op, http_func, browser_func)
┌───────────────────▼─────────────────────────┐
│ ③ 调度  TransportDispatcher                 │
│    mode 路由 + 两个白名单 + 回测特例         │
└───────────┬─────────────────┬───────────────┘
            │                 │
            ▼                 ▼
     HttpTransport      BrowserTransport   # ④ 实现
     → transport/*      → modules/* + core/*
     → ApiClient/httpx  → Playwright
```

`api/transport/base.py` 是接口约束（Transport 抽象基类），不算独立一层。

## 各层一句话

| 层 | 职责 | 不关心 |
|----|------|--------|
| CLI | 命令行进出 | HTTP 还是浏览器 |
| 编排 | 业务是什么、成功后做什么 | mode 分支 |
| 调度 | 走哪条路、失败能否兜底 | 具体端点/DOM |
| 实现 | 把该路径做完 | 对方路径是否存在 |

## 调用链示例：`jqcli research list logs`

```
$ jqcli research list logs
  ↓
cli/__main__.py
  argparse → run_research_files(args)  [@output_handler]
  ↓
api/client.py
  JQClient.list_research_files(path="logs")
  构造 http_func()    → _ensure_http_client() → HttpTransport → ApiClient → httpx → 聚宽
  构造 browser_func() → _ensure_browser()     → BrowserTransport → Playwright → 浏览器
  _dispatch("list_research_files", http_func, browser_func)
  ↓
api/transport/dispatcher.py
  按 mode / 名单选择路径（见 05）
  ↓
ApiResult → CLI 打印 data 或 json
```

## 编排层两个典型模式

### 简单 op：`@dispatch_op`

```python
@dispatch_op("list_strategies")
def list_strategies(self, transport, /) -> ApiResult[list[StrategyInfo]]:
    return transport.list_strategies()
```

- 装饰器自动生成 `http_func` / `browser_func` 并调用 dispatcher。
- `transport` 对调用方不可见。

### 复杂 op：校验 + 调度 + 后处理

`run_backtest` 一类方法在 `JQClient` 内手写：

1. 参数与策略文件校验 → 失败直接 `ApiResult.err`
2. 构造 http/browser 闭包，走 `_dispatch_run_backtest`（见 05）
3. 找日志、下载、写 SQLite、组装 `BacktestResult`

调度只占几行，其余是业务后处理——**后处理留在编排层，不进 dispatcher**。

## 统一返回值

```python
@dataclass
class ApiResult(Generic[T]):
    success: bool
    data: T | None
    error: str | None
    metadata: dict
```

收益：CLI 不必 try/except；Agent 可可靠分支；错误文案可标准验收（`docs/test-guide.md`）。

## 不走调度的本地方法

`parse_log_trades` / `parse_log_holdings` 等纯本地解析可不调用 `_dispatch`，无网络、无认证。

## 架构原则（摘要）

1. **mode 决策集中化** — 业务代码永不分支 mode。
2. **实现层互不感知** — 可独立测、独立优化、以后加第三条腿（如新协议）只需实现基类 + 注册调度。
3. **后处理不进调度层** — dispatcher 只负责路由。
4. **ApiResult 统一契约** — 所有对外成功/失败同构。

完整约束见 [02-principles.md](02-principles.md)。
