"""
TransportDispatcher - 运输层调度器

根据 mode 决定走 HTTP 还是浏览器。
所有 fallback 决策集中在这一处。
"""

from typing import Literal, Callable, Any

from api.result import ApiResult


#: 运行模式
#  - hybrid:   HTTP优先，失败fallback浏览器
#  - http:     纯HTTP，失败返回错误
#  - browser:  纯浏览器
Mode = Literal["hybrid", "http", "browser"]


class TransportDispatcher:
    """
    路由决策器。

    模式映射：
      - hybrid:  HTTP 优先，失败则 browser（仅白名单内的操作）
      - http:    只走 HTTP，失败直接返回
      - browser: 只走 browser
    """

    # hybrid 模式下允许 HTTP 失败后 fallback 到浏览器的操作白名单
    # 入选条件：HTTP 路径可能在某些边界场景失败（如验证码/Captcha 阻断），
    # 但功能本身是合法操作，浏览器路径可以兜底完成
    FALLBACK_WHITELIST: set[str] = {
        "update_auth",  # cookie 更新：HTTP 登录可能因验证码失败，fallback 浏览器走滑块登录
        "get_backtest_trades",     # 交易记录：HTTP 失败可 fallback 浏览器
        "get_backtest_positions",  # 每日持仓：HTTP 失败可 fallback 浏览器
        # 积分任务已有纯 HTTP 实现（core/slider.py 求解滑块），但服务端限频
        # （连续失误会临时拒发验证码）时浏览器仍是最稳的兜底
        "run_score_task",
    }

    # 浏览器独占操作：HTTP 版根本没有实现（或实现没有意义），任何模式下都跳过 HTTP 直接走浏览器
    BROWSER_ONLY_OPERATIONS: set[str] = {
        # 注: run_score_task 已有纯 HTTP 实现（签到 + 阅读，滑块用 core/slider.py 求解），
        # 2026-11-28 移出 BROWSER_ONLY，改为 HTTP 优先、失败再由 FALLBACK_WHITELIST 兜底
        # 注: list_all_backtests 不在这里 —— 有真实 HTTP 实现 (items + statsList 端点)
        # HTTP 失败时不 fallback 浏览器 (不在 FALLBACK_WHITELIST)
        # cancel_backtest 已在 HTTP 版实现（2026-07-06 trace + 实现），移出 BROWSER_ONLY_OPERATIONS
    }

    def __init__(
        self,
        http_transport,  # HttpTransport | None
        browser_transport,  # BrowserTransport | None
        mode: Mode = "hybrid",
        log=None,
    ):
        self._http = http_transport
        self._browser = browser_transport
        self._mode = mode
        self._log = log

    def dispatch(self, operation: str, http_func: Callable, browser_func: Callable) -> ApiResult:
        """
        统一调度接口。

        Args:
            operation: 操作名称（用于日志）
            http_func: HTTP 路径 callable
            browser_func: 浏览器路径 callable

        Returns:
            ApiResult: 根据 mode 调度后的结果
        """
        # 浏览器独占操作：跳过 HTTP，直接走浏览器（避免 HTTP 版的 stub 错误误导用户）
        if operation in self.BROWSER_ONLY_OPERATIONS:
            if self._log:
                self._log.info(f"[Dispatcher] {operation}，浏览器独占操作，跳过 HTTP，直接调用浏览器")
            return browser_func()

        if self._mode == "browser":
            if self._log:
                self._log.info(f"[Dispatcher] browser 模式，直接使用浏览器")
            return browser_func()

        # hybrid 或 http 模式：先走 HTTP
        if self._log:
            self._log.info(f"[Dispatcher] {operation}，尝试 HTTP")

        # 捕获 HTTP 方法不存在的情况
        http_unavailable = False
        try:
            http_result = http_func()
        except AttributeError:
            if self._log:
                self._log.info(f"[Dispatcher] {operation}，HTTP 没有该功能")
            http_unavailable = True
            http_result = None

        if not http_unavailable and http_result is not None and http_result.success:
            if self._log:
                self._log.info(f"[Dispatcher] {operation}，HTTP 成功")
            return http_result

        # 提取 HTTP 失败原因（用于日志展示）
        http_reason = self._format_http_failure(http_result, http_unavailable)

        # 用户输入错误（密码错、用户名错等）→ 直接返回错误，不 fallback
        # 浏览器登录对这种错误也无能为力，反而会浪费启动时间
        if self._is_user_error(http_result):
            if self._log:
                self._log.info(
                    f"[Dispatcher] {operation}，HTTP 失败为用户输入错误（{http_reason}），不 fallback 到浏览器"
                )
            return http_result

        # HTTP 失败（功能不存在 或 success=False）
        if self._mode == "http":
            if self._log:
                self._log.info(
                    f"[Dispatcher] {operation}，{http_reason}，http 模式直接返回"
                )
            if http_result is not None:
                return http_result
            if http_unavailable:
                return ApiResult.err(f"HTTP 不支持该功能", operation=operation)
            return ApiResult.err(f"HTTP 请求失败", operation=operation)

        # hybrid 模式：HTTP 失败，检查白名单决定是否 fallback
        if operation not in self.FALLBACK_WHITELIST:
            if self._log:
                self._log.info(
                    f"[Dispatcher] {operation}，{http_reason}，不在 fallback 白名单中，直接返回错误"
                )
            if http_result is not None:
                return http_result
            if http_unavailable:
                return ApiResult.err(f"HTTP 不支持该功能", operation=operation)
            return ApiResult.err(f"HTTP 请求失败", operation=operation)

        if self._log:
            self._log.info(
                f"[Dispatcher] {operation}，{http_reason}，fallback 到浏览器"
            )
        browser_result = browser_func()
        return browser_result

    def _format_http_failure(self, http_result, http_unavailable: bool) -> str:
        """把 HTTP 失败原因格式化成可读的短串，用于日志展示"""
        if http_unavailable:
            return "HTTP 没有该功能（方法未实现）"
        if http_result is not None:
            if http_result.error:
                return f"HTTP 失败: {http_result.error}"
            if isinstance(http_result.data, dict):
                reason = http_result.data.get("reason") or http_result.data.get("error")
                if reason:
                    return f"HTTP 失败: {reason}"
        return "HTTP 失败（无详细信息）"

    def _is_user_error(self, http_result) -> bool:
        """判断 HTTP 失败是否属于用户输入错误（密码错、用户名错等）

        这类错误浏览器登录也无法解决（密码错就是错），fallback 只会浪费时间。
        调用方在 ApiResult.metadata 中通过 is_user_error=True 标记。
        """
        if http_result is None:
            return False
        return bool(http_result.metadata.get("is_user_error", False))

    def dispatch_run_backtest(
        self,
        http_func: Callable,
        browser_func: Callable,
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """
        回测专用调度（run_backtest 返回 tuple）。

        backtest 是混合命令，同时包含 HTTP 部分（提交回测）和浏览器部分（下载日志），
        不应该有 HTTP 失败后 fallback 浏览器的逻辑。

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        if self._mode == "browser":
            if self._log:
                self._log.info(f"[Dispatcher] browser 模式，直接使用浏览器")
            return browser_func()

        # http 或 hybrid 模式：走 HTTP，失败直接返回（不回退）
        if self._log:
            self._log.info(f"[Dispatcher] 回测，HTTP 模式")

        try:
            backtest_id, result_data, final_result, error_msg = http_func()
        except AttributeError:
            if self._log:
                self._log.info(f"[Dispatcher] 回测，HTTP 没有该功能")
            return None, None, None, "HTTP 不支持该功能"

        return backtest_id, result_data, final_result, error_msg