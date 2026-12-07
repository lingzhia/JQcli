"""
HttpTransport - 纯 HTTP 运输层

只包含纯 HTTP 调用逻辑，不包含任何 fallback 决策。
所有方法在 HTTP 失败时返回包含错误信息的 ApiResult，不抛出异常。
"""

import hashlib
import os
import random
import re
import time
from typing import Any

from api.result import ApiResult
from api.models import (
    StrategyInfo,
    BacktestHistoryRecord,
    FileInfo,
    TradeRecord,
    DailyHolding,
    ScoreTaskResult,
    dict_to_strategy_info,
    dict_to_backtest_history_record,
    dict_to_file_info,
    dict_to_trade_record,
    dict_to_daily_holding,
)
from transport.client import ApiClient
from transport.errors import ApiError, JqcliError, NetworkError
from transport.strategy import (
    list_strategies as http_list_strategies,
    get_strategy as http_get_strategy,
    create_strategy as http_create_strategy,
    update_strategy as http_update_strategy,
    delete_strategy as http_delete_strategy,
)
from transport.backtest import (
    list_backtests as http_list_backtests,
    get_backtest as http_get_backtest,
    get_backtest_stats as http_get_backtest_stats,
    get_backtest_result as http_get_backtest_result,
    get_backtest_transactions as http_get_backtest_transactions,
    get_backtest_position_info as http_get_backtest_position_info,
    get_backtest_logs as http_get_backtest_logs,
    get_backtest_runtime_info as http_get_backtest_runtime_info,
    delete_backtest_record as http_delete_backtest_record,
    run_backtest as http_run_backtest,
)
from transport.community import (
    list_latest_posts as http_list_latest_posts,
    get_post_detail as http_get_post_detail,
    check_strategy_clone as http_check_strategy_clone,
    clone_strategy as http_clone_strategy,
)


# transactionInfo 接口 stock 字段格式："名称(代码.XSHG/.XSHE)"，解析出代码和名称
_STOCK_RE = re.compile(r"^(?P<name>[^(]+?)\((?P<code>[^)]+)\)\s*$")
# positionInfo 的现金行 stock 字段是 HTML 片段（如 <span class="label label-cash">Cash</span>），
# 直通终端会打印原始标签，解析前先剥离。
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_stock_field(stock: str) -> str:
    """去掉 stock 字段里的 HTML 标签并 trim。"""
    return _HTML_TAG_RE.sub("", str(stock)).strip()


def _extract_symbol(stock: str) -> str:
    """从 "共进股份(603118.XSHG)" 提取代码 "603118.XSHG"，没有括号就原样返回（已去 HTML）。"""
    if not stock:
        return ""
    cleaned = _clean_stock_field(stock)
    m = _STOCK_RE.match(cleaned)
    return m.group("code") if m else cleaned


def _extract_name(stock: str) -> str:
    """从 "共进股份(603118.XSHG)" 提取名称 "共进股份"，没有括号就返回去 HTML 后的原文。"""
    if not stock:
        return ""
    cleaned = _clean_stock_field(stock)
    m = _STOCK_RE.match(cleaned)
    return m.group("name").strip() if m else cleaned


