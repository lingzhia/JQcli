# 02 设计原则与硬约束

改代码、加功能前先对照本页。与实现冲突时，以原则为准修实现，或先改原则再改代码。

## 分层职责（谁该写什么）

| 层 | 位置 | 只做 |
|----|------|------|
| CLI | `cli/` | argparse → 调 JQClient → 打印 / 退出码 |
| 编排 | `api/client.py` | 业务语义、参数校验、后处理（日志落盘、SQLite、报告） |
| 调度 | `api/transport/dispatcher.py` | mode 路由 + fallback 决策（**唯一**可写 mode 分支的地方） |
| 实现 | HttpTransport / BrowserTransport + `transport/` `modules/` | 真正发请求或操作浏览器 |

**禁止**：在 `JQClient` 或具体 Transport 里写 `if mode == "browser"` 等 mode 判断。

## 错误与返回值

- 所有对外方法返回 `ApiResult[T]`（`api/result.py`）：`success` / `data` / `error` / `metadata`。
- **不抛业务异常**，不用 try/except 包业务失败；错误统一 `ApiResult.err(...)`。
- 调用方必须先 `result.success` 再读 `result.data`。
- 不新建异常类；传输层内部异常在边界被翻译成 `ApiResult`。

## 传输与调度

- 默认 **hybrid**：HTTP 优先；是否降级浏览器只看 [05-dispatch.md](05-dispatch.md) 的名单，**不默认全量 fallback**。
- 新方法默认 **纯 HTTP**（`_ensure_http_client()` + 直调 `_http_transport`），HTTP 失败直接报错。
- 只有用户明确要求时，才把 op 注册进 `FALLBACK_WHITELIST` 或 `BROWSER_ONLY_OPERATIONS`。
- HttpTransport 与 BrowserTransport **互不感知**，各自实现 `Transport` 基类。

## 装饰器与样板

- 编排层简单 op：`@dispatch_op("op_name")`，transport 参数 positional-only。
- CLI 层：`@output_handler` 统一 client 构造、`--json`、退出码。
- 装饰器包装层：先调原版（mandatory），再可选扩展。

## 日志与状态

- 用 `self._log.info(...)` 等，**禁止业务路径 print**（CLI 输出除外）。
- 日志：`core/logger.py` 单例 → `log/jqbot_current.log` + 按日分割保留 7 天。
- **不跨会话缓存**：每次重读 `~/.jqcli/` 下状态与 cookies；`config.ini` 首次从 `core/config.ini.example` 生成。

## 账号与危险操作

- 临时切账号：`--account N`（子命令前）；`auth switch` 改默认账号，会污染后续操作，慎用。
- 危险 flag（`--use-credit`、`--browser` / `--cdp` / `--agent`）必须用户明确指示才使用。

## 扩展时的固定路径

| 要加什么 | 路径 |
|----------|------|
| HTTP 能力 | `transport/<name>.py` → `http_transport.py` 注册 → `api/client.py` `@dispatch_op` |
| 浏览器能力 | `modules/<name>/` → `browser_transport.py` 注册 → `api/client.py` `@dispatch_op` |
| CLI 子命令 | `cli/commands/<group>.py` `@output_handler` → `__main__.py` 注册 |
| 仅本地逻辑 | 可不走 `_dispatch`（如 `parse_log_*`），在 `JQClient` 直接实现 |

详见 [03-structure.md](03-structure.md)。

## 测试约定（设计层）

- 改行为前先写失败测试（red-first）；回归用例在文件内注明背景。
- 无统一 lint；质量门是「测试全绿」而非覆盖率。
- 验收命令级判据在 `docs/test-guide.md`，不在本目录重复。
