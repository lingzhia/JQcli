"""
BrowserTransport - 纯浏览器运输层

只包含纯浏览器调用逻辑，不包含任何 fallback 决策。
"""

import collections
import datetime
import inspect
import json
import os
import re
import time
from typing import Any

from api.result import ApiResult
from api.models import (
    StrategyInfo,
    BacktestHistoryRecord,
    FileInfo,
    ScoreTaskResult,
    TradeRecord,
    DailyHolding,
    dict_to_strategy_info,
    dict_to_backtest_history_record,
    dict_to_file_info,
    dict_to_score_task_result,
    dict_to_trade_record,
    dict_to_daily_holding,
)
from core import paths


def traces_dir():
    """HAR 抓包目录：~/.jqcli/traces（含完整请求头与 cookie，不写进项目）。"""
    return paths.traces_dir()

# 聚宽 jqGrid 数据中 stock 字段格式："名称(代码.XSHG/.XSHE)"，解析出代码和名称
_STOCK_RE = re.compile(r"^(?P<name>[^(]+?)\((?P<code>[^)]+)\)\s*$")


def _extract_symbol(stock: str) -> str:
    """从 "共进股份(603118.XSHG)" 提取代码 "603118.XSHG"，没有括号就原样返回。"""
    if not stock:
        return ""
    m = _STOCK_RE.match(stock.strip())
    return m.group("code") if m else stock


def _extract_name(stock: str) -> str:
    """从 "共进股份(603118.XSHG)" 提取名称 "共进股份"。"""
    if not stock:
        return ""
    m = _STOCK_RE.match(stock.strip())
    return m.group("name").strip() if m else ""


class _NetworkRecorder:
    """监听 Playwright page 的 request/response,转 HAR 1.2 格式。

    仅记录 joinquant 域名的 xhr/fetch 请求,cookie/Authorization 头脱敏。
    环形缓冲最多 500 条防止 OOM。
    """

    SENSITIVE_HEADERS = {"cookie", "authorization", "set-cookie", "x-csrftoken"}
    DOMAIN_NEEDLES = ("joinquant.com", "joinquant.cn")
    RESOURCE_TYPES = {"xhr", "fetch"}
    MAX_RECORDS = 500

    def __init__(self, page, operation: str, traces_dir: str):
        self._operation = operation
        self._traces_dir = traces_dir
        self._entries: dict[str, dict] = {}
        self._order: collections.deque = collections.deque(maxlen=self.MAX_RECORDS)
        page.on("request", self._on_request)
        page.on("response", self._on_response)

    def _on_request(self, req):
        try:
            if req.resource_type not in self.RESOURCE_TYPES:
                return
            if not any(d in req.url for d in self.DOMAIN_NEEDLES):
                return
            key = f"{id(req)}|{req.method}|{req.url}"
            if len(self._order) == self.MAX_RECORDS:
                old = self._order.popleft()
                self._entries.pop(old, None)
            self._entries[key] = {
                "startedDateTime": datetime.datetime.utcnow().isoformat() + "Z",
                "request": {
                    "method": req.method,
                    "url": req.url,
                    "httpVersion": "HTTP/1.1",
                    "headers": self._mask_headers(req.headers),
                    "queryString": [],
                    "postData": {"text": req.post_data} if req.post_data else {},
                    "headersSize": -1,
                    "bodySize": -1,
                },
                "_type": req.resource_type,
            }
            self._order.append(key)
        except Exception:
            pass  # 录制异常不影响业务

    def _on_response(self, resp):
        try:
            if not any(d in resp.url for d in self.DOMAIN_NEEDLES):
                return
            req = getattr(resp, "request", None)
            method = getattr(req, "method", "GET")
            # 在 entries 中匹配: url 和 method 都一致且尚未配对 response
            for k in reversed(self._order):
                e = self._entries.get(k)
                if e is None:
                    continue
                if e["request"]["url"] == resp.url and e["request"]["method"] == method:
                    e["response"] = {
                        "status": resp.status,
                        "statusText": resp.status_text,
                        "httpVersion": "HTTP/1.1",
                        "headers": self._mask_headers(resp.headers),
                        "content": {"size": -1, "mimeType": ""},
                        "redirectURL": "",
                        "headersSize": -1,
                        "bodySize": -1,
                    }
                    return
        except Exception:
            pass

    def _mask_headers(self, headers):
        if not headers:
            return []
        out = []
        for k, v in headers.items():
            kl = k.lower()
            if kl in self.SENSITIVE_HEADERS:
                v = "***"
            out.append({"name": k, "value": v})
        return out

    def dump(self) -> str | None:
        """生成 HAR 文件,返回写入路径;无记录时返回 None。"""
        if not self._entries:
            return None
        try:
            os.makedirs(self._traces_dir, exist_ok=True)
        except OSError:
            return None
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(self._traces_dir, f"har_{self._operation}_{ts}.har")
        entries = []
        for k in self._order:
            e = self._entries.get(k)
            if e is None:
                continue
            entries.append({
                "startedDateTime": e["startedDateTime"],
                "request": e["request"],
                "response": e.get("response", {
                    "status": 0,
                    "statusText": "",
                    "httpVersion": "HTTP/1.1",
                    "headers": [],
                    "content": {"size": 0, "mimeType": ""},
                    "redirectURL": "",
                    "headersSize": -1,
                    "bodySize": -1,
                }),
                "cache": {},
                "timings": {"send": 0, "wait": 0, "receive": 0},
                "time": 0,
                "_resourceType": e["_type"],
            })
        har = {
            "log": {
                "version": "1.2",
                "creator": {"name": "jqcli", "version": "0.1.0"},
                "entries": entries,
            }
        }
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(har, f, indent=2, ensure_ascii=False)
            return path
        except OSError:
            return None