class HttpTransport:
    """纯 HTTP 运输层，所有方法失败时返回带错误信息的 ApiResult"""

    def __init__(self, http_client: ApiClient, log, *, username: str = ""):
        self._http = http_client
        self._log = log
        self._username = username
        self._research_uid: str | None = None

    def _request(self, func, *args, **kwargs) -> Any:
        """发送 HTTP 请求的辅助方法"""
        self._ensure_xsrf()
        return func(self._http, *args, **kwargs)

    def _ensure_xsrf(self) -> bool:
        """确保 _xsrf token 已就绪（研究环境写操作必须）。

        实现机制：GET /user/{uid}/ 跟随 OAuth 重定向到 /user/{uid}/tree，
        响应会 Set-Cookie _xsrf。重复调用是 no-op（_xsrf 已存在则跳过）。

        Returns:
            True 表示已就绪，False 表示获取失败
        """
        # 诊断日志：每次 _ensure_xsrf 入口的状态（用于诊断"为什么每次都触发 OAuth 链"）
        jar_names = sorted({c.name for c in self._http._client.cookies.jar}) if self._http else []
        xsrf_present = bool(self._http._xsrf) if self._http else False
        self._log.info(
            f"[HttpTransport] _ensure_xsrf 入口: _xsrf={'有' if xsrf_present else '无'}, "
            f"jar cookies: {jar_names}"
        )
        # 已就绪
        if self._http._xsrf:
            return True
        # 没有 uid 也无法获取（state 缓存未命中时调用 _get_research_uid 兜底）
        uid = self._research_uid or self._get_research_uid()
        self._log.info(f"[HttpTransport] _ensure_xsrf 缺 token，发起 GET /user/{uid}/ 触发 OAuth 链")
        try:
            self._http._send(
                "GET",
                f"/user/{uid}/",
                follow_redirects=True,
                _accept_kind="html",
                # 冷启动时这步也要等 JupyterHub，默认 30 秒会把每次重试拖长
                timeout=15,
            )
            # _send 走 follow_redirects=True 会在末尾同步 jar → cookie → _xsrf
            if self._http._xsrf:
                self._log.debug("[HttpTransport] _xsrf 已就绪")
                return True
            self._log.warning("[HttpTransport] _xsrf 获取失败（jar 中未找到 _xsrf）")
            return False
        except JqcliError as e:
            # 研究环境冷启动（ServiceNotReadyError）或网络异常必须上抛：
            # 研究层要据此判别「登录问题 vs server 未就绪」。吞成 False 会让
            # 后续请求带着空 _xsrf 继续发，403 后又走进别的重试路径。
            self._log.warning(f"[HttpTransport] _xsrf 获取时服务未就绪: {e}")
            raise
        except Exception as e:
            self._log.warning(f"[HttpTransport] _xsrf 获取异常: {e}")
            return False

    def _get_research_uid(self) -> str:
        """获取研究环境 user_id，懒加载 + 两层缓存。

        查找顺序：
        1. 进程内内存缓存（self._research_uid）
        2. state 文件持久化缓存（按 username 分桶）
        3. 实时 HTTP 发现（写入上述两层）
        """
        if self._research_uid is not None:
            return self._research_uid

        if self._username:
            from core.state import read_state
            state = read_state()
            cached = (state.get("research_uids") or {}).get(self._username)
            if cached:
                self._research_uid = cached
                self._log.debug(f"[HttpTransport] uid 命中 state 缓存: {cached}")
                return cached

        from transport.research import discover_user_id
        uid = discover_user_id(self._http)
        self._research_uid = uid
        # 顺便预热 _xsrf，避免后续研究环境写操作 403
        self._ensure_xsrf()

        if self._username:
            try:
                from core.state import read_state, write_state
                state = read_state()
                state.setdefault("research_uids", {})[self._username] = uid
                write_state(state)
                self._log.info(
                    f"[HttpTransport] uid 已持久化: user={self._username} uid={uid}"
                )
            except Exception as e:
                self._log.warning(f"[HttpTransport] uid 持久化失败（不影响本次调用）: {e}")

        return uid

    # ========== 策略管理 ==========

    def list_strategies(self) -> ApiResult[list[StrategyInfo]]:
        """列出所有策略（纯 HTTP）"""
        try:
            payload = self._request(http_list_strategies, all_items=True)
            items = payload.get("items", [])
            strategy_infos = [dict_to_strategy_info(s) for s in items]
            return ApiResult.ok(strategy_infos, count=len(strategy_infos))
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="list_strategies")

    def create_strategy(self, name: str, strategy_type: str) -> ApiResult[StrategyInfo]:
        """创建新策略（纯 HTTP）"""
        try:
            payload = self._request(
                http_create_strategy, name=name, code=None, strategy_type=strategy_type
            )
            if payload and payload.get("id"):
                return ApiResult.ok(StrategyInfo(
                    name=name,
                    algorithm_id=str(payload["id"]),
                    modified="",
                    folder="",
                    backtest_count=0,
                ), strategy_name=name)
            return ApiResult.err("创建策略未返回有效 ID", operation="create_strategy")
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="create_strategy")

    def get_strategy_code(self, strategy_name: str, save_path: str | None = None) -> ApiResult:
        """获取策略代码（纯 HTTP）"""
        try:
            # 复用 _find_strategy_id 查找
            strategy_id = self._find_strategy_id(strategy_name)
            if not strategy_id:
                return ApiResult.err(f"未找到策略: {strategy_name}", operation="get_strategy_code")

            # 获取代码
            strategy_payload = self._request(http_get_strategy, strategy_id, include_code=True)
            code = strategy_payload.get("code", "")
            if save_path:
                os.makedirs(os.path.dirname(save_path) if os.path.dirname(save_path) else ".", exist_ok=True)
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(code)
                return ApiResult.ok(save_path, strategy_name=strategy_name, path=save_path)
            return ApiResult.ok(code, strategy_name=strategy_name, length=len(code))
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_strategy_code")

    def _find_strategy_id(self, strategy_name: str) -> str | None:
        """内部方法：按名称查找策略 ID

        复用 list_strategies，避免重复实现"列列表+过滤"逻辑。
        """
        result = self.list_strategies()
        if not result.success:
            return None
        for info in result.data:
            if info.name == strategy_name:
                return info.algorithm_id
        return None

    def _upload_code(self, strategy_id: str, code: str) -> ApiResult:
        """内部方法：只上传代码，不查列表"""
        try:
            self._request(http_update_strategy, strategy_id, code=code)
            return ApiResult.ok(True)
        except Exception as e:
            return ApiResult.err(f"上传代码失败: {e}", operation="_upload_code")

    def replace_strategy_code(self, strategy_name: str, local_file_path: str) -> ApiResult:
        """替换策略代码（纯 HTTP）- 协调者：先查ID再上传"""
        try:
            with open(local_file_path, "r", encoding="utf-8") as f:
                code = f.read()
        except Exception as e:
            return ApiResult.err(f"读取本地文件失败: {e}", operation="replace_strategy_code")

        strategy_id = self._find_strategy_id(strategy_name)
        if not strategy_id:
            return ApiResult.err(f"未找到策略: {strategy_name}", operation="replace_strategy_code")

        upload_result = self._upload_code(strategy_id, code)
        if upload_result.success:
            return ApiResult.ok(True, strategy_name=strategy_name)
        return upload_result

    def rename_strategy(self, strategy_name: str, new_name: str) -> ApiResult:
        """重命名策略（纯 HTTP）"""
        try:
            # 复用 _find_strategy_id 查找
            strategy_id = self._find_strategy_id(strategy_name)
            if not strategy_id:
                return ApiResult.err(f"未找到策略: {strategy_name}", operation="rename_strategy")

            self._request(http_update_strategy, strategy_id, name=new_name)
            return ApiResult.ok(True, strategy_name=strategy_name, new_name=new_name)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="rename_strategy")

    def delete_strategies(self, names: list[str]) -> ApiResult:
        """批量删除策略（纯 HTTP）

        删除必须用列表行上的 _algorithmId（internal_id），编辑链接里的 algorithmId
        不能用于删除；请求还需要列表页的 CSRF token，否则接口回 status=2/code=20000
        「系统繁忙」。接口返回必须校验，失败不能再报成功。
        """
        try:
            payload = self._request(http_list_strategies, all_items=True)
            items = (payload or {}).get("items", []) if isinstance(payload, dict) else []
            if not items:
                return ApiResult.err("获取策略列表为空，无法删除", operation="delete_strategies")

            # 匹配策略（精确优先、前缀兜底），删除用行上的 _algorithmId
            strategy_ids = []
            matched_names = []
            failed_names = []
            for name in names:
                # 先精确匹配，再退回前缀匹配：删除是不可逆操作，避免 name 命中同前缀的其它策略
                hit = next((it for it in items if str(it.get("name", "")) == name), None)
                if hit is None:
                    hit = next(
                        (it for it in items if str(it.get("name", "")).startswith(name)),
                        None,
                    )
                if not hit:
                    failed_names.append(name)
                    continue
                sid = str(hit.get("internal_id") or hit.get("id") or "")
                if not sid:
                    failed_names.append(name)
                    continue
                strategy_ids.append(sid)
                matched_names.append(str(hit.get("name", "")))

            if not strategy_ids:
                return ApiResult.err(f"未找到策略: {', '.join(names)}", operation="delete_strategies")

            # 逗号分隔，一次请求完成
            delete_result = self._request(http_delete_strategy, ",".join(strategy_ids))
            if not (delete_result or {}).get("ok"):
                response = (delete_result or {}).get("response") or {}
                msg = response.get("msg") or response.get("reason") or "接口未返回成功"
                return ApiResult.err(f"删除策略失败: {msg}", operation="delete_strategies")

            return ApiResult.ok(
                {"success": matched_names, "failed": failed_names},
                names=names,
            )
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="delete_strategies")

    # ========== 回测相关（小方法） ==========

    def resolve_strategy_id(self, name: str) -> tuple[str | None, str | None]:
        """查找或创建策略，返回 (strategy_id, error_msg)。

        不存在时自动创建。
        """
        strategy_id = self._find_strategy_id(name)
        if strategy_id:
            self._log.info(f"[HTTP] ✓ 策略已存在，ID: {strategy_id}")
            return strategy_id, None

        self._log.info(f"[HTTP] 策略 '{name}' 不存在，创建新策略...")
        create_result = self.create_strategy(name, "empty")
        if not create_result.success:
            return None, f"自动创建策略失败: {create_result.error}"
        strategy_id = str(create_result.data.algorithm_id) if create_result.data else ""
        if not strategy_id:
            return None, f"自动创建策略失败: {create_result.data}"
        self._log.info(f"[HTTP] ✓ 策略创建成功，ID: {strategy_id}")
        return strategy_id, None

    def submit_backtest(
        self,
        strategy_id: str,
        *,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
        use_credit: bool = False,
    ) -> tuple[str | None, str | None]:
        """提交回测，返回 (backtest_id, error_msg)。"""
        try:
            normalized_freq = "day" if frequency == "daily" else frequency
            submit_result = self._request(
                http_run_backtest,
                strategy_id=strategy_id,
                start_date=start_date,
                end_date=end_date or None,
                capital=float(capital) if capital else None,
                frequency=normalized_freq,
                use_credit=use_credit,
            )
            backtest_id = str(submit_result.get("id", "") or submit_result.get("list_id", ""))
            if not backtest_id:
                return None, f"回测提交失败: {submit_result}"
            self._log.info(f"[HTTP] ✓ 回测已提交，ID: {backtest_id}，开始监控...")
            return backtest_id, None
        except Exception as e:
            return None, f"回测提交异常: {e}"

    def poll_backtest(self, backtest_id: str, *, max_wait: int = 0,
                      poll_fail_grace: int = 120) -> str | None:
        """轮询回测状态直到完成（state=2），返回 error_msg（None 表示成功）。

        状态机：state=0 排队 -> state=1 运行 -> state=2 完成 -> state=3 失败
        与浏览器行为一致：state=2 立即返回，不等数据写入完成。

        超时策略（健康度看门狗，而非墙钟硬超时）：
        - 只要每次轮询能拿到合法状态（排队/运行/完成/失败）就视为健康，一直等，不超时。
        - 只有轮询本身连续失败（网络/接口异常）累计超过 poll_fail_grace 秒，才判"连接中断"退出。
        - max_wait 为可选墙钟安全阀：<=0（默认）表示不限；>0 时超过则按墙钟超时退出。
        """
        import time as _time

        monitor_start = _time.time()
        last_ok = monitor_start          # 上次成功轮询时刻（失败看门狗基准）
        consecutive_fail = 0
        consecutive_unknown_state = 0    # 未知 state（None/未识别值）连续出现次数
        unknown_state_cap = 10           # 连续 10 次未知 state 视为平台异常，强制退出
        offset = 0
        state_names = {"0": "排队中", "1": "运行中", "2": "已完成", "3": "失败", "4": "已取消"}
        last_runtime_info = ""

        while max_wait <= 0 or (_time.time() - monitor_start) < max_wait:
            try:
                resp = self._request(
                    http_get_backtest_result, backtest_id, offset=offset,
                )
                # 轮询成功：重置失败看门狗
                last_ok = _time.time()
                consecutive_fail = 0

                data = resp.get("data", {}) if isinstance(resp, dict) else {}
                state = data.get("state")

                elapsed = int(_time.time() - monitor_start)
                state_name = state_names.get(state, state)

                if state == "3" or data.get("inner_error"):
                    self._log.info(f"[HTTP] ✗ 回测执行失败")
                    error_resp = self._request(
                        http_get_backtest_logs, backtest_id, error=True,
                    )
                    error_logs = "\n".join(error_resp.get("logs", []))
                    return f"回测执行失败:\n{error_logs}"

                if state == "2":
                    self._log.info(f"[HTTP] ✓ 回测完成，耗时 {elapsed}秒")
                    return None

                if state in ("0", "1"):
                    # 已知 state 重置未知计数器
                    consecutive_unknown_state = 0
                    # 获取运行时信息（每 5 秒查询一次，避免频繁请求）
                    if elapsed > 0 and elapsed % 5 < 2:
                        try:
                            runtime = self._request(
                                http_get_backtest_runtime_info, backtest_id,
                            )
                            runtime_data = runtime.get("data", {}) if isinstance(runtime, dict) else {}
                            platform_elapsed = runtime_data.get("untilNowSec", "")
                            if platform_elapsed and platform_elapsed != last_runtime_info:
                                last_runtime_info = platform_elapsed
                                self._log.info(f"[HTTP] 状态: {state_name} (平台运行: {platform_elapsed})")
                            else:
                                self._log.info(f"[HTTP] 状态: {state_name} (已等待 {elapsed}秒)")
                        except Exception:
                            self._log.info(f"[HTTP] 状态: {state_name} (已等待 {elapsed}秒)")
                    else:
                        self._log.info(f"[HTTP] 状态: {state_name} (已等待 {elapsed}秒)")
                    offset += 1
                    _time.sleep(2)
                    continue

                if state == "4":
                    # 用户在平台上主动取消回测，非错误
                    self._log.info(f"[HTTP] 回测已被用户取消")
                    return f"回测已取消（backtest_id={backtest_id}）"

                # 未知 state（None / 未识别值）：不当终止处理，继续轮询
                # 连续出现超过上限则视为平台异常强制退出
                consecutive_unknown_state += 1
                if consecutive_unknown_state >= unknown_state_cap:
                    return (
                        f"未知 state: {state}"
                        f"（连续 {consecutive_unknown_state} 次，疑似平台异常，"
                        f"backtest_id={backtest_id}）"
                    )
                self._log.warning(
                    f"[HTTP] 未知 state: {state}"
                    f"（第 {consecutive_unknown_state}/{unknown_state_cap} 次），继续轮询"
                )
                _time.sleep(5)
                continue
            except Exception:
                # 轮询本身失败：只有连续失败超过 grace 才判连接中断，
                # 期间偶发失败（拿不到状态）不打断——后端可能仍在正常跑。
                consecutive_fail += 1
                fail_elapsed = int(_time.time() - last_ok)
                self._log.warning(
                    f"[HTTP] 轮询失败第 {consecutive_fail} 次（连续 {fail_elapsed}s 无响应），重试…"
                )
                if _time.time() - last_ok > poll_fail_grace:
                    return (
                        f"回测轮询连续失败，累计约 {fail_elapsed}s 无响应，判定连接中断"
                        f"（backtest_id={backtest_id}，可稍后用 jqcli backtest 查看平台结果）"
                    )
                _time.sleep(min(5, 2 + consecutive_fail))  # 失败退避

        return f"回测超时（超过 {max_wait} 秒）"


    def fetch_backtest_result(self, backtest_id: str, *, start_date: str = "", end_date: str = "") -> tuple[Any | None, Any | None, str | None]:
        """获取回测完整结果，返回 (result_obj, result_dict, error_msg)。

        start_date / end_date 透传自命令行参数，直接用作 timestamps，
        避免从 API 返回的 benchmark 时间序列推导时被长周期截断。
        """
        try:
            result_api = self.get_backtest_result(backtest_id, start_date=start_date, end_date=end_date)
            if result_api.success:
                backtest_result_obj = result_api.data
                result_dict = backtest_result_obj.to_dict() if hasattr(backtest_result_obj, "to_dict") else backtest_result_obj
                return backtest_result_obj, result_dict, None
            else:
                return None, None, result_api.error
        except Exception as e:
            return None, None, str(e)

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
        use_credit: bool = False,
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """运行回测（纯 HTTP）- 给 backtest run 使用。

        组合：resolve_strategy_id → upload_code → submit_backtest → poll_backtest → fetch_backtest_result

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        # 1. 查找或创建策略
        strategy_id, err = self.resolve_strategy_id(name)
        if err:
            return None, None, None, err

        # 2. 上传代码
        upload_result = self.upload_code(strategy_id, file_path)
        if not upload_result.success:
            return None, None, None, f"上传策略代码失败: {upload_result.error}"

        # 3-5. 提交 → 轮询 → 获取结果
        return self._submit_poll_fetch(
            strategy_id, start_date, end_date, capital, frequency,
            use_credit=use_credit,
        )

    def run_strategies(
        self,
        name: str,
        *,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
        use_credit: bool = False,
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """运行策略回测（纯 HTTP）- 给 strategies run 使用。

        组合：_find_strategy_id → submit_backtest → poll_backtest → fetch_backtest_result
        （不上传代码，直接用平台已有的代码）

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        # 1. 查找策略（不存在则报错，不自动创建）
        strategy_id = self._find_strategy_id(name)
        if not strategy_id:
            return None, None, None, f"策略 '{name}' 不存在，请先用 strategies create 创建"

        # 2-4. 提交 → 轮询 → 获取结果（复用小方法）
        return self._submit_poll_fetch(
            strategy_id, start_date, end_date, capital, frequency,
            use_credit=use_credit,
        )

    def upload_code(self, strategy_id: str, file_path: str) -> ApiResult:
        """上传本地代码到平台（纯 HTTP）- 小方法，可独立调用"""
        self._log.info(f"[HTTP] 替换策略代码...")
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                code = f.read()
        except Exception as e:
            return ApiResult.err(f"读取本地文件失败: {e}", operation="upload_code")
        result = self._upload_code(strategy_id, code)
        if result.success:
            self._log.info(f"[HTTP] ✓ 代码替换成功")
        return result

    def _submit_poll_fetch(
        self,
        strategy_id: str,
        start_date: str,
        end_date: str,
        capital: int,
        frequency: str,
        use_credit: bool = False,
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """提交回测 → 轮询状态 → 获取结果（纯 HTTP）

        run_backtest 和 run_strategies 共用的小方法。

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
        """
        # 1. 提交回测
        backtest_id, err = self.submit_backtest(
            strategy_id, start_date=start_date, end_date=end_date,
            capital=capital, frequency=frequency, use_credit=use_credit,
        )
        if err:
            return None, None, None, err

        # 2. 轮询状态
        err = self.poll_backtest(backtest_id)
        if err:
            return backtest_id, None, None, err

        # 3. 获取结果（fetch_backtest_result 返回 3 值，需拼上 backtest_id）
        result_obj, result_dict, err = self.fetch_backtest_result(backtest_id, start_date=start_date, end_date=end_date)
        return backtest_id, result_obj, result_dict, err

    def get_backtest_result(self, backtest_id: str, *, start_date: str = "", end_date: str = "") -> ApiResult:
        """获取回测结果（纯 HTTP）

        start_date / end_date 透传自命令行参数，直接用作 timestamps，
        避免从 benchmark 时间序列推导时被长周期截断。
        """
        try:
            stats_payload = self._request(http_get_backtest_stats, backtest_id)
            result_payload = self._request(http_get_backtest_result, backtest_id)

            raw_metrics = {} if not isinstance(stats_payload, dict) else stats_payload.get("metrics", {})
            metrics = raw_metrics if isinstance(raw_metrics, dict) else {}

            # 核心指标全为 None 说明回测可能失败，尝试获取错误日志
            core_keys = ("algorithm_return", "annual_algo_return", "sharpe", "max_drawdown")
            if all(metrics.get(k) is None for k in core_keys):
                try:
                    error_payload = self._request(
                        http_get_backtest_logs, backtest_id, error=True,
                    )
                    if isinstance(error_payload, dict):
                        logs = error_payload.get("logs", [])
                        if logs:
                            error_log = "\n".join(str(l) for l in logs)
                            return ApiResult.err(
                                f"回测失败\n错误日志:\n{error_log}",
                                operation="get_backtest_result",
                                backtest_id=backtest_id,
                            )
                except Exception:
                    pass
                return ApiResult.err(
                    f"HTTP 请求失败: metrics 核心指标全为 None，错误日志获取失败",
                    operation="get_backtest_result",
                    backtest_id=backtest_id,
                )

            # 解析 result_payload 结构
            result_data: dict[str, Any] = {}
            if isinstance(result_payload, dict):
                data = result_payload.get("data", {})
                if isinstance(data, dict):
                    result_data = data.get("result", {})

            # 时间范围优先用命令行参数，不受 API 返回数据截断影响
            start_time_str = start_date or ""
            end_time_str = end_date or ""
            # 命令行未提供时从 benchmark 时间戳推导（向后兼容非 CLI 调用路径）
            if not start_time_str or not end_time_str:
                benchmark = result_data.get("benchmark", {})
                time_arr = benchmark.get("time", []) if isinstance(benchmark, dict) else []
                if time_arr and len(time_arr) >= 2:
                    from datetime import datetime
                    first_ts = time_arr[0] / 1000
                    last_ts = time_arr[-1] / 1000
                    if not start_time_str:
                        start_time_str = datetime.fromtimestamp(first_ts).strftime("%Y-%m-%d")
                    if not end_time_str:
                        end_time_str = datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d")

            # 提取交易记录
            raw_trades: list[dict[str, Any]] = result_data.get("trades", []) if isinstance(result_data, dict) else []
            trades = []
            for row in raw_trades:
                if not isinstance(row, dict):
                    continue
                trades.append({
                    "date": row.get("date", ""),
                    "time": row.get("time", ""),
                    "security": row.get("security", "") or row.get("stock", ""),
                    "stock": row.get("stock", ""),
                    "side": row.get("transaction", ""),
                    "amount": row.get("amount", ""),
                    "price": row.get("price", ""),
                    "total": row.get("total", ""),
                    "commission": row.get("commission", ""),
                    "gains": row.get("gains", ""),
                })

            # 提取每日持仓
            raw_holdings: list[dict[str, Any]] = result_data.get("daily_position", []) if isinstance(result_data, dict) else []
            holdings = []
            for row in raw_holdings:
                if not isinstance(row, dict):
                    continue
                holdings.append({
                    "date": row.get("date", ""),
                    "security": row.get("security", ""),
                    "name": row.get("name", ""),
                    "amount": row.get("amount", ""),
                    "cost": row.get("cost", ""),
                    "current_value": row.get("current_value", ""),
                })

            # 提取图表数据（portfolio values + benchmark values）
            chart_data: dict[str, Any] = {"dates": [], "portfolio_values": [], "benchmark_values": []}
            if isinstance(result_data, dict):
                portfolio = result_data.get("portfolio", {})
                benchmark = result_data.get("benchmark", {})
                if isinstance(portfolio, dict) and isinstance(benchmark, dict):
                    time_arr = benchmark.get("time", [])
                    portfolio_vals = portfolio.get("value", []) or portfolio.get("values", [])
                    benchmark_vals = benchmark.get("value", []) or benchmark.get("values", [])
                    if time_arr and (portfolio_vals or benchmark_vals):
                        chart_data = {
                            "dates": time_arr,
                            "portfolio_values": portfolio_vals or [],
                            "benchmark_values": benchmark_vals or [],
                        }

            # 提取 frequency 和 capital
            frequency = None
            capital = None
            if isinstance(stats_payload, dict):
                if stats_payload.get("frequency"):
                    frequency = str(stats_payload.get("frequency"))
                if stats_payload.get("baseCapital"):
                    capital = str(stats_payload.get("baseCapital"))

            backtest_result = {
                "backtest_id": backtest_id,
                "status": "回测完成",
                "basic": {
                    "total_return": metrics.get("algorithm_return"),
                    "annualized_return": metrics.get("annual_algo_return"),
                    "benchmark_return": metrics.get("benchmark_return"),
                    "alpha": metrics.get("alpha"),
                    "beta": metrics.get("beta"),
                    "sharpe_ratio": metrics.get("sharpe"),
                    "sortino_ratio": metrics.get("sortino"),
                    "max_drawdown": metrics.get("max_drawdown"),
                    "volatility": metrics.get("volatility"),
                    "win_rate": metrics.get("win_rate"),
                },
                "timestamps": {
                    "start_time": start_time_str,
                    "end_time": end_time_str,
                },
                "trades": trades,
                "holdings": holdings,
                "chart_data": chart_data,
                "frequency": frequency,
                "capital": capital,
            }
            from api.models import dict_to_backtest_result
            return ApiResult.ok(dict_to_backtest_result(backtest_result), backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_result", backtest_id=backtest_id)

    def get_backtest_trades(self, backtest_id: str) -> ApiResult:
        """获取回测交易记录（纯 HTTP）

        调 /algorithm/backtest/transactionInfo 拿真实逐笔成交
        （聚宽后端只有这个端点暴露按笔明细，/result 端点只给时间序列聚合）
        """
        try:
            payload = self._request(http_get_backtest_transactions, backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_trades", backtest_id=backtest_id)

        if not isinstance(payload, dict):
            return ApiResult.err("接口返回异常", operation="get_backtest_trades", backtest_id=backtest_id)

        raw = payload.get("transactions", []) if isinstance(payload, dict) else []
        trades: list[TradeRecord] = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            # transactionInfo 字段（实测）：
            # date, time, security(类型), stock(名称+代码), transaction(买/卖),
            # amount(带单位"9200股"), price, total, gains, commission,
            # status(成交状态), type(委托类型), orderAmount, limitPrice, matchTime
            stock = str(row.get("stock", ""))
            symbol = _extract_symbol(stock)
            name = _extract_name(stock)
            trades.append(dict_to_trade_record({
                "date": row.get("date", ""),
                "symbol": symbol,
                "name": name,
                "side": row.get("transaction", ""),
                "amount": row.get("amount", ""),
                "price": row.get("price", ""),
                "commission": row.get("commission", ""),
            }))
        return ApiResult.ok(trades, backtest_id=backtest_id, count=len(trades))

    def get_backtest_positions(self, backtest_id: str) -> ApiResult:
        """获取回测每日持仓（纯 HTTP）

        调 /algorithm/backtest/positionInfo 拿每日持仓数据
        （HAR 实测浏览器点击"每日持仓"tab 时调此端点，position 列表含 date/stock/amount/price/value 等）
        """
        try:
            payload = self._request(http_get_backtest_position_info, backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_positions", backtest_id=backtest_id)

        if not isinstance(payload, dict):
            return ApiResult.err("接口返回异常", operation="get_backtest_positions", backtest_id=backtest_id)

        raw = payload.get("positions", []) if isinstance(payload, dict) else []
        holdings: list[DailyHolding] = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            # positionInfo 字段（实测）：
            # date, security(类型="股票"), stock(名称+代码), amount, price, value,
            # gain, avgCost, holdCost, dailyGains, gainPercentStr, closeableAmount, side
            stock = str(row.get("stock", ""))
            symbol = _extract_symbol(stock)
            name = _extract_name(stock)
            holdings.append(dict_to_daily_holding({
                "date": row.get("date", ""),
                "symbol": symbol,
                "name": name,
                "amount": row.get("amount", ""),
                "cost": row.get("avgCost", "") or row.get("holdCost", ""),
                "current_value": row.get("value", ""),
            }))
        return ApiResult.ok(holdings, backtest_id=backtest_id, count=len(holdings))

    def get_backtest_statistics(self, backtest_id: str) -> ApiResult:
        """获取回测统计指标（纯 HTTP）"""
        try:
            payload = self._request(http_get_backtest_stats, backtest_id)
            return ApiResult.ok(payload, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_statistics")

    def get_backtest_detail(self, backtest_id: str) -> ApiResult:
        """获取回测详情（纯 HTTP）"""
        try:
            payload = self._request(http_get_backtest, backtest_id)
            return ApiResult.ok(payload, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_detail")

    def get_backtest_logs(
        self,
        backtest_id: str,
        offset: int = 0,
        error: bool = False,
        all_items: bool = True,
        max_pages: int = 50,
    ) -> ApiResult:
        """获取回测日志（纯 HTTP）"""
        try:
            payload = self._request(
                http_get_backtest_logs, backtest_id,
                offset=offset, error=error, all_items=all_items, max_pages=max_pages,
            )
            return ApiResult.ok(payload, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_logs")

    def get_backtest_error(self, backtest_id: str) -> ApiResult:
        """获取失败回测的错误日志（纯 HTTP）"""
        try:
            payload = self._request(http_get_backtest_logs, backtest_id, error=True, all_items=True)
            logs = payload.get("logs", [])
            error_text = "\n".join(logs)
            return ApiResult.ok(error_text, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_backtest_error")

    def delete_backtest_record(self, backtest_id: str, compile_only: bool = False) -> ApiResult:
        """删除回测记录（纯 HTTP）"""
        try:
            self._request(http_delete_backtest_record, backtest_id, compile_only=compile_only)
            return ApiResult.ok(True, backtest_id=backtest_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="delete_backtest_record")

    def cancel_backtest(self, backtest_id: str) -> ApiResult:
        """取消正在运行的回测（HTTP）

        流程（实测 trace 2026-07-06）：
        1. GET /algorithm/backtest/detail?backtestId=<id> 拿 window.tokenData.value
        2. POST /algorithm/index/cancel?ajax=1
           body: backtestId=<id>&ajax=1&token=<80 hex>
           headers: Referer: <detail URL>, X-Requested-With: XMLHttpRequest
        """
        try:
            from transport.backtest import cancel_backtest_via_http
            result = cancel_backtest_via_http(self._http, backtest_id)
            return ApiResult.ok(
                result,
                backtest_id=backtest_id,
                until_now_sec=result.get("until_now_sec", ""),
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 取消回测失败: {e}",
                operation="cancel_backtest",
                backtest_id=backtest_id,
            )

    def list_backtests(
        self,
        strategy_name: str,
        status: str = "all",
        limit: int = 50,
        all_items: bool = False,
        compile_only: bool = False,
    ) -> ApiResult:
        """列出指定策略的回测记录（纯 HTTP）"""
        if not strategy_name:
            return ApiResult.err("策略名称不能为空", operation="list_backtests")
        try:
            # 复用 _find_strategy_id 查找
            strategy_id = self._find_strategy_id(strategy_name)
            if not strategy_id:
                return ApiResult.err(f"未找到策略: {strategy_name}", operation="list_backtests")
            payload = self._request(
                http_list_backtests, strategy_id=strategy_id,
                status=status, limit=limit, all_items=all_items, compile_only=compile_only,
            )
            items = payload.get("items", [])
            return ApiResult.ok(items, strategy_name=strategy_name, count=len(items))
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="list_backtests")

    def get_strategy_history(self, strategy_name: str) -> ApiResult:
        """获取策略的回测历史（纯 HTTP）"""
        try:
            # 复用 _find_strategy_id 查找
            strategy_id = self._find_strategy_id(strategy_name)
            if not strategy_id:
                return ApiResult.err(f"未找到策略: {strategy_name}", operation="get_strategy_history")

            # 获取回测列表
            backtests_payload = self._request(http_list_backtests, strategy_id=strategy_id, all_items=True)
            records = []
            for item in backtests_payload.get("items", []):
                record = dict_to_backtest_history_record({
                    "backtest_id": item.get("id", ""),
                    "created_at": item.get("submitted_at", ""),
                    "time_range": f"{item.get('start_date', '')} - {item.get('end_date', '')}",
                    "capital": int(item.get("capital", 0) or 0),
                    "status": item.get("status", ""),
                    "return": item.get("metrics", {}).get("algorithm_return", ""),
                    "max_drawdown": item.get("metrics", {}).get("max_drawdown", ""),
                    "frequency": item.get("frequency", ""),
                })
                records.append(record)
            return ApiResult.ok(records, strategy_name=strategy_name, count=len(records))
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_strategy_history")

    def list_all_backtests(self, limit: int = 10) -> ApiResult:
        """HTTP 模式抓聚宽平台最近 N 条回测(默认 10 条)

        三阶段请求:
        1. GET /algorithm/backtest/all 页面 → 解析 window.tokenData.value 拿 token
        2. GET /algorithm/backtest/items?page=1&limit=N&token=... → 基础列表
        3. POST /algorithm/backtest/statsList?backtestIds=...&ajax=1 → 每条详细 stats

        合并 items + stats 返回 18 列 dict list。
        """
        import json
        from transport.backtest import _CANCEL_TOKEN_RE

        try:
            # 1. 拿 token
            all_html = self._http.get_text("/algorithm/backtest/all")
            m = _CANCEL_TOKEN_RE.search(all_html)
            if not m:
                return ApiResult.err(
                    "无法从 /algorithm/backtest/all 页面提取 window.tokenData.value "
                    "(页面结构可能已变,需要重新 trace)",
                    operation="list_all_backtests",
                )
            token = m.group(1)

            # 2. items 基础列表
            items_text = self._http.get_text(
                "/algorithm/backtest/items",
                params={"page": "1", "limit": str(limit), "token": token},
            )
            items_payload = json.loads(items_text)
            items = items_payload.get("data", {}).get("list", []) or []

            if not items:
                return ApiResult.ok([], count=0, limit=limit)

            # 3. statsList 详细指标(批请求)
            # 注意: backtestIds 必须在 URL query 里,放 body 会 400
            ids = [it["backtestId"] for it in items]
            stats_payload = self._http.post(
                "/algorithm/backtest/statsList",
                params={"backtestIds": ",".join(ids), "ajax": "1"},
                data={"ajax": "1", "token": token},
                headers={"Referer": f"{self._http.api_base}/algorithm/backtest/all"},
            )
            stats_data = (stats_payload.get("data") or []) if isinstance(stats_payload, dict) else []
            stats_by_id = {s["backtestId"]: s for s in stats_data}

            # 4. 合并
            merged = [self._merge_item(it, stats_by_id.get(it["backtestId"], {})) for it in items]
            return ApiResult.ok(merged, count=len(merged), limit=limit)
        except Exception as e:
            return ApiResult.err(f"HTTP 抓取全量回测失败: {e}", operation="list_all_backtests")

    @staticmethod
    def _merge_item(item: dict, stats_entry: dict) -> dict:
        """合并 items 单条 + statsList 单条 stats → 18 列 dict"""
        stat = stats_entry.get("stat") or {}
        capital_str = str(item.get("baseCapital", "")).replace(",", "")
        try:
            capital = int(capital_str) if capital_str else None
        except (ValueError, TypeError):
            capital = capital_str or None

        def _pct(v):
            """接口原值(小数) → 百分数字符串,如 0.1643 → 16.43%"""
            if v is None or v == "":
                return "-"
            try:
                vf = float(v)
                return f"{vf * 100:.2f}%"
            except (ValueError, TypeError):
                return str(v)

        def _signed_pct(v):
            """带正负号的百分比(收益/超额)"""
            s = _pct(v)
            if s == "-":
                return s
            try:
                vf = float(v) * 100
                return f"+{vf:.2f}%" if vf >= 0 else f"{vf:.2f}%"
            except (ValueError, TypeError):
                return s

        return {
            "backtest_id": item.get("backtestId", ""),
            "strategy_name": item.get("name", ""),
            "created_at": item.get("addTime", ""),
            "time_range": f"{item.get('startTime', '')} ~ {item.get('endTime', '')}",
            "capital": capital,
            "duration": stats_entry.get("usedSec", "-"),
            "frequency": item.get("frequency", ""),
            "algo_return": _signed_pct(stat.get("algorithm_return")),
            "benchmark_return": _pct(stat.get("benchmark_return")),
            "max_drawdown": _pct(stat.get("max_drawdown")),
            "sharpe_ratio": str(stat.get("sharpe", "-")) if stat.get("sharpe") is not None else "-",
            "excess_return": _signed_pct(stat.get("excess_return")),
            "daily_excess": stat.get("avg_excess_return", "-") or "-",
            "excess_to_maxdd": stat.get("excess_return_max_drawdown", "-") or "-",
            "excess_to_sharpe": stat.get("excess_return_sharpe", "-") or "-",
            "status": item.get("statusText", ""),
            "python_version": f"Python{item.get('version', '')}",
        }

    # ========== 社区 ==========

    def list_community_posts(
        self,
        page_size: int = 50,
        max_pages: int | None = None,
        until: str | None = None,
        list_type: int = 1,
        tags: str = "",
        since_id: str | None = None,
    ) -> ApiResult:
        """列出社区最新帖子（纯 HTTP）"""
        try:
            payload = self._request(
                http_list_latest_posts,
                page_size=page_size,
                max_pages=max_pages,
                until=until,
                list_type=list_type,
                tags=tags,
                since_id=since_id,
            )
            return ApiResult.ok(payload, count=len(payload.get("items", [])))
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="list_community_posts")

    def get_community_post_detail(
        self,
        post_id: str,
        reply_page: int = 1,
        reply_pages: int = 1,
        all_replies: bool = False,
        with_backtest_stats: bool = False,
    ) -> ApiResult:
        """获取社区帖子详情（纯 HTTP）"""
        try:
            payload = self._request(
                http_get_post_detail,
                post_id,
                reply_page=reply_page,
                reply_pages=reply_pages,
                all_replies=all_replies,
                with_backtest_stats=with_backtest_stats,
            )
            return ApiResult.ok(payload, post_id=post_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="get_community_post_detail")

    def clone_community_strategy(
        self,
        post_id: str,
        backtest_id: str | None = None,
        reply_id: str | None = None,
        check_only: bool = False,
    ) -> ApiResult:
        """克隆社区策略（纯 HTTP）"""
        try:
            if check_only:
                payload = self._request(
                    http_check_strategy_clone,
                    post_id,
                    backtest_id=backtest_id,
                    reply_id=reply_id,
                )
                payload["execute"] = False
            else:
                payload = self._request(
                    http_clone_strategy,
                    post_id,
                    backtest_id=backtest_id,
                    reply_id=reply_id,
                )
                payload["execute"] = True
            return ApiResult.ok(payload, post_id=post_id)
        except Exception as e:
            return ApiResult.err(f"HTTP 请求失败: {e}", operation="clone_community_strategy")

    # ========== 积分（HTTP：签到 + 阅读文章）==========

    def run_score_task(self) -> ApiResult:
        """执行积分任务（签到 + 阅读文章），纯 HTTP 实现

        流程与浏览器版一致，只是把 DOM 操作换成接口调用：

        1. 先 GET 积分页建立页面上下文——聚宽会校验请求来源，缺少该页面
           上下文时 ``getTaskInfo`` 直接返回 ``code=20000「不合法的请求方式」``
        2. ``getTaskInfo`` 读任务列表：``login``=签到，``post_view``=浏览社区文章
        3. 领取走 ``receiveCredits``：``token`` + ``appSecret``（token 三段重排后
           取 md5）+ ``ruleKey`` + 滑块验证码 ``valideCode``
        """
        from core import slider

        missing = slider.check_dependencies()
        if missing:
            return ApiResult.err(
                f"积分任务需要滑块求解依赖: {missing}", operation="run_score_task"
            )

        try:
            # 1. 建立积分页上下文（浏览器里是页面导航）
            self._http.get_text("/view/user/floor?type=creditsdesc")
            time.sleep(random.uniform(0.3, 0.8))

            tasks = self._fetch_score_tasks()
            if tasks is None:
                return ApiResult.err("读取积分任务列表失败", operation="run_score_task")

            available_before, total_before = self._fetch_score_amounts()

            # 2. 签到
            checkin_done = self._run_checkin(tasks)
            # 3. 阅读社区文章
            reading_done = self._run_reading(tasks)

            time.sleep(random.uniform(0.4, 0.9))
            available_after, total_score = self._fetch_score_amounts()
            # 领奖抬升的是总积分，用它算增量（可用积分可能被消耗过）
            gain = max(0, total_score - total_before)

            result = ScoreTaskResult(
                checkin_done=checkin_done,
                reading_done=reading_done,
                gain_score=gain,
                total_score=total_score,
            )
            return ApiResult.ok(
                result,
                checkin_done=checkin_done,
                reading_done=reading_done,
                gain_score=gain,
                available=available_after,
                total=total_score,
            )
        except (ApiError, NetworkError) as e:
            return ApiResult.err(f"积分任务执行失败: {e}", operation="run_score_task")
        except Exception as e:  # 积分任务属旁路功能，异常不应中断主流程
            return ApiResult.err(f"积分任务执行失败: {e}", operation="run_score_task")

    _SCORE_PAGE = "/view/user/floor?type=creditsdesc"

    def _fetch_score_tasks(self) -> dict | None:
        """读取积分任务列表，失败返回 None"""
        resp = self._http.get(
            "/credits/task/getTaskInfo",
            _accept_kind="axios",
            headers={"Referer": f"{self._http.api_base}{self._SCORE_PAGE}"},
        )
        if not isinstance(resp, dict) or resp.get("code") != "00000":
            return None
        data = resp.get("data") or {}
        tasks = data.get("taskList") or {}
        return tasks if isinstance(tasks, dict) else {}

    def _fetch_score_amounts(self) -> tuple[int, int]:
        """读取当前 (可用积分, 总积分)"""
        try:
            resp = self._http.get(
                "/user/account/getUserInfo",
                _accept_kind="axios",
                headers={"Referer": f"{self._http.api_base}{self._SCORE_PAGE}"},
            )
            data = (resp or {}).get("data") or {}
            return int(data.get("amount") or 0), int(data.get("totalAmount") or 0)
        except (TypeError, ValueError, ApiError, NetworkError):
            return 0, 0

    @staticmethod
    def _task_pending(tasks: dict, key: str) -> bool:
        """任务是否还需要处理。

        浏览器实测：`login`（签到）项**只在签到成功后才会出现在 taskList 里**，
        未签到时该键完全缺失。所以"缺失"必须视为"未完成"，否则会谎报已完成。
        """
        task = tasks.get(key)
        if not isinstance(task, dict):
            return True
        try:
            return int(task.get("status") or 0) != 1
        except (TypeError, ValueError):
            return True

    def _run_checkin(self, tasks: dict) -> bool:
        """签到：login 已完成才跳过；缺失（未签到）或未完成则领取"""
        if not self._task_pending(tasks, "login"):
            return True
        ok, msg = self._claim_credits("login")
        if not ok:
            self._log.warning(f"[HttpTransport] 签到失败: {msg}")
        return ok

    def _run_reading(self, tasks: dict) -> bool:
        """阅读文章领积分：先真实浏览一篇文章，再领取。

        浏览器实测（2026-11-28）：必须打开文章**详情页**，前端会发
        ``POST /community/post/postView`` 上报，服务端才把 `post_view`
        置为已完成；只打开社区列表页不会有任何效果。上报失败时不发
        领取请求——那必然被拒，还平白多一条可疑流量。
        """
        task = tasks.get("post_view")
        status = -1
        if isinstance(task, dict):
            try:
                status = int(task.get("status") or 0)
            except (TypeError, ValueError):
                status = -1
        if status == 1:
            return True
        # status==0 表示「已浏览、待领取」——浏览器里这时卡片是「立即领取」，
        # 再浏览一遍纯属多余流量，直接领取即可。
        if status != 0 and not self._browse_community_article():
            self._log.info("[HttpTransport] 未能上报文章浏览，跳过阅读领积分")
            return False
        ok, msg = self._claim_credits("post_view")
        if not ok:
            self._log.warning(f"[HttpTransport] 阅读领积分失败: {msg}")
        return ok

    def _browse_community_article(self) -> bool:
        """真实浏览一篇社区文章：列表 → 详情页 → 上报 postView。

        浏览器实测（2026-11-28）的完整动作与请求::

            GET  /community/post/listV2?limit=20&page=1&cate=3&type=isNew
            GET  /view/community/detail/<postId>
            POST /community/post/postView
                 appKey=<getToken> & appSecret=<三段重排 md5> & postId=<postId>
            → taskList 出现 post_view:{"status":0}（已完成，待领取）

        Returns:
            是否成功上报浏览。False 时调用方不应再发领取请求。
        """
        try:
            raw = self._http.get(
                "/community/post/listV2?limit=20&page=1&cate=3&type=isNew",
                _accept_kind="axios",
                headers={"Referer": f"{self._http.api_base}/view/community/list?listType=1"},
            )
            posts = ((raw or {}).get("data") or {}).get("list") or []
            post_ids = [str(p.get("postId")) for p in posts if p.get("postId")]
            if not post_ids:
                # 退化路径：列表 API 结构变了就从列表页 HTML 里抽
                html = self._http.get_text("/view/community/list?listType=1")
                post_ids = re.findall(r"community/detail/([0-9a-f]{32})", html or "")
            if not post_ids:
                self._log.info("[HttpTransport] 未找到可浏览的社区文章")
                return False

            post_id = random.choice(post_ids[:10])
            detail = f"/view/community/detail/{post_id}"
            self._http.get_text(detail)
            time.sleep(random.uniform(1.0, 2.4))

            token = self._fetch_credit_token()
            if not token:
                return False
            resp = self._http.post(
                "/community/post/postView",
                data={
                    "appKey": token,
                    "appSecret": self._derive_app_secret(token),
                    "postId": post_id,
                },
                _accept_kind="axios",
                headers={"Referer": f"{self._http.api_base}{detail}"},
            )
            code = str((resp or {}).get("code") or "")
            if code not in ("00000", "0"):
                self._log.info(f"[HttpTransport] 上报文章浏览未成功（code={code}）")
                return False
            # 真实阅读停留：浏览器版同样要停留十几秒
            time.sleep(random.uniform(10.0, 16.0))
            return True
        except (ApiError, NetworkError) as e:
            self._log.info(f"[HttpTransport] 浏览社区文章失败: {e}")
            return False

    @staticmethod
    def _credit_result(resp: Any) -> tuple[bool, str]:
        """解释 receiveCredits 的响应。

        浏览器实测：签到成功返回 ``{"code":"00000","data":[]}``；重复领取返回
        ``{"code":"20000","msg":"今日已签到!"}``（业务性拒绝，不是失败）。
        """
        if not isinstance(resp, dict):
            return False, "领取失败"
        code = str(resp.get("code") or "")
        msg = str(resp.get("msg") or "")
        if code == "00000":
            return True, "领取成功"
        if any(k in msg for k in ("已签到", "已领取", "已完成")):
            return True, msg
        return False, msg or "领取失败"

    def _claim_credits(self, rule_key: str) -> tuple[bool, str]:
        """领取某项积分奖励，需要时自动求解滑块验证码"""
        from core import slider

        token = self._fetch_credit_token()
        if not token:
            return False, "获取积分 token 失败"

        # 浏览器实测的字段名是 appKey（不是 token）：appKey=getToken 返回的 token，
        # appSecret=token 三段重排后取 md5，ruleKey=任务键，valideCode=滑块 token
        form = {
            "appKey": token,
            "appSecret": self._derive_app_secret(token),
            "ruleKey": rule_key,
        }
        # 浏览器实测顺序：点击签到/领取 → 先弹滑块 → 通过后**只发一次**
        # receiveCredits（带 valideCode）。不存在"先无验证码试探、失败再重试"，
        # 多发一个必然失败的请求反而是机器人特征。
        referer = f"{self._http.api_base}{self._SCORE_PAGE}"
        solved = slider.solve(self._http, referer=referer, attempts=3)
        if not solved.ok:
            return False, solved.message

        form["valideCode"] = solved.token
        time.sleep(random.uniform(0.4, 1.0))
        resp = self._http.post(
            "/credits/task/receiveCredits",
            data=form,
            _accept_kind="axios",
            headers={"Referer": referer},
        )
        return self._credit_result(resp)

    def _fetch_credit_token(self) -> str:
        """领取积分用的 token"""
        resp = self._http.get("/user/account/getToken", _accept_kind="axios")
        data = (resp or {}).get("data") or {}
        return str(data.get("token") or "")

    @staticmethod
    def _derive_app_secret(token: str) -> str:
        """按前端 fetchSecret 的算法从 token 派生 appSecret

        前端把 token 切成 ``[0,n)`` / ``[n,r)`` / ``[r,end)`` 三段
        （``n = L - floor(2L/3)``、``r = L - floor(L/3)``），
        按「尾段 + 中段 + 头段」重排后取 md5。
        """
        length = len(token)
        if length < 3:
            return hashlib.md5(token.encode("utf-8")).hexdigest()
        n = length - int(length / 3 * 2)
        r = length - int(length / 3)
        shuffled = token[r:] + token[n:r] + token[:n]
        return hashlib.md5(shuffled.encode("utf-8")).hexdigest()

    def query_score(self) -> ApiResult[int]:
        """查询当前可用积分"""
        try:
            resp = self._http.get("/user/account/getUserInfo")
        except Exception as e:
            return ApiResult.err(f"请求失败: {e}", operation="query_score")

        if not resp or not isinstance(resp, dict):
            return ApiResult.err("接口返回异常", operation="query_score")

        if resp.get("status") != "0" or resp.get("code") != "00000":
            msg = resp.get("msg", "未知错误")
            return ApiResult.err(f"查询失败: {msg}", operation="query_score")

        data = resp.get("data")
        if not data or not isinstance(data, dict):
            return ApiResult.err("接口返回数据异常", operation="query_score")

        score = int(data.get("amount", 0))
        total = int(data.get("totalAmount", 0))
        self._log.info(f"可用积分: {score}，总积分: {total}")
        return ApiResult.ok(score, score=score, total=total)

    def check_auth_status(self) -> ApiResult[dict]:
        """通过 getUserInfo 检查认证状态和手机号匹配

        返回 data 带 status 字段,供调用方精确判断:
        - "ok": cookie 有效,业务成功
        - "expired": 聚宽业务失败(code!=00000),通常表示 cookie 已失效
        - "network_error": HTTP 请求失败
        - "invalid_response": 响应格式异常
        """
        try:
            resp = self._http.get("/user/account/getUserInfo")
        except Exception as e:
            return ApiResult.ok({
                "authenticated": False,
                "mode": "http",
                "status": "network_error",
                "reason": f"请求失败: {e}",
            })

        if not resp or not isinstance(resp, dict):
            return ApiResult.ok({
                "authenticated": False,
                "mode": "http",
                "status": "invalid_response",
                "reason": "接口返回异常",
            })

        if resp.get("code") != "00000":
            return ApiResult.ok({
                "authenticated": False,
                "mode": "http",
                "status": "expired",
                "reason": resp.get("msg", "Cookie 已过期或无效"),
            })

        data = resp.get("data", {})
        phone = data.get("mobile", "")
        phone_match = (phone == self._username) if self._username else None

        return ApiResult.ok({
            "authenticated": True,
            "mode": "http",
            "status": "ok",
            "phone": phone,
            "phone_match": phone_match,
            "has_cookie": True,
        })

    # ========== 登录（HTTP 优先，失败可 fallback 浏览器）==========

    def login_with_password(self, username: str, password: str) -> ApiResult[dict]:
        """HTTP 登录聚宽，返回 cookies 和用户信息

        流程：GET /user/login/index → 提取 CSRF token →
              POST /user/login/doLoginByText → 提取 cookies

        注：旧端点 /user/login/doLogin 已被聚宽下线，该路径现在被 Tengine/WAF
        整体拦截（任何 method 都返回 405 + 阿里云盾拦截页），必须走 doLoginByText。
        字段名也由 CyLoginForm[username]/CyLoginForm[pwd] 改为 username/pwd。

        Returns:
            ApiResult[dict]: 成功时 data = {"cookies": [...], "username": "..."}
        """
        # 诊断日志：HTTP 登录被调用（refresh 触发？还是 auth login 命令？）
        # 用于诊断"频繁 HTTP 登录"问题
        jar_names_before = sorted({c.name for c in self._http._client.cookies.jar}) if self._http else []
        self._log.info(
            f"[HttpTransport] login_with_password 开始 (username={username!r}), "
            f"调用前 jar: {jar_names_before}"
        )
        try:
            # 1. 获取登录页 + CSRF token
            # 使用 self._http（ApiClient）的浏览器指纹头，避免独立 httpx.Client 缺少 UA/sec-ch-ua 等
            # _skip_login_check=True：本步就是要主动 GET 登录页，不能被 _is_login_page_response
            # 误判为"OAuth 链走到登录页"（那会抛 NotAuthenticatedError，HTTP 登录走不通）
            html = self._http._send(
                "GET", "/user/login/index",
                follow_redirects=True, _accept_kind="html", _skip_login_check=True,
            ).text
            token = self._extract_login_token(html)
            if not token:
                return ApiResult.err("无法从登录页提取 token", operation="login")

            self._log.info(f"[HttpTransport] 提取到 login token: {token[:8]}...")

            # 反检测：模拟用户阅读表单/输入凭据的时间
            # 真实用户取页面到提交登录之间通常有 1-5 秒间隔
            time.sleep(random.uniform(0.8, 2.5))

            # 2. POST 登录（doLoginByText：jQuery AJAX 风格，token 在 form body）
            form = {
                "username": username,
                "pwd": password,
                "token": token,
            }
            ajax_headers: dict[str, str] = {
                "Referer": f"{self._http.api_base}/user/login/index",
            }
            # 从登录页 Set-Cookie 中提取 _xsrf 用于 X-XSRFToken
            xsrf = self._http._extract_xsrf(self._http.cookie)
            if xsrf:
                ajax_headers["X-XSRFToken"] = xsrf
            resp = self._http._send(
                "POST", "/user/login/doLoginByText",
                data=form, headers=ajax_headers, follow_redirects=True,
                # 登录 POST 之后 response.url 仍是 /user/login/doLoginByText（含 /user/login），
                # 会被 _is_login_page_response 误判为"未认证"，跳过登录页检测
                _skip_login_check=True,
            )

            try:
                payload = resp.json()
            except ValueError:
                return ApiResult.err("登录接口返回了无效 JSON", operation="login")

            code = payload.get("code", "")
            # 105：聚宽风控要求先过滑块验证。求解器走纯 HTTP（取图 → 还原 → 模板匹配
            # → 提交 axisX），拿到 valideCode 后重放同一次登录请求。
            if str(code) == "105":
                payload = self._retry_login_with_slider(
                    form=form, headers=ajax_headers, payload=payload
                )
                code = payload.get("code", "")

            if code != "00000":
                msg = payload.get("msg") or "登录失败"
                error = payload.get("error")
                if isinstance(error, dict):
                    error = "；".join(str(v) for v in error.values() if v)
                if error:
                    msg = f"{msg}: {error}"
                if str(code) == "105":
                    msg = f"{msg}（滑块验证未通过，可重试或改用 jqcli --browser auth login）"
                self._log.warning(f"[HttpTransport] HTTP 登录失败: {msg} (code={code})")
                # code != 00000 通常是密码错、账号不存在、账号锁定等用户输入错误，
                # 标记 is_user_error 让 dispatcher 不要 fallback 到浏览器（浏览器也救不了密码错）
                return ApiResult.err(
                    msg,
                    operation="login",
                    details={"code": code},
                    is_user_error=True,
                )

            # 3. 提取 cookies（反检测：保留服务端返回的真实元数据，
            #    避免所有 cookie 都是 httpOnly=False/secure=False/sameSite=Lax 这种机器人特征）
            cookies = []
            for cookie in self._http._client.cookies.jar:
                raw_attrs = getattr(cookie, "_rest", {}) or {}
                # SameSite: 服务端未声明时浏览器默认 Lax，httpx 也是 None
                same_site = raw_attrs.get("samesite")
                if same_site is None:
                    same_site = "Lax"
                cookies.append({
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path,
                    "expires": cookie.expires,
                    "httpOnly": raw_attrs.get("httponly") is not None,
                    "secure": bool(getattr(cookie, "secure", False)),
                    "sameSite": same_site,
                })

            self._log.info(f"[HttpTransport] HTTP 登录成功，获取到 {len(cookies)} 个 cookies")
            return ApiResult.ok(
                {"cookies": cookies, "username": username},
                cookies_count=len(cookies),
            )
        except NetworkError as e:
            return ApiResult.err(f"网络请求失败: {e}", operation="login")
        except ApiError as e:
            return ApiResult.err(f"登录请求失败: {e}", operation="login")

    def _retry_login_with_slider(
        self, *, form: dict, headers: dict, payload: dict
    ) -> dict:
        """code=105 时求解滑块验证码并重放登录请求

        聚宽在被判定为异常操作时返回 105，要求表单带 ``valideCode``。
        求解只依赖 HTTP + OpenCV（见 ``core/slider.py``），不需要浏览器。
        求解或重放失败时原样返回首次的 payload，由调用方给出可操作提示。
        """
        from core import slider  # 延迟导入：非积分/非风控场景不必加载 cv2

        missing = slider.check_dependencies()
        if missing:
            self._log.warning(f"[HttpTransport] 登录需要滑块，但求解依赖缺失: {missing}")
            return payload

        referer = f"{self._http.api_base}/user/login/index"
        self._log.info("[HttpTransport] 登录返回 105，尝试 HTTP 求解滑块验证码")
        result = slider.solve(self._http, referer=referer, attempts=2)
        if not result.ok:
            self._log.warning(f"[HttpTransport] 滑块求解失败: {result.message}")
            return payload

        # 反检测：真实用户拖完滑块到点提交之间有短暂停顿
        time.sleep(random.uniform(0.4, 1.1))
        retry_form = dict(form)
        retry_form["valideCode"] = result.token
        try:
            resp = self._http._send(
                "POST", "/user/login/doLoginByText",
                data=retry_form, headers=headers, follow_redirects=True,
                _skip_login_check=True,
            )
            retried = resp.json()
        except (ValueError, ApiError, NetworkError) as exc:
            self._log.warning(f"[HttpTransport] 带 valideCode 重放登录失败: {exc}")
            return payload

        if isinstance(retried, dict) and retried.get("code") == "00000":
            self._log.info(
                f"[HttpTransport] 滑块求解成功（axisX={result.axis_x}，"
                f"score={result.score:.3f}），登录通过"
            )
            return retried
        self._log.warning(f"[HttpTransport] 带 valideCode 重放仍失败: {retried}")
        return retried if isinstance(retried, dict) else payload

    @staticmethod
    def _extract_login_token(html: str) -> str | None:
        """从登录页 HTML 提取 CSRF token"""
        # window.tokenData = { name: 'token', value: 'xxx' }
        m = re.search(
            r"window\.tokenData\s*=\s*\{\s*name\s*:\s*['\"]?token['\"]?\s*,\s*value\s*:\s*['\"]([^'\"]+)",
            html,
        )
        if m:
            return m.group(1)
        # 备用：name="token" value="xxx"
        m = re.search(r"name=[\"']token[\"'][^>]+value=[\"']([^\"']+)", html)
        if m:
            return m.group(1)
        return None

    # ========== 研究环境文件 ==========

    def list_research_files(self, path: str = "") -> ApiResult[list[FileInfo]]:
        """列出研究环境文件（纯 HTTP，uid 自动发现并缓存）"""
        try:
            from transport.research import (
                list_research_files as http_list,
                normalize_file_info,
            )
            uid = self._get_research_uid()
            payload = self._request(http_list, uid=uid, path=path)
            items = [normalize_file_info(it) for it in payload.get("items", [])]
            file_infos = [dict_to_file_info(it) for it in items]
            return ApiResult.ok(
                file_infos,
                path=path,
                count=len(file_infos),
                current_path=payload.get("path", ""),
                last_modified=payload.get("last_modified", ""),
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 请求失败: {e}", operation="list_research_files"
            )

    def create_research_file(
        self, name: str, file_type: str = "notebook"
    ) -> ApiResult[FileInfo]:
        """创建研究环境文件/文件夹（纯 HTTP，uid 自动发现并缓存）"""
        try:
            from transport.research import (
                create_research_file as http_create,
                normalize_file_info,
            )
            uid = self._get_research_uid()
            payload = self._request(
                http_create, uid=uid, name=name, file_type=file_type
            )
            file_info = dict_to_file_info(normalize_file_info(payload))
            return ApiResult.ok(
                file_info, name=name, file_type=file_type
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 请求失败: {e}", operation="create_research_file"
            )

    def rename_research_file(self, old_name: str, new_name: str) -> ApiResult[str]:
        """重命名研究环境文件（纯 HTTP，uid 自动发现并缓存）"""
        try:
            from transport.research import (
                rename_research_file as http_rename,
                normalize_file_info,
            )
            uid = self._get_research_uid()
            payload = self._request(
                http_rename, uid=uid, old_name=old_name, new_name=new_name
            )
            # 保留 PATCH 响应里的新 path/name 供上层验证
            new_path = payload.get("path", "")
            return ApiResult.ok(
                new_name, old_name=old_name, new_name=new_name, path=new_path
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 请求失败: {e}", operation="rename_research_file"
            )

    def delete_research_files(
        self, names: list[str], permanent: bool = False
    ) -> ApiResult[dict]:
        """删除研究环境文件（纯 HTTP，uid 自动发现并缓存）

        - permanent=False：POST /user/{uid}/trash/ 单次请求批量移入回收站
        - permanent=True：每个文件一次 DELETE /user/{uid}/api/contents/{name}，
          任一失败不中断，记录到 details
        """
        try:
            uid = self._get_research_uid()
            from transport.research import (
                trash_research_files as http_trash,
                delete_research_file as http_delete,
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 初始化失败: {e}", operation="delete_research_files"
            )

        details: list[dict[str, Any]] = []

        if not permanent:
            # 移入回收站：trash 接口支持批量，单次请求
            # 走 _request() 确保 _ensure_xsrf 被调用（写操作需要 _xsrf token）
            try:
                self._request(
                    lambda client: http_trash(client=client, uid=uid, names=names),
                )
                for n in names:
                    details.append({"name": n, "ok": True, "action": "trash"})
                return ApiResult.ok(
                    {"deleted": len(names), "failed": 0, "details": details},
                    count=len(names),
                    permanent=False,
                )
            except Exception as e:
                return ApiResult.err(
                    f"移入回收站失败: {e}", operation="delete_research_files"
                )

        # 永久删除：每个文件单独 DELETE，任一失败不影响其他
        # 走 _request() 确保 _ensure_xsrf 被调用（写操作需要 _xsrf token）
        deleted = 0
        failed = 0
        for n in names:
            try:
                self._request(
                    lambda client, name=n: http_delete(client=client, uid=uid, name=name),
                )
                details.append({"name": n, "ok": True, "action": "delete"})
                deleted += 1
            except Exception as e:
                details.append({"name": n, "ok": False, "action": "delete", "error": str(e)})
                failed += 1
        return ApiResult.ok(
            {"deleted": deleted, "failed": failed, "details": details},
            count=len(names),
            permanent=True,
        )

    def download_research_file(self, name: str, save_dir: str = None) -> ApiResult[str]:
        """下载研究环境文件到本地（纯 HTTP，uid 自动发现并缓存）

        GET /user/{uid}/api/contents/{name} 获取文件内容，写入本地文件。
        """
        if save_dir is None:
            save_dir = os.path.join(os.getcwd(), "downloads")

        # 复用 _read_research_content 读取
        read_result = self._read_research_content(name)
        if not read_result.success:
            return ApiResult.err(read_result.error, operation="download_research_file")

        content = read_result.data["content"]
        file_type = read_result.data["file_type"]
        file_name = read_result.data["file_name"]

        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, file_name)

        try:
            if file_type == "notebook":
                import json as _json
                with open(save_path, "w", encoding="utf-8") as f:
                    _json.dump(content, f, ensure_ascii=False, indent=1)
            else:
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(content or "")
        except Exception as e:
            return ApiResult.err(
                f"写入本地文件失败: {e}", operation="download_research_file"
            )

        content_len = len(content) if isinstance(content, str) else len(str(content))
        return ApiResult.ok(
            save_path, name=name, save_dir=save_dir, size=content_len
        )

    def show_research_file(self, name: str) -> ApiResult[str]:
        """查看研究环境文件内容（不写入本地）

        复用 _read_research_content，格式化后直接返回内容。
        """
        read_result = self._read_research_content(name)
        if not read_result.success:
            return ApiResult.err(read_result.error, operation="show_research_file")

        content = read_result.data["content"]
        file_type = read_result.data["file_type"]

        # notebook 格式化为可读 JSON，其他直接返回
        if file_type == "notebook":
            import json as _json
            text = _json.dumps(content, ensure_ascii=False, indent=1)
        else:
            text = content or ""

        return ApiResult.ok(text, name=name, file_type=file_type, size=len(text))

    def _read_research_content(self, name: str) -> ApiResult[dict]:
        """读取研究环境文件原始内容（小方法，供 download/show 共用）

        Returns:
            ApiResult[dict]: {"content": ..., "file_type": ..., "file_name": ...}
        """
        try:
            from transport.research import download_research_file as http_download
            uid = self._get_research_uid()
            payload = self._request(http_download, uid=uid, name=name)
        except Exception as e:
            return ApiResult.err(
                f"HTTP 请求失败: {e}", operation="_read_research_content"
            )

        content = payload.get("content")
        file_type = payload.get("type", "file")
        file_name = payload.get("name", name.rsplit("/", 1)[-1] if "/" in name else name)
        return ApiResult.ok(
            {"content": content, "file_type": file_type, "file_name": file_name},
            name=name,
        )

    def upload_research_file(self, local_path: str) -> ApiResult[FileInfo]:
        """上传本地文件到研究环境（纯 HTTP，uid 自动发现并缓存）

        读取本地文件 → 判断类型 → PUT /user/{uid}/api/contents/{name}。
        文件存在则覆盖（200），不存在则创建（201）。
        """
        if not os.path.exists(local_path):
            return ApiResult.err(
                f"本地文件不存在: {local_path}", operation="upload_research_file"
            )

        target_name = os.path.basename(local_path)

        try:
            with open(local_path, "r", encoding="utf-8") as f:
                file_content = f.read()
        except UnicodeDecodeError:
            return ApiResult.err(
                "二进制文件暂不支持", operation="upload_research_file"
            )

        ext = os.path.splitext(target_name)[1].lower()
        file_type = "notebook" if ext == ".ipynb" else "file"

        try:
            from transport.research import (
                upload_research_file as http_upload,
                normalize_file_info,
            )
            uid = self._get_research_uid()

            if file_type == "notebook":
                import json as _json
                content: Any = _json.loads(file_content)
                # 补充 Jupyter 所需的 outputs 字段，缺失会导致 HTTP 500
                if isinstance(content, dict):
                    for cell in content.get("cells", []) or []:
                        if isinstance(cell, dict) and "outputs" not in cell:
                            cell["outputs"] = []
            else:
                content = file_content

            payload = self._request(
                http_upload, uid=uid, name=target_name, content=content,
                file_type=file_type,
            )
            file_info = dict_to_file_info(normalize_file_info(payload))
            return ApiResult.ok(
                file_info, name=target_name, local_path=local_path
            )
        except Exception as e:
            return ApiResult.err(
                f"HTTP 请求失败: {e}", operation="upload_research_file"
            )

    def find_backtest_log(
        self,
        strategy_name: str,
        backtest_id: str,
        runtime: str = "",
        start_date: str = "",
        end_date: str = "",
        capital: int | None = None,
    ) -> ApiResult[str | None]:
        """在研究环境 logs/ 目录中查找匹配的回测日志（纯 HTTP）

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

        self._ensure_xsrf()

        result = self.list_research_files("logs")
        if not result.success:
            return ApiResult.err(
                f"列出 logs/ 失败: {result.error}", operation="find_backtest_log"
            )

        # FileInfo → dict（匹配函数需要 dict 格式）
        log_files = [
            {"name": f.name, "last_modified": f.last_modified or ""}
            for f in (result.data or [])
        ]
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
