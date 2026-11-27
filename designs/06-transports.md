# 06 传输实现层

两条实现路径互不感知，各自满足 `api/transport/base.py` 的 Transport 接口。  
谁被选用由 [05-dispatch.md](05-dispatch.md) 决定，本页不写 mode 分支。

## HttpTransport（快路径）

**位置**：`api/transport/http_transport.py`  
**驱动**：`transport/*` 端点函数 + `transport/client.py` 的 `ApiClient`（httpx）

### 设计要点

- 每个方法 ≈ 一个聚宽 HTTP 接口调用 + 响应解析（JSON 或 HTML 片段）。
- 目标站：`https://www.joinquant.com`。
- 失败在边界翻译成 `ApiResult`；传输层内部可抛 `NotAuthenticatedError` / `NotFoundError` / `ApiError`（`transport/errors.py`），由编排层捕获归一。
- 默认路径：新业务先落这里，不默认接浏览器 fallback。

### ApiClient 会话引擎

| 能力 | 说明 |
|------|------|
| 会话与 Cookie | 统一 cookie jar；凭证来自 `~/.jqcli/` |
| 反检测 | 合理 UA / headers，降低被拒概率 |
| XSRF / Token | 写操作按平台要求注入 |
| Cookie 自动刷新 | 拦截 401/403 → 调用 `_cookie_refresher`（通常是 HTTP 重登）→ 重试一次 |
| 冷启动重试 | 研究环境 Jupyter 冷启动时可能先返回 HTML loading 页；在预算内按间隔重试直到 JSON 或超时 |
| 错误归一 | HTTP 状态 → 语义化异常，再进 ApiResult |

配置态（`http_cookie` / `http_token` 等）只作兼容保留，hybrid 下以内联刷新为主。

### 端点模块划分

| 文件 | 域 |
|------|----|
| `transport/auth.py` | 账号密码登录、token |
| `transport/strategy.py` | 策略 CRUD |
| `transport/backtest.py` | 回测运行 / 列表 / 详情 / 日志 / 删除 / 取消 |
| `transport/research.py` | 研究环境文件 |
| `transport/community.py` | 社区列表 / 详情 / 克隆 |

---

## BrowserTransport（能力路径）

**位置**：`api/transport/browser_transport.py`  
**驱动**：`core/`（浏览器与登录）+ `modules/`（业务操作）

### 分层

```
BrowserTransport
  → modules/<domain>/...     # 点击、填表、DOM 解析等业务步骤
  → core/playwright_manager  # 浏览器生命周期
  → core/login + captcha     # 登录与滑块
```

### core 职责

| 模块 | 职责 |
|------|------|
| `playwright_manager.py` | CDP 复用本地 Chrome（9222）或 Cookies 模式拉起浏览器 |
| `login.py` | 填表 → 登录 → 验证码主流程 |
| `captcha.py` | 滑块截图、OpenCV/ddddocr 距离、拖拽 |
| `logger.py` | 分模块日志 |
| `state.py` | `~/.jqcli/` 状态文件 |

### modules 域划分

| 目录 | 职责 |
|------|------|
| `algorithm/` | 策略生命周期、代码管理、回测 submit/poll/fetch、取消（弹窗三步）、报告、注册表 |
| `score/` | 签到、阅读、积分查询 |
| `research/` | 研究环境文件 |
| `history/` | 回测历史 SQLite（浏览器/HTTP 结果都可落盘，属于旁路持久化） |
| `parse/` | 纯本地日志解析，无浏览器 |

### 浏览器路径适用点

- 需要真实点击/滑块（签到、阅读、验证码登录）。
- HTTP 缺失或不稳定的操作（部分详情页、取消弹窗等）。
- 调试：`--debug` 截图、HAR（`--trace-network`）。

代价：慢、占资源、依赖 Chrome；因此默认不作为 hybrid 的无条件兜底（见 05）。

---

## 接口约束（base.py）

`Transport` 抽象基类列出 Http / Browser 必须对齐的方法签名，供调度层类型提示与新增功能时的对照清单。  
新增 op：先在基类补签名，再两侧按需实现——**未实现的一侧在调度上表现为「不支持」**，由 dispatcher 按 mode/名单处理。

---

## 测试关注点

| 家族 | 关注 |
|------|------|
| HTTP | OAuth/登录链、冷启动重试、XSRF、状态隔离、端点重试 |
| 浏览器 | 关键 DOM 流程、取消三步、验证码（可 mock） |
| 调度 | 见 [05-dispatch.md](05-dispatch.md) |

实现层测试不要求双路径对称全覆盖；未实现路径应有明确「不支持」行为可测。