class BrowserTransport:
    """纯浏览器运输层"""

    def __init__(self, browser_manager, log, trace_network: bool = False):
        """
        Args:
            browser_manager: PlaywrightManager 实例，需暴露 .page 属性
            log: 日志记录器
            trace_network: 是否录制浏览器网络请求到 HAR 文件(写入 JQCLI/traces/)
        """
        self._browser = browser_manager
        self._log = log
        self._page = getattr(browser_manager, "page", None)
        self._trace_network = trace_network
        self._recorder: _NetworkRecorder | None = None
        self._operation: str = "unknown"
        self._har_path: str | None = None

    def _infer_operation(self) -> str:
        """从调用栈推断当前 BrowserTransport 公共方法名,作为 HAR 文件名前缀。"""
        try:
            for fi in inspect.stack():
                if fi.frame.f_locals.get("self") is self and not fi.function.startswith("_"):
                    return fi.function
        except Exception:
            pass
        return "unknown"

    @property
    def har_path(self) -> str | None:
        return self._har_path

    def dump_har(self) -> str | None:
        """任务结束时调用,生成 HAR 文件。返回写入路径,无记录或未启用时返回 None。"""
        if self._recorder is None:
            return None
        path = self._recorder.dump()
        if path:
            self._har_path = path
            self._log.info(f"[BrowserTransport] 网络抓取已保存: {path}")
        return path

    def _ensure_page(self):
        """确保 page 可用,首次启用时启动网络抓取。"""
        if self._page is None:
            if self._browser is None:
                raise RuntimeError("浏览器未初始化，BrowserTransport 需要有效的 browser_manager")
            self._page = self._browser.page
        if self._trace_network and self._recorder is None:
            self._operation = self._infer_operation()
            self._recorder = _NetworkRecorder(self._page, self._operation, traces_dir())

    # ========== 策略管理（浏览器）==========

    def list_strategies(self) -> ApiResult[list[StrategyInfo]]:
        """列出所有策略（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self._page)
            strategies = lifecycle.list_strategies()
            strategy_infos = [dict_to_strategy_info(s) for s in strategies]
            return ApiResult.ok(strategy_infos, count=len(strategy_infos))
        except Exception as e:
            return ApiResult.err(f"浏览器列出策略失败: {e}", operation="list_strategies")

    def create_strategy(self, name: str, strategy_type: str) -> ApiResult[StrategyInfo]:
        """创建新策略（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self._page)
            strategy = lifecycle.create_strategy(name, strategy_type)
            return ApiResult.ok(dict_to_strategy_info(strategy), strategy_name=name)
        except Exception as e:
            return ApiResult.err(f"浏览器创建策略失败: {e}", operation="create_strategy")

    def get_strategy_code(self, strategy_name: str, save_path: str | None = None) -> ApiResult:
        """获取策略代码（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self._page)
            code = lifecycle.get_strategy_code(strategy_name)
            if code is None:
                return ApiResult.err(f"获取策略代码失败: {strategy_name}", operation="get_strategy_code")
            if save_path:
                os.makedirs(os.path.dirname(save_path) if os.path.dirname(save_path) else ".", exist_ok=True)
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(code)
                return ApiResult.ok(save_path, strategy_name=strategy_name, path=save_path)
            return ApiResult.ok(code, strategy_name=strategy_name, length=len(code))
        except Exception as e:
            return ApiResult.err(f"浏览器获取策略代码失败: {e}", operation="get_strategy_code")

    def replace_strategy_code(self, strategy_name: str, local_file_path: str) -> ApiResult:
        """替换策略代码（纯浏览器）"""
        self._ensure_page()
        try:
            with open(local_file_path, "r", encoding="utf-8") as f:
                code = f.read()
        except Exception as e:
            return ApiResult.err(f"读取本地文件失败: {e}", operation="replace_strategy_code")

        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            from modules.algorithm.code_manager import CodeManager
            code_mgr = CodeManager(self._page)
            ok = code_mgr.replace_code(strategy_name, local_file_path)
            if ok:
                return ApiResult.ok(True, strategy_name=strategy_name)
            return ApiResult.err("替换策略代码失败", operation="replace_strategy_code")
        except Exception as e:
            return ApiResult.err(f"浏览器替换策略代码失败: {e}", operation="replace_strategy_code")

    def rename_strategy(self, strategy_name: str, new_name: str) -> ApiResult:
        """重命名策略（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self._page)
            ok = lifecycle.rename_strategy(strategy_name, new_name)
            if ok:
                return ApiResult.ok(True, strategy_name=strategy_name, new_name=new_name)
            return ApiResult.err("重命名策略失败", operation="rename_strategy")
        except Exception as e:
            return ApiResult.err(f"浏览器重命名策略失败: {e}", operation="rename_strategy")

    def delete_strategies(self, names: list[str]) -> ApiResult:
        """批量删除策略（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self._page)
            delete_result = lifecycle.delete_strategies(names)
            return ApiResult.ok(delete_result, names=names)
        except Exception as e:
            return ApiResult.err(f"浏览器批量删除策略失败: {e}", operation="delete_strategies")

    # ========== 回测相关（浏览器）==========

    # ========== 回测相关（小方法） ==========

    def resolve_strategy_id(self, name: str) -> tuple[str | None, str | None]:
        """查找或创建策略，返回 (strategy_id, error_msg)。

        浏览器实现：调用 open_strategy(auto_create=True)。
        """
        self._ensure_page()
        from modules.algorithm.strategy_lifecycle import StrategyLifecycle

        lifecycle = StrategyLifecycle(self._page)
        try:
            matched = lifecycle.open_strategy(name, auto_create=True)
            if not matched:
                return None, f"策略 '{name}' 查找/创建失败"
            # open_strategy 返回的是匹配到的名称，不是 ID
            # 但后续 submit_backtest 需要的是 name，所以这里返回 name 作为 strategy_id
            return name, None
        except Exception as e:
            return None, f"查找策略失败: {e}"

    def submit_backtest(
        self,
        strategy_id: str,
        *,
        file_path: str | None = None,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
    ) -> tuple[str | None, str | None]:
        """提交回测，返回 (backtest_id, error_msg)。

        浏览器实现：调用 runner.run_backtest()。
        """
        self._ensure_page()
        from modules.algorithm.backtest_runner import BacktestRunner

        runner = BacktestRunner(self._page)

        # 标准化频率
        normalized_freq = "day" if frequency == "daily" else frequency

        try:
            result = runner.run_backtest(
                name=strategy_id,
                local_file_path=file_path,
                start_time=start_date,
                end_time=end_date,
                base_capital=capital,
                frequency=normalized_freq,
            )
            if not result:
                return None, "回测启动失败"
            backtest_id = result.get("backtestId", "")
            if not backtest_id:
                return None, "回测启动失败：未获取到 backtestId"
            self._log.info(f"[BrowserTransport] 回测已启动，backtest_id={backtest_id}")
            return backtest_id, None
        except Exception as e:
            return None, f"回测启动失败: {e}"

    def poll_backtest(self, backtest_id: str, *, max_wait: int = 0,
                      poll_fail_grace: int = 120) -> str | None:
        """轮询回测状态直到完成，返回 error_msg（None 表示成功）。

        浏览器实现：调用 get_backtest_status() 轮询。

        超时策略与 HttpTransport 一致（健康度看门狗）：
        - 只要能读到状态就一直等，不按墙钟超时。
        - 只有轮询本身连续失败累计超过 poll_fail_grace 秒才判"连接中断"。
        - max_wait 为可选墙钟安全阀：<=0（默认）不限，>0 时作为硬顶。
        """
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        reader = BacktestReader(self._page)

        completed_statuses = ["回测完成", "已完成", "完成", "成功"]
        failed_statuses = ["失败", "错误"]
        cancelled_statuses = ["已取消", "取消"]

        first_check = True
        last_elapsed = ""
        confirm_count = 0
        monitor_start = time.time()
        last_ok = monitor_start
        consecutive_fail = 0

        while max_wait <= 0 or (time.time() - monitor_start) < max_wait:
            try:
                status_result = reader.get_backtest_status(backtest_id, refresh=first_check)
                # 轮询成功：重置失败看门狗
                last_ok = time.time()
                consecutive_fail = 0
                first_check = False
                status = status_result.get("status", "未知")
                elapsed = status_result.get("elapsed", "")

                if status in completed_statuses:
                    confirm_count += 1
                    min_wait = 10 - (time.time() - monitor_start)
                    if confirm_count >= 2 and min_wait <= 0:
                        self._log.info(f"[BrowserTransport] 回测完成 (耗时: {elapsed})")
                        return None
                    else:
                        self._log.info(f"[BrowserTransport] 检测到完成信号 ({confirm_count}/2)，等待确认...")
                elif status in failed_statuses:
                    self._log.error(f"[BrowserTransport] 回测失败，状态: {status}")
                    try:
                        error_result = reader.get_backtest_error_log(backtest_id)
                        if error_result and error_result.get("error_log"):
                            error_log = error_result.get("error_log", "")
                            return f"回测失败: {status}\n错误日志:\n{error_log}"
                    except Exception:
                        pass
                    return f"回测失败: {status}"
                elif status in cancelled_statuses:
                    # 用户在平台上主动取消回测，非错误
                    self._log.info(f"[BrowserTransport] 回测已被用户取消")
                    return f"回测已取消（backtest_id={backtest_id}）"
                else:
                    confirm_count = 0
                    if elapsed != last_elapsed:
                        self._log.info(f"[BrowserTransport] 回测运行中 (平台: {elapsed})")
                        last_elapsed = elapsed

                time.sleep(3)
            except Exception:
                consecutive_fail += 1
                fail_elapsed = int(time.time() - last_ok)
                self._log.warning(
                    f"[BrowserTransport] 轮询失败第 {consecutive_fail} 次（连续 {fail_elapsed}s 无响应），重试…"
                )
                if time.time() - last_ok > poll_fail_grace:
                    return (
                        f"回测轮询连续失败，累计约 {fail_elapsed}s 无响应，判定连接中断"
                        f"（backtest_id={backtest_id}，可稍后用 jqcli backtest 查看平台结果）"
                    )
                time.sleep(min(5, 3 + consecutive_fail))  # 失败退避

        return f"回测超时（超过 {max_wait} 秒）"


    def fetch_backtest_result(self, backtest_id: str) -> tuple[Any | None, Any | None, str | None]:
        """获取回测完整结果，返回 (result_obj, result_dict, error_msg)。

        浏览器实现：调用 get_backtest_result()。
        """
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        reader = BacktestReader(self._page)
        try:
            final_result = reader.get_backtest_result(backtest_id)
            if final_result and final_result.get("basic"):
                return final_result, final_result, None
            return None, None, "回测完成但无法获取结果"
        except Exception as e:
            return None, None, f"获取回测结果失败: {e}"

    # ========== 回测相关（组合方法） ==========

    def run_backtest(
        self,
        name: str,
        file_path: str,
        *,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """运行回测（纯浏览器）- 给 backtest run 使用。

        组合：resolve_strategy_id → submit_backtest（含上传） → poll_backtest → fetch_backtest_result

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        # 1. 查找或创建策略
        strategy_id, err = self.resolve_strategy_id(name)
        if err:
            return None, None, None, err

        # 2-4. 提交 → 轮询 → 获取结果
        return self._submit_poll_fetch(
            strategy_id, start_date, end_date, capital, frequency, file_path=file_path,
        )

    def run_strategies(
        self,
        name: str,
        *,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """运行策略回测（纯浏览器）- 给 strategies run 使用。

        组合：_find_strategy_id → submit_backtest（不上传） → poll_backtest → fetch_backtest_result

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        # 1. 查找策略（不存在则报错，不自动创建）
        self._ensure_page()
        from modules.algorithm.strategy_lifecycle import StrategyLifecycle
        lifecycle = StrategyLifecycle(self._page)
        matched = lifecycle.open_strategy(name, auto_create=False)
        if not matched:
            return None, None, None, f"策略 '{name}' 不存在，请先用 strategies create 创建"

        # 2-4. 提交 → 轮询 → 获取结果（复用小方法）
        return self._submit_poll_fetch(
            name, start_date, end_date, capital, frequency, file_path=None,
        )

    def _submit_poll_fetch(
        self,
        strategy_id: str,
        start_date: str,
        end_date: str,
        capital: int,
        frequency: str,
        *,
        file_path: str | None = None,
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """提交回测 → 轮询状态 → 获取结果（纯浏览器）

        run_backtest 和 run_strategies 共用的小方法。
        file_path 为 None 时不上传代码（strategies run）。
        """
        # 1. 提交回测
        backtest_id, err = self.submit_backtest(
            strategy_id, file_path=file_path,
            start_date=start_date, end_date=end_date,
            capital=capital, frequency=frequency,
        )
        if err:
            return None, None, None, err

        # 2. 轮询状态
        err = self.poll_backtest(backtest_id)
        if err:
            return backtest_id, None, None, err

        # 3. 获取结果
        return self.fetch_backtest_result(backtest_id)

    def get_backtest_result(self, backtest_id: str, *, start_date: str = "", end_date: str = "") -> ApiResult:
        """获取回测结果（纯浏览器）"""
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        try:
            reader = BacktestReader(self._page)
            # 先查状态
            status_result = reader.get_backtest_status(backtest_id)
            status = status_result.get("status", "未知")

            if status in ["失败", "错误"]:
                self._log.warning(f"[BrowserTransport] 浏览器确认回测失败，尝试获取错误日志")
                try:
                    error_result = reader.get_backtest_error_log(backtest_id)
                    error_log = error_result.get("error_log", "") if error_result else ""
                    error_type = error_result.get("error_type", "") if error_result else ""
                    if error_log:
                        return ApiResult.err(
                            f"回测失败{error_type and ' (' + error_type + ')' or ''}\n错误日志:\n{error_log}",
                            operation="get_backtest_result",
                            backtest_id=backtest_id,
                        )
                except Exception as e:
                    self._log.warning(f"[BrowserTransport] 获取错误日志失败: {e}")
                return ApiResult.err(f"回测失败: {status}", operation="get_backtest_result", backtest_id=backtest_id)

            backtest_result = reader.get_backtest_result(backtest_id)
            from api.models import dict_to_backtest_result
            backtest_data = dict_to_backtest_result(backtest_result)
            return ApiResult.ok(backtest_data, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"浏览器获取回测结果失败: {e}", operation="get_backtest_result")

    def get_backtest_trades(self, backtest_id: str) -> ApiResult:
        """获取回测交易记录（纯浏览器）

        导航到回测详情页，点击"交易详情"tab 加载 jqGrid，再解析 table-transactioninfo。
        """
        self._ensure_page()
        try:
            from modules.algorithm.backtest_reader import BacktestReader
            reader = BacktestReader(self._page)
            # 先导航到回测详情页
            backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
            self._page.goto(backtest_url)
            time.sleep(3)
            # 点击"交易详情"tab 加载 jqGrid 数据
            raw_trades = reader._click_tab_and_extract("交易详情", "table-transactioninfo") or []
            trades: list[TradeRecord] = []
            for row in raw_trades:
                if not isinstance(row, dict):
                    continue
                stock_str = row.get("stock", "")
                symbol = _extract_symbol(stock_str)
                name = _extract_name(stock_str)
                trades.append(dict_to_trade_record({
                    "date": row.get("date", ""),
                    "symbol": symbol,
                    "name": name,
                    "side": row.get("side", "") or row.get("transaction", ""),
                    "amount": row.get("amount", ""),
                    "price": row.get("price", ""),
                    "commission": row.get("commission", ""),
                }))
            return ApiResult.ok(trades, backtest_id=backtest_id, count=len(trades))
        except Exception as e:
            return ApiResult.err(f"浏览器获取交易记录失败: {e}", operation="get_backtest_trades")

    def get_backtest_positions(self, backtest_id: str) -> ApiResult:
        """获取回测每日持仓（纯浏览器）

        导航到回测详情页，点击"每日持仓"tab 加载 jqGrid，再解析 table-positioninfo。
        """
        self._ensure_page()
        try:
            from modules.algorithm.backtest_reader import BacktestReader
            reader = BacktestReader(self._page)
            # 先导航到回测详情页
            backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
            self._page.goto(backtest_url)
            time.sleep(3)
            # 点击"每日持仓"tab 加载 jqGrid 数据
            raw_holdings = reader._click_tab_and_extract("每日持仓", "table-positioninfo") or []
            holdings: list[DailyHolding] = []
            for row in raw_holdings:
                if not isinstance(row, dict):
                    continue
                stock_str = row.get("stock", "")
                symbol = _extract_symbol(stock_str)
                name = _extract_name(stock_str)
                holdings.append(dict_to_daily_holding({
                    "date": row.get("date", ""),
                    "symbol": symbol,
                    "name": name,
                    "amount": row.get("amount", ""),
                    "cost": row.get("avg_cost", "") or row.get("hold_cost", ""),
                    "current_value": row.get("value", ""),
                }))
            return ApiResult.ok(holdings, backtest_id=backtest_id, count=len(holdings))
        except Exception as e:
            return ApiResult.err(f"浏览器获取每日持仓失败: {e}", operation="get_backtest_positions")

    def get_backtest_statistics(self, backtest_id: str) -> ApiResult:
        """获取回测统计指标（纯浏览器）"""
        # 浏览器不支持获取统计指标，必须走 HTTP
        return ApiResult.err("浏览器模式不支持获取统计指标，请使用默认模式", operation="get_backtest_statistics")

    def get_backtest_detail(self, backtest_id: str) -> ApiResult:
        """获取回测详情（纯浏览器）"""
        # 浏览器不支持获取详情，必须走 HTTP
        return ApiResult.err("浏览器模式不支持获取详情，请使用默认模式", operation="get_backtest_detail")

    def get_backtest_logs(
        self,
        backtest_id: str,
        offset: int = 0,
        error: bool = False,
        all_items: bool = True,
        max_pages: int = 50,
    ) -> ApiResult:
        """获取回测日志（纯浏览器）"""
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        try:
            reader = BacktestReader(self._page)
            # 浏览器获取日志需要自己实现分页逻辑
            all_logs = []
            current_offset = offset
            pages_collected = 0
            max_pages = max_pages if max_pages else 50

            while pages_collected < max_pages:
                logs = reader.get_backtest_logs(backtest_id, offset=current_offset, error=error)
                if not logs:
                    break
                all_logs.extend(logs)
                if len(logs) < 50 or not all_items:
                    break
                current_offset += len(logs)
                pages_collected += 1

            return ApiResult.ok({"logs": all_logs, "total": len(all_logs)}, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"浏览器获取日志失败: {e}", operation="get_backtest_logs")

    def get_backtest_error(self, backtest_id: str) -> ApiResult:
        """获取失败回测的错误日志（纯浏览器）"""
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        try:
            reader = BacktestReader(self._page)
            error_result = reader.get_backtest_error_log(backtest_id)
            if error_result and error_result.get("error_log"):
                return ApiResult.ok(error_result.get("error_log", ""), backtest_id=backtest_id)
            return ApiResult.err(error_result.get("error_type", "获取错误日志失败"), operation="get_backtest_error")
        except Exception as e:
            return ApiResult.err(f"浏览器获取错误日志失败: {e}", operation="get_backtest_error")

    def delete_backtest_record(self, backtest_id: str, compile_only: bool = False) -> ApiResult:
        """删除回测记录（纯浏览器）"""
        # 浏览器不支持删除回测记录，必须走 HTTP
        return ApiResult.err("浏览器模式不支持删除回测记录，请使用默认模式", operation="delete_backtest_record")

    def cancel_backtest(self, backtest_id: str) -> ApiResult:
        """取消正在运行的回测（纯浏览器）

        走 BacktestCanceller 三步流程：
        1. 导航到 detail 页
        2. 点击 #cancel-backtest-button
        3. 处理 .modal.bootstrap-dialog 二次确认弹窗
        4. 轮询 get_backtest_status 等 cancelled
        """
        self._ensure_page()
        try:
            from modules.algorithm.backtest_canceller import BacktestCanceller
            canceller = BacktestCanceller(self._page)
            result = canceller.cancel(backtest_id)
            if result.get("success"):
                return ApiResult.ok(
                    result,
                    backtest_id=backtest_id,
                    status=result.get("status", "已取消"),
                )
            return ApiResult.err(
                result.get("reason", "取消失败"),
                operation="cancel_backtest",
                backtest_id=backtest_id,
                metadata=result,
            )
        except Exception as e:
            return ApiResult.err(f"浏览器取消回测失败: {e}", operation="cancel_backtest", backtest_id=backtest_id)

    def list_backtests(
        self,
        strategy_name: str,
        status: str = "all",
        limit: int = 50,
        all_items: bool = False,
        compile_only: bool = False,
    ) -> ApiResult:
        """列出指定策略的回测记录（纯浏览器）"""
        # 浏览器不支持列出回测记录，必须走 HTTP
        return ApiResult.err(
            "浏览器模式不支持按策略列出回测，请切换到默认 (hybrid/http) 模式",
            operation="list_backtests",
        )

    def get_strategy_history(self, strategy_name: str) -> ApiResult:
        """获取策略的回测历史（纯浏览器）"""
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        try:
            reader = BacktestReader(self._page)
            history = reader.get_strategy_backtest_history(strategy_name)
            records = [dict_to_backtest_history_record(h) for h in history]
            return ApiResult.ok(records, strategy_name=strategy_name, count=len(records))
        except Exception as e:
            return ApiResult.err(f"浏览器获取回测历史失败: {e}", operation="get_strategy_history")

    def list_all_backtests(self) -> ApiResult:
        """浏览器模式抓聚宽平台最近 10 条回测(backtest/all 首页)

        用于 --browser 模式。HTTP 模式走 http_transport.list_all_backtests (有
        真实端点,默认走)。两种模式字段格式一致(都 18 列 dict)。
        """
        self._ensure_page()
        from modules.algorithm.backtest_reader import BacktestReader

        try:
            reader = BacktestReader(self._page)
            items = reader.list_all_backtests()
            return ApiResult.ok(items, count=len(items))
        except Exception as e:
            return ApiResult.err(f"浏览器抓取全量回测失败: {e}", operation="list_all_backtests")

    # ========== 积分任务（纯浏览器）==========

    def run_score_task(self) -> ApiResult[ScoreTaskResult]:
        """执行积分任务（签到 + 阅读文章，纯浏览器）"""
        self._ensure_page()
        try:
            from modules.score.checker import CheckIn
            from modules.score.reader import Reader
            from modules.score.fetcher import Fetcher

            self._page.goto(
                "https://www.joinquant.com/view/user/floor?type=creditsdesc",
                wait_until="domcontentloaded",
                timeout=30000
            )
            time.sleep(2)

            fetcher = Fetcher(self._page)
            total_before = int(fetcher.get_final_score() or 0)

            checker = CheckIn(self._page)
            checkin_ok = checker.get_checkin_score()

            reader = Reader(self._page)
            reading_ok = reader.get_reading_score()

            total_score = int(fetcher.get_final_score() or 0)
            gain_score = max(0, total_score - total_before)

            task_result = ScoreTaskResult(
                checkin_done=bool(checkin_ok),
                reading_done=bool(reading_ok),
                gain_score=gain_score,
                total_score=total_score,
            )
            return ApiResult.ok(task_result, checkin_done=bool(checkin_ok), reading_done=bool(reading_ok))
        except Exception as e:
            return ApiResult.err(f"积分任务执行失败: {e}", operation="run_score_task")

    def query_score(self) -> ApiResult[int]:
        """查询当前总积分（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.score.fetcher import Fetcher
            fetcher = Fetcher(self._page)
            score_str = fetcher.get_final_score()
            score = int(score_str) if score_str else 0
            return ApiResult.ok(score, score=score)
        except Exception as e:
            return ApiResult.err(f"查询积分失败: {e}", operation="query_score")

    # ========== 研究环境文件（纯浏览器）==========

    def list_research_files(self, path: str = "") -> ApiResult[list[FileInfo]]:
        """列出研究环境文件（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            file_list = files.list_files(path or None)
            file_infos = [dict_to_file_info(f) for f in file_list]
            return ApiResult.ok(file_infos, path=path, count=len(file_infos))
        except Exception as e:
            return ApiResult.err(f"列出文件失败: {e}", operation="list_research_files")

    def create_research_file(self, name: str, file_type: str = "notebook") -> ApiResult[FileInfo]:
        """创建研究环境文件（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            file_info = files.create_file(name, file_type)
            if file_info:
                return ApiResult.ok(dict_to_file_info(file_info), name=name, file_type=file_type)
            return ApiResult.err(f"创建文件失败: {name}")
        except Exception as e:
            return ApiResult.err(f"创建文件失败: {e}", operation="create_research_file")

    def delete_research_files(self, names: list[str], permanent: bool = False) -> ApiResult:
        """删除研究环境文件（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            delete_result = files.delete_files(names, permanent)
            return ApiResult.ok(delete_result, count=len(names))
        except Exception as e:
            return ApiResult.err(f"删除文件失败: {e}", operation="delete_research_files")

    def rename_research_file(self, old_name: str, new_name: str) -> ApiResult:
        """重命名研究环境文件（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            result_name = files.rename_file(old_name, new_name)
            if result_name:
                return ApiResult.ok(result_name, old_name=old_name, new_name=new_name)
            return ApiResult.err("重命名失败")
        except Exception as e:
            return ApiResult.err(f"重命名失败: {e}", operation="rename_research_file")

    def download_research_file(self, name: str, save_dir: str = None) -> ApiResult[str]:
        """下载研究环境文件（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            saved_path = files.download_file(name, save_dir)
            if saved_path:
                return ApiResult.ok(saved_path, name=name, save_dir=save_dir)
            return ApiResult.err(f"下载文件失败: {name}")
        except Exception as e:
            return ApiResult.err(f"下载文件失败: {e}", operation="download_research_file")

    def show_research_file(self, name: str) -> ApiResult[str]:
        """查看研究环境文件内容（纯浏览器，不写入本地）

        复用 download_file 到临时目录，读取后清理。
        """
        import tempfile, shutil
        with tempfile.TemporaryDirectory() as tmp_dir:
            dl_result = self.download_research_file(name, save_dir=tmp_dir)
            if not dl_result.success:
                return ApiResult.err(dl_result.error, operation="show_research_file")
            try:
                with open(dl_result.data, "r", encoding="utf-8") as f:
                    content = f.read()
                return ApiResult.ok(content, name=name, size=len(content))
            except Exception as e:
                return ApiResult.err(f"读取文件内容失败: {e}", operation="show_research_file")

    def upload_research_file(self, local_path: str) -> ApiResult[FileInfo]:
        """上传本地文件到研究环境（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.research.files import Files
            files = Files(self._page)
            file_info = files.upload_file(local_path)
            if file_info:
                return ApiResult.ok(dict_to_file_info(file_info), local_path=local_path)
            return ApiResult.err(f"上传文件失败: {local_path}")
        except Exception as e:
            return ApiResult.err(f"上传文件失败: {e}", operation="upload_research_file")

    # ========== 社区（纯浏览器）==========

    def list_community_posts(
        self,
        page_size: int = 50,
        max_pages: int | None = None,
        until: str | None = None,
        list_type: int = 1,
        tags: str = "",
        since_id: str | None = None,
    ) -> ApiResult:
        """列出社区最新帖子（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.community.browser import CommunityBrowser
            browser = CommunityBrowser(self._page)
            items = browser.list_posts(
                page_size=page_size, max_pages=max_pages,
                until=until, list_type=list_type, tags=tags, since_id=since_id
            )
            return ApiResult.ok({"items": items}, count=len(items))
        except ImportError:
            return ApiResult.err("社区帖子列表仅支持 HTTP 模式", operation="list_community_posts")
        except Exception as e:
            return ApiResult.err(f"获取社区帖子失败: {e}", operation="list_community_posts")

    def get_community_post_detail(
        self,
        post_id: str,
        reply_page: int = 1,
        reply_pages: int = 1,
        all_replies: bool = False,
        with_backtest_stats: bool = False,
    ) -> ApiResult:
        """获取社区帖子详情（纯浏览器）"""
        self._ensure_page()
        try:
            from modules.community.browser import CommunityBrowser
            browser = CommunityBrowser(self._page)
            detail = browser.get_post_detail(
                post_id,
                reply_page=reply_page,
                reply_pages=reply_pages,
                all_replies=all_replies,
                with_backtest_stats=with_backtest_stats,
            )
            return ApiResult.ok(detail, post_id=post_id)
        except Exception as e:
            return ApiResult.err(f"获取帖子详情失败: {e}", operation="get_community_post_detail")

    def clone_community_strategy(
        self,
        post_id: str,
        backtest_id: str | None = None,
        reply_id: str | None = None,
        check_only: bool = False,
    ) -> ApiResult:
        """克隆社区策略（纯浏览器）"""
        # 克隆策略必须走浏览器
        return ApiResult.err("浏览器模式不支持克隆策略，请使用默认模式", operation="clone_community_strategy")

    def find_backtest_log(
        self,
        strategy_name: str,
        backtest_id: str,
        runtime: str = "",
        start_date: str = "",
        end_date: str = "",
        capital: int | None = None,
    ) -> ApiResult[str | None]:
        """在研究环境 logs/ 目录中查找匹配的回测日志（纯浏览器）

        按 runtime 段(YYYYMMDD_HHMM)精确匹配 jqtool 写的日志,兼容
        2 段(sim/test 模式)和 6 段(backtest 模式)两种文件名格式。

        Args:
            strategy_name: 策略名称（兜底用）
            backtest_id: 回测 ID（保留兼容）
            runtime: 回测执行时间 "YYYYMMDD_HHMM",jqtool 写日志时也用此格式
            start_date: 回测开始日期 "YYYY-MM-DD"(兼容旧调用)
            end_date: 回测结束日期 "YYYY-MM-DD"(兼容旧调用)
            capital: 起始资金(兼容旧调用)

        Returns:
            ApiResult[str | None]: 日志文件名，未找到时 data 为 None
        """
        from datetime import datetime
        from transport.research import find_backtest_log as match_log
        from modules.research.files import Files

        self._ensure_page()
        files = Files(self._page)
        log_files = files.list_files(path="logs")
        today_prefix = datetime.now().strftime("%Y%m%d")
        log_name, notes = match_log(
            log_files, strategy_name, backtest_id, today_prefix,
            runtime=runtime,
            start_date=start_date, end_date=end_date, capital=capital,
        )
        return ApiResult.ok(
            log_name, strategy_name=strategy_name, backtest_id=backtest_id,
            notes=notes,
        )
