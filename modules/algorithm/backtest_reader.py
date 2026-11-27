"""
modules.algorithm.backtest_reader - 回测读取

负责：
- get_backtest_status        轮询回测状态
- get_backtest_result         解析回测结果指标
- get_backtest_error_log      提取错误日志
- get_backtest_logs           提取日志
- get_strategy_backtest_history  拉回测列表
- 各种内部解析（_extract_* / _parse_* / _click_tab_and_extract）
依赖：内部自动构造 StrategyLifecycle
"""

import os
import re
import time

from core import paths
from modules.algorithm._base import BasePage
from modules.algorithm.strategy_lifecycle import StrategyLifecycle


def img_dir():
    """截图目录：~/.jqcli/img（回测报错截图含账号与策略信息）。"""
    return paths.img_dir()


class BacktestReader(BasePage):
    """回测读取：status / result / error_log / history + 各种解析"""

    def __init__(self, page, timeout=30):
        super().__init__(page, timeout)
        self._lifecycle = StrategyLifecycle(page, timeout)

    def get_backtest_status(self, backtest_id, refresh=True):
        """获取回测状态。

        Returns:
            dict: {status: "回测完成"/"运行中"/"失败"/"未知", elapsed: "01分22秒"}
        """
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        result = {"status": "未知", "elapsed": ""}

        if refresh:
            backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
            self.page.goto(backtest_url)
            time.sleep(3)

        try:
            status_xpath = "/html/body/div[1]/div/div[1]/div/div[2]/div[1]/div[1]/div[2]/div[2]/span[1]"
            try:
                status_el = self.page.locator(f"xpath={status_xpath}")
                status_text = status_el.text_content().strip()
                if status_text:
                    self._log.info(f"[{ts}] 状态指示器文本: '{status_text}'")
                if status_text:
                    if ("完成" in status_text or "成功" in status_text) and "实际耗时" in status_text:
                        result["status"] = "回测完成"
                        m = re.search(r'(\d+分\d+秒)', status_text)
                        if m:
                            result["elapsed"] = m.group(1)
                        return result
                    if "失败" in status_text or "错误" in status_text:
                        result["status"] = "失败"
                        return result
                    if "运行中" in status_text or "计算中" in status_text:
                        result["status"] = "运行中"
                        m = re.search(r'(\d+分\d+秒)', status_text)
                        if m:
                            result["elapsed"] = m.group(1)
                        return result
                    if "已取消" in status_text or "取消" in status_text:
                        result["status"] = "已取消"
                        return result
            except Exception as e:
                self._log.warning(f"[{ts}] 主方案（硬编码XPath）失败: {e}，将尝试备选方案")

            debug_info = {}

            # 方法0：inprogress-backtest-pane
            try:
                inprogress_pane = self.page.locator(".inprogress-backtest-pane")
                inprogress_class = inprogress_pane.get_attribute("class") or ""
                inprogress_has_hidden = "hidden" in inprogress_class
                debug_info["inprogress_class"] = inprogress_class
                debug_info["inprogress_has_hidden"] = inprogress_has_hidden

                if not inprogress_has_hidden:
                    self._log.debug(f"[{ts}] 状态判断: 运行中 (inprogress 无 hidden)")
                    result["status"] = "运行中"
                    try:
                        status_el_0 = self.page.locator(".status")
                        status_text = status_el_0.text_content().strip()
                        m = re.search(r'(\d+分\d+秒)', status_text)
                        if m:
                            result["elapsed"] = m.group(1)
                    except Exception as e:
                        self._log.debug(f"[{ts}] 提取运行时间失败: {e}")
                    return result
            except Exception as e:
                self._log.warning(f"[{ts}] 方法0（inprogress-backtest-pane）失败: {e}")
                debug_info["inprogress_class"] = "NOT_FOUND"

            # 方法1：backtest-done-pane
            try:
                done_pane = self.page.locator(".backtest-done-pane")
                done_text = done_pane.text_content().strip()
                debug_info["done_text"] = done_text[:60] if done_text else "EMPTY"

                if "回测完成" in done_text:
                    self._log.debug(f"[{ts}] 状态判断: 回测完成 (done_pane)")
                    result["status"] = "回测完成"
                    m = re.search(r'实际耗时[：:]?\s*(\d+分\d+秒)', done_text)
                    if m:
                        result["elapsed"] = m.group(1)
                    return result
                if "失败" in done_text or "错误" in done_text:
                    self._log.debug(f"[{ts}] 状态判断: 失败 (done_pane)")
                    result["status"] = "失败"
                    return result
            except Exception as e:
                self._log.warning(f"[{ts}] 方法1（backtest-done-pane）失败: {e}")
                debug_info["done_text"] = "NOT_FOUND"

            # 方法2：.status div
            try:
                status_el_2 = self.page.locator(".status")
                status_text = status_el_2.text_content().strip()
                debug_info["status_text"] = status_text[:60] if status_text else "EMPTY"

                if "回测完成" in status_text:
                    self._log.debug(f"[{ts}] 状态判断: 回测完成 (status div)")
                    result["status"] = "回测完成"
                    m = re.search(r'实际耗时[：:]?\s*(\d+分\d+秒)', status_text)
                    if m:
                        result["elapsed"] = m.group(1)
                    return result
                if "失败" in status_text or "错误" in status_text:
                    self._log.debug(f"[{ts}] 状态判断: 失败 (status div)")
                    result["status"] = "失败"
                    return result
            except Exception as e:
                self._log.warning(f"[{ts}] 方法2（.status div）失败: {e}")
                debug_info["status_text"] = "NOT_FOUND"

            # 方法3：整页源码兜底
            page_text = self.page.content()
            debug_info["page_len"] = len(page_text)

            if "回测完成" in page_text and "实际耗时" in page_text:
                if debug_info.get("done_text") and "回测完成" in debug_info["done_text"]:
                    self._log.debug(f"[{ts}] 状态判断: 回测完成 (page source)")
                    result["status"] = "回测完成"
                    m = re.search(r'实际耗时[：:]?\s*(\d+分\d+秒)', page_text)
                    if m:
                        result["elapsed"] = m.group(1)
                    return result

            if "运行中" in page_text or "计算中" in page_text:
                self._log.debug(f"[{ts}] 状态判断: 运行中 (page source)")
                result["status"] = "运行中"
                return result

            self._log.warning(f"[{ts}] 所有方案均无法判断状态，debug={debug_info}")
            return result

        except Exception as e:
            self._log.error(f"获取回测状态失败: {e}")
            return result

    def _has_valid_backtest_result(self):
        """检查页面是否有真实的回测结果数据（不是空占位符）"""
        try:
            page_text = self.page.content()
            self._log.debug(f"_has_valid_backtest_result: 页面长度={len(page_text)}")

            try:
                result_container = self.page.locator(".dailybars-results")
                text = result_container.text_content().strip()
                self._log.debug(f"dailybars-results 内容长度: {len(text)}")
                if text and '%' in text and len(text) > 50:
                    if '--' not in text or text.count('%') > text.count('--'):
                        self._log.debug(f"dailybars-results 有真实数据: {text[:60]}...")
                        return True
            except Exception:
                self._log.debug("未找到 dailybars-results 容器")

            try:
                result_container = self.page.locator(".dailybars-results")
                container_text = result_container.text_content()
                if re.search(r'-?\d+\.\d+%', container_text):
                    self._log.debug(f"在结果容器中找到真实百分比: {container_text[:60]}...")
                    return True
            except Exception:
                pass

            key_indicators = [
                ('策略收益', '--'),
                ('年化收益', '--'),
                ('超额收益', '--'),
            ]
            for label, placeholder in key_indicators:
                try:
                    elements = self.page.locator(f"xpath=//*[contains(text(), \"{label}\")]").all()
                    for el in elements:
                        parent = el
                        for _ in range(5):
                            try:
                                parent = parent.locator("xpath=..")
                            except Exception:
                                break
                        parent_text = parent.text_content().strip() if parent else ""
                        if parent_text and placeholder not in parent_text and '%' in parent_text:
                            self._log.debug(f"指标 {label} 有真实数据: {parent_text[:50]}")
                            return True
                except Exception:
                    pass

            self._log.debug("未找到有效结果数据")
            return False
        except Exception as e:
            self._log.debug(f"检查结果数据失败: {e}")
            return False

    def get_backtest_result(self, backtest_id):
        """获取回测结果详情。

        Returns:
            dict: 包含 status / basic / timestamps / frequency / capital / trades / holdings / chart_data
        """
        backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
        self._log.info(f">>> 获取回测结果: {backtest_id}")
        self.page.goto(backtest_url)
        time.sleep(3)

        result = {
            "backtest_id": backtest_id,
            "status": "未知",
            "basic": {},
            "timestamps": {},
            "frequency": None,
            "capital": None,
        }

        try:
            status_result = self.get_backtest_status(backtest_id)
            status = status_result.get("status", "未知")
            result["status"] = status

            if status not in ["回测完成", "已完成", "完成", "成功", "completed", "success"]:
                return result

            try:
                self.page.wait_for_selector("#tab-summaryinfo", timeout=10000)
                summary_area = self.page.locator("#tab-summaryinfo")

                metric_ids = {
                    "total_return": "total_returns",
                    "annualized_return": "year_returns",
                    "excess_return": "excess_return",
                    "benchmark_return": "benchmark_returns",
                    "alpha": "alpha",
                    "beta": "beta",
                    "sharpe_ratio": "sharpe",
                    "sortino_ratio": "sortino",
                    "info_ratio": "information",
                    "volatility": "algorithm_volatility",
                    "benchmark_volatility": "benchmark_volatility",
                    "max_drawdown": "max_drawdown",
                    "win_rate": "win_ratio",
                    "profit_loss_ratio": "profit_loss_ratio",
                    "profit_count": "win_count",
                    "loss_count": "loss_count",
                }

                max_retries = 5
                for retry in range(max_retries):
                    metrics_js = self.page.evaluate("""
                        () => {
                            const metricIds = {
                                "total_return": "total_returns",
                                "annualized_return": "year_returns",
                                "excess_return": "excess_return",
                                "benchmark_return": "benchmark_returns",
                                "alpha": "alpha",
                                "beta": "beta",
                                "sharpe_ratio": "sharpe",
                                "sortino_ratio": "sortino",
                                "info_ratio": "information",
                                "volatility": "algorithm_volatility",
                                "benchmark_volatility": "benchmark_volatility",
                                "max_drawdown": "max_drawdown",
                                "win_rate": "win_ratio",
                                "profit_loss_ratio": "profit_loss_ratio",
                                "profit_count": "win_count",
                                "loss_count": "loss_count",
                            };
                            const result = {};
                            const debug = {};
                            for (const [key, id] of Object.entries(metricIds)) {
                                const el = document.getElementById(id);
                                if (el) {
                                    const text = el.textContent.trim().replace(/%/g, '');
                                    debug[id] = { text: text, exists: true };
                                    if (text && text !== '--') {
                                        result[key] = text;
                                    }
                                } else {
                                    debug[id] = { text: null, exists: false };
                                }
                            }
                            return { metrics: result, debug: debug };
                        }
                    """)
                    if metrics_js:
                        debug_info = metrics_js.get("debug", {})
                        metrics_raw = metrics_js.get("metrics", {})
                        for key, info in debug_info.items():
                            self._log.debug(f"指标 {key}: text='{info.get('text')}', exists={info.get('exists')}")
                        if metrics_raw:
                            for key, value in metrics_raw.items():
                                try:
                                    result["basic"][key] = float(value)
                                except ValueError:
                                    pass
                            self._log.info(f"通过 JS 获取到 {len(result['basic'])} 个指标")
                            break
                        else:
                            self._log.warning(f"第 {retry+1} 次重试：所有指标均为 '--' 或不存在")

                    if not result["basic"]:
                        metric_elem_ids = [
                            "total_returns", "year_returns", "excess_return", "benchmark_returns",
                            "alpha", "beta", "sharpe", "sortino", "information",
                            "algorithm_volatility", "benchmark_volatility", "max_drawdown", "win_ratio",
                            "profit_loss_ratio", "win_count", "loss_count",
                        ]
                        for elem_id in metric_elem_ids:
                            try:
                                el = self.page.locator(f"#{elem_id}")
                                if el.count() > 0:
                                    text = el.first.text_content().strip().replace("%", "")
                                    if text and text != "--":
                                        key_map = {
                                            "total_returns": "total_return", "year_returns": "annualized_return",
                                            "excess_return": "excess_return", "benchmark_returns": "benchmark_return",
                                            "information": "info_ratio",
                                            "algorithm_volatility": "volatility",
                                            "win_ratio": "win_rate",
                                            "win_count": "profit_count",
                                        }
                                        result["basic"][key_map.get(elem_id, elem_id)] = float(text)
                            except Exception:
                                pass
                        if result["basic"]:
                            self._log.info(f"通过 Playwright locator fallback 获取到 {len(result['basic'])} 个指标")
                            break

                    if result["basic"]:
                        break

                    if retry < max_retries - 1:
                        time.sleep(3)

                # 提取时间/频率/资金
                try:
                    setting_locator = self.page.locator(".setting-info")
                    if setting_locator.count() > 0:
                        setting_text = setting_locator.first.text_content(timeout=5000)
                        self._log.info(f"setting-info 内容: {setting_text[:200] if setting_text else 'None'}")
                        time_match = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:到|to)\s*(\d{4}-\d{2}-\d{2})", setting_text)
                        if time_match:
                            result["timestamps"]["start_time"] = time_match.group(1)
                            result["timestamps"]["end_time"] = time_match.group(2)
                        freq_match = re.search(r"(?:数据频率|频率)[：:\s]+(\S+)", setting_text)
                        if freq_match:
                            result["frequency"] = freq_match.group(1)
                        capital_match = re.search(r"(?:起始资金|初始资金|本金)[：:\s]+([\d,]+)", setting_text)
                        if capital_match:
                            result["capital"] = capital_match.group(1).replace(",", "")
                except Exception as e:
                    self._log.debug(f"setting-info 提取失败（不影响）: {e}")

                if not result["timestamps"].get("start_time") or not result["frequency"] or not result.get("capital"):
                    try:
                        page_text = self.page.locator("body").text_content(timeout=10000)
                        if not result["timestamps"].get("start_time"):
                            time_match = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:到|to)\s*(\d{4}-\d{2}-\d{2})", page_text)
                            if time_match:
                                result["timestamps"]["start_time"] = time_match.group(1)
                                result["timestamps"]["end_time"] = time_match.group(2)
                                self._log.info(f"从页面提取到时间: {result['timestamps']}")
                        if not result["frequency"]:
                            freq_match = re.search(r"(?:数据频率|频率)[：:\s]+(\S+)", page_text)
                            if freq_match:
                                result["frequency"] = freq_match.group(1)
                                self._log.info(f"从页面提取到频率: {result['frequency']}")
                        if not result.get("capital"):
                            capital_match = re.search(r"(?:起始资金|初始资金|本金)[：:\s]+([\d,]+)", page_text)
                            if capital_match:
                                result["capital"] = capital_match.group(1).replace(",", "")
                                self._log.info(f"从页面提取到资金: {result['capital']}")
                    except Exception as e:
                        self._log.debug(f"页面文本提取失败: {e}")

                if not result.get("capital"):
                    try:
                        capital_inputs = self.page.locator("input.basecapital")
                        if capital_inputs.count() > 0:
                            capital_val = capital_inputs.first.input_value()
                            if capital_val:
                                result["capital"] = capital_val
                                self._log.info(f"从 input.basecapital 提取到资金: {result['capital']}")
                    except Exception as e:
                        self._log.debug(f"input.basecapital 提取失败: {e}")

            except Exception:
                pass

            self._log.info(f"回测结果获取成功: {result['status']}")

            try:
                raw = self._click_tab_and_extract("交易详情", "table-transactioninfo")
                trades = self._parse_trades_from_raw(raw)
                result["trades"] = trades
                self._log.info(f"提取到 {len(trades)} 条交易记录")
            except Exception as e:
                self._log.warning(f"提取交易记录失败: {e}")
                result["trades"] = []

            try:
                raw = self._click_tab_and_extract("每日持仓", "table-positioninfo")
                holdings = self._parse_holdings_from_raw(raw)
                result["holdings"] = holdings
                self._log.info(f"提取到 {len(holdings)} 条持仓记录")
            except Exception as e:
                self._log.warning(f"提取持仓记录失败: {e}")
                result["holdings"] = []

            try:
                result["chart_data"] = self._extract_chart_data()
            except Exception as e:
                self._log.warning(f"提取图表数据失败: {e}")
                result["chart_data"] = {"dates": [], "portfolio_values": [], "benchmark_values": []}

            return result

        except Exception as e:
            self._log.error(f"获取回测结果失败: {e}")
            return {}

    def get_backtest_error_log(self, backtest_id):
        """获取失败回测的错误日志。

        Returns:
            dict: {backtest_id, error_log, error_type}
        """
        backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
        self._log.info(f">>> 获取回测错误日志: {backtest_id}")
        self.page.goto(backtest_url)
        time.sleep(3)

        _img_dir = img_dir()
        os.makedirs(_img_dir, exist_ok=True)
        self.page.screenshot(path=os.path.join(_img_dir, f"backtest_error_{backtest_id[:8]}.png"))

        result = {
            "backtest_id": backtest_id,
            "error_log": "",
            "error_type": "",
        }

        log_output_xpaths = [
            "//*[contains(text(), '日志输出')]",
            "//span[contains(text(), '日志输出')]",
            "//div[contains(text(), '日志输出')]",
            "//*[contains(@class, 'log') and contains(text(), '输出')]",
        ]
        for xpath in log_output_xpaths:
            try:
                elements = self.page.locator(f"xpath={xpath}").all()
                for el in elements:
                    if '日志输出' in el.text_content():
                        self._log.info(f"点击日志输出模块")
                        el.click()
                        time.sleep(2)
                        break
            except Exception as e:
                self._log.debug(f"查找日志输出出错: {e}")

        self.page.screenshot(path=os.path.join(_img_dir, f"backtest_error_{backtest_id[:8]}_after_tab.png"))

        log_selectors = [
            ".log-content",
            ".log-output",
            ".backtest-log",
            "[class*='log-content']",
            "[class*='log-output']",
            "pre",
            ".terminal",
        ]
        for selector in log_selectors:
            try:
                elements = self.page.locator(selector).all()
                for el in elements:
                    text = el.text_content().strip()
                    if text and len(text) > 20:
                        result["error_log"] = text
                        self._log.info(f"找到日志内容，长度: {len(text)}")
                        break
            except Exception as e:
                self._log.debug(f"读取日志出错: {e}")

        self._log.info(f"错误日志获取完成")
        return result

    def get_backtest_logs(self, backtest_id, offset=0, error=False):
        """拉取回测日志（分页）。"""
        backtest_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
        self.page.goto(backtest_url)
        time.sleep(3)
        # 简化版：复用 error_log 的 selector 列表
        return self.get_backtest_error_log(backtest_id).get("error_log", "")

    def get_strategy_backtest_history(self, strategy_name):
        """获取策略的回测历史记录。"""
        self._log.info(f">>> 获取策略回测历史: {strategy_name}")

        matched = self._lifecycle.open_strategy(strategy_name)
        if not matched:
            return []

        time.sleep(2)
        self._close_dialog()

        try:
            captured_stats = {"backtest_ids": []}

            def handle_stats_list(route):
                req = route.request
                url = req.url
                if "statsList" in url and "backtestIds=" in url:
                    m = re.search(r"backtestIds=([a-f0-9,]+)", url)
                    if m:
                        captured_stats["backtest_ids"] = m.group(1).split(",")
                        self._log.info(f"拦截到 statsList API，获取到 {len(captured_stats['backtest_ids'])} 个 backtestId")
                route.continue_()

            self.page.route("**/backtest/statsList**", handle_stats_list)

            backtest_btn = self.page.locator("#backtest-button")
            btn_count = backtest_btn.count()
            if btn_count == 0:
                self._log.warning("未找到 #backtest-button 元素")
                self.page.unroute("**/backtest/statsList**")
                return []
            backtest_btn.click()

            table = None
            for _ in range(10):
                table_count = self.page.locator("#backtest-feed-table").count()
                if table_count > 0:
                    table = self.page.locator("#backtest-feed-table")
                    break
                time.sleep(0.5)

            self.page.unroute("**/backtest/statsList**")

            if not table:
                modal_bodies = self.page.locator(".modal-body").all()
                has_content = any(mb.text_content().strip() for mb in modal_bodies)
                if not has_content:
                    self._log.warning("回测列表弹窗内容为空，策略可能没有回测历史记录")
                else:
                    self._log.warning("回测列表弹窗已打开，但表格未加载")
                return []

            rows = table.locator("tr").all()
            self._log.info(f"表格行数: {len(rows)}")
            total_rows = len(rows) - 1

            backtest_ids = captured_stats.get("backtest_ids", [])
            self._log.info(f"从 API 拦截到 {len(backtest_ids)} 个 backtestId")
            use_row_click_fallback = len(backtest_ids) == 0 and total_rows > 0

            pages_before = None
            algorithm_id = ""
            if use_row_click_fallback:
                current_url = self.page.url
                algo_id_match = re.search(r"algorithmId=([a-f0-9]+)", current_url)
                algorithm_id = algo_id_match.group(1) if algo_id_match else ""
                pages_before = set(self.page.context.pages)
                self._log.warning("API 拦截未获取到 backtestIds，使用备用方案（点击行获取）")

            records = []
            for row_idx in range(1, len(rows)):
                row = table.locator("tr").nth(row_idx)
                cells = row.locator("td").all()
                if not cells:
                    continue

                backtest_id = ""

                if not use_row_click_fallback:
                    bt_idx = row_idx - 1
                    backtest_id = backtest_ids[bt_idx] if bt_idx < len(backtest_ids) else ""

                if not backtest_id and use_row_click_fallback:
                    try:
                        row.click()
                        time.sleep(2)

                        pages_after = set(self.page.context.pages)
                        new_pages = [p for p in pages_after if p not in pages_before]

                        if new_pages:
                            new_page = new_pages[0]
                            new_url = new_page.url
                            if "backtestId=" in new_url:
                                m = re.search(r"backtestId=([a-f0-9]+)", new_url)
                                if m:
                                    backtest_id = m.group(1)
                                    self._log.debug(f"从新标签页获取到 backtestId: {backtest_id}")

                            try:
                                new_page.close()
                            except Exception:
                                pass

                            if len(self.page.context.pages) > 0:
                                self.page = self.page.context.pages[0]

                        try:
                            self.page.goto(
                                f"https://www.joinquant.com/algorithm/index/edit?algorithmId={algorithm_id}&backtest=0"
                            )
                            time.sleep(2)
                            self._close_dialog()
                            self.page.locator("#backtest-button").click()
                            time.sleep(2)
                            for _ in range(10):
                                if self.page.locator("#backtest-feed-table").count() > 0:
                                    table = self.page.locator("#backtest-feed-table")
                                    rows = table.locator("tr").all()
                                    pages_before = set(self.page.context.pages)
                                    break
                                time.sleep(0.5)
                        except Exception as e:
                            self._log.debug(f"重新打开回测列表失败: {e}")
                    except Exception as e:
                        self._log.debug(f"点击行获取 backtestId 失败: {e}")

                record = {
                    "backtest_id": backtest_id,
                    "seq": cells[1].text_content().strip(),
                    "name": cells[2].text_content().strip(),
                    "created_at": cells[3].text_content().strip().replace("\n", " "),
                    "time_range": cells[4].text_content().strip().replace("\n", " "),
                    "capital": cells[5].text_content().strip(),
                    "duration": cells[6].text_content().strip(),
                    "frequency": cells[7].text_content().strip(),
                    "return": cells[8].text_content().strip(),
                    "benchmark_return": cells[9].text_content().strip(),
                    "max_drawdown": cells[10].text_content().strip(),
                    "sharpe": cells[11].text_content().strip(),
                    "calmar": cells[12].text_content().strip(),
                    "volatility": cells[13].text_content().strip(),
                    "win_rate": cells[14].text_content().strip(),
                    "status": cells[16].text_content().strip(),
                }
                records.append(record)

                self._log.info(f"已处理 {len(records)}/{total_rows} 行，backtestId: {backtest_id or '无'}")

            self._log.info(f"回测历史获取完成，共 {len(records)} 条记录")
            return records

        except Exception as e:
            self._log.error(f"获取回测历史失败: {e}")
            return []

    def _extract_metric(self, text, pattern, group_index=1):
        """从页面文本中提取指标值"""
        try:
            match = re.search(pattern, text)
            if match:
                value_str = match.group(group_index).strip()
                value_str = value_str.replace("%", "")
                return float(value_str)
        except (ValueError, AttributeError):
            pass
        return None

    def _click_backtest_tab(self, tab_name):
        """点击回测详情页的 tab（交易详情/每日持仓/收益概述等）"""
        try:
            clicked = self.page.evaluate(f"""
                () => {{
                    const links = document.querySelectorAll('a');
                    for (const link of links) {{
                        if (link.textContent.includes('{tab_name}') && link.offsetParent !== null) {{
                            link.click();
                            return true;
                        }}
                    }}
                    return false;
                }}
            """)
            if clicked:
                time.sleep(3)
                return True
        except Exception:
            pass

        for sel in [
            f"xpath=//a[contains(text(), '{tab_name}')]",
            f"xpath=//*[contains(text(), '{tab_name}')]",
        ]:
            try:
                for el in self.page.locator(sel).all():
                    if el.is_visible():
                        el.click(force=True)
                        time.sleep(3)
                        return True
            except Exception:
                continue
        return False

    def _extract_jqgrid_data(self):
        """从当前可见的 jqGrid 表格提取数据（需要先切换到对应 tab）"""
        try:
            grid_data = self.page.evaluate("""
                () => {
                    const grid = document.querySelector('.ui-jqgrid-btable');
                    if (!grid) return null;
                    const gridId = grid.id;
                    if (window.jQuery && window.jQuery('#' + gridId).length) {
                        return window.jQuery('#' + gridId).jqGrid('getRowData');
                    }
                    return null;
                }
            """)
            return grid_data if grid_data else []
        except Exception:
            return []

    def _extract_jqgrid_data_by_id(self, grid_id):
        """直接根据 grid ID 提取 jqGrid 数据（不依赖 tab 切换，即使表格 hidden 也能读）"""
        try:
            grid_data = self.page.evaluate(f"""
                () => {{
                    if (!window.jQuery) return [];
                    try {{
                        var data = window.jQuery('#{grid_id}').jqGrid('getRowData');
                        return data || [];
                    }} catch(e) {{
                        return [];
                    }}
                }}
            """)
            return grid_data if grid_data else []
        except Exception:
            return []

    def _click_tab_and_extract(self, tab_name, grid_id):
        """JS 点击 tab + 等待数据加载 + 返回 jqGrid 数据，一步完成"""
        try:
            result = self.page.evaluate(f"""
                async () => {{
                    const allLis = document.querySelectorAll('li');
                    let clicked = false;
                    for (const li of allLis) {{
                        const a = li.querySelector('a');
                        if (a && a.textContent.trim().includes('{tab_name}') && a.offsetParent !== null) {{
                            a.click();
                            clicked = true;
                            break;
                        }}
                    }}
                    if (!clicked) return [];

                    for (let i = 0; i < 40; i++) {{
                        await new Promise(r => setTimeout(r, 250));
                        if (!window.jQuery) continue;
                        try {{
                            const data = window.jQuery('#{grid_id}').jqGrid('getRowData');
                            if (data && data.length > 0) return data;
                        }} catch(e) {{}}
                    }}
                    return [];
                }}
            """)
            if result:
                self._log.debug(f"提取 {tab_name} ({grid_id}): {len(result)} 条")
            return result if result else []
        except Exception as e:
            self._log.warning(f"提取 {tab_name} 失败: {e}")
            return []

    def _parse_transaction_table(self):
        """直接解析交易表格 (table-transactioninfo)"""
        raw_data = self._extract_jqgrid_data_by_id("table-transactioninfo")
        return self._parse_trades_from_raw(raw_data)

    def _parse_trades_from_raw(self, raw_data):
        """解析交易 jqGrid 原始数据"""
        trades = []
        for row in (raw_data or []):
            trades.append({
                "date": row.get("date", ""),
                "time": row.get("time", ""),
                "security": row.get("security", ""),
                "stock": row.get("stock", ""),
                "side": row.get("transaction", ""),
                "amount": row.get("amount", ""),
                "price": row.get("price", ""),
                "total": row.get("total", ""),
                "commission": row.get("commission", ""),
                "gains": row.get("gains", ""),
            })
        return trades

    def _parse_position_table(self):
        """直接解析持仓表格 (table-positioninfo)"""
        raw_data = self._extract_jqgrid_data_by_id("table-positioninfo")
        return self._parse_holdings_from_raw(raw_data)

    def _parse_holdings_from_raw(self, raw_data):
        """解析持仓 jqGrid 原始数据"""
        holdings = []
        for row in (raw_data or []):
            holdings.append({
                "date": row.get("date", ""),
                "security": row.get("security", ""),
                "stock": row.get("stock", ""),
                "side": row.get("side", ""),
                "amount": row.get("amount", ""),
                "closeable_amount": row.get("closeableAmount", ""),
                "price": row.get("price", ""),
                "value": row.get("value", ""),
                "gain": row.get("gain", ""),
                "avg_cost": row.get("avgCost", ""),
                "hold_cost": row.get("holdCost", ""),
                "daily_gains": row.get("dailyGains", ""),
                "gain_percent": row.get("gainPercentStr", ""),
            })
        return holdings

    def _extract_chart_data(self):
        """从 window.dataResult / window.dataBenchmark 提取收益曲线数据"""
        chart_data = {"dates": [], "portfolio_values": [], "benchmark_values": []}
        try:
            raw_data = self.page.evaluate("""
                () => {
                    const result = { dataResult: null, dataBenchmark: null };
                    if (window.dataResult) result.dataResult = window.dataResult;
                    if (window.dataBenchmark) result.dataBenchmark = window.dataBenchmark;
                    return result;
                }
            """)
            if not raw_data:
                return chart_data

            def parse_series(data):
                if not data:
                    return []
                if isinstance(data, list) and len(data) > 0:
                    if isinstance(data[0], list):
                        return [item[1] for item in data]
                    elif isinstance(data[0], dict):
                        return [item.get("value") or item.get("y") for item in data]
                return []

            if raw_data.get("dataResult"):
                dr = raw_data["dataResult"]
                if isinstance(dr, list) and len(dr) > 0:
                    if isinstance(dr[0], list):
                        chart_data["dates"] = [item[0] for item in dr]
                        chart_data["portfolio_values"] = [item[1] for item in dr]
                    elif isinstance(dr[0], dict):
                        chart_data["dates"] = [item.get("x") or item.get("date") for item in dr]
                        chart_data["portfolio_values"] = [item.get("y") or item.get("value") for item in dr]

            if raw_data.get("dataBenchmark"):
                chart_data["benchmark_values"] = parse_series(raw_data["dataBenchmark"])

            self._log.info(f"提取到 {len(chart_data['dates'])} 个图表数据点")
        except Exception as e:
            self._log.warning(f"提取图表数据失败: {e}")
        return chart_data

    # ===== 全量回测列表(/algorithm/backtest/all) -- 浏览器模式 =====

    _ALL_BACKTEST_URL = "https://www.joinquant.com/algorithm/backtest/all"
    _ALL_BACKTEST_COLUMNS = (
        # (字段名, 列索引, 解析函数)
        ("index", 1, "_clean"),
        ("strategy_name", 2, "_clean"),
        ("created_at", 3, "_clean"),
        ("time_range", 4, "_clean_time_range"),
        ("capital", 5, "_parse_int"),
        ("duration", 6, "_clean"),
        ("frequency", 7, "_clean"),
        ("algo_return", 8, "_clean"),
        ("benchmark_return", 9, "_clean"),
        ("max_drawdown", 10, "_clean"),
        ("sharpe_ratio", 11, "_clean"),
        ("excess_return", 12, "_clean"),
        ("daily_excess", 13, "_clean"),
        ("excess_to_maxdd", 14, "_clean"),
        ("excess_to_sharpe", 15, "_clean"),
        ("status", 16, "_clean"),
        ("python_version", 17, "_clean"),
    )

    @staticmethod
    def _clean(text: str) -> str:
        """清洗单元格文本:去除前后空白 + 折叠中间换行"""
        if text is None:
            return ""
        return " ".join(text.split())

    @staticmethod
    def _clean_time_range(text: str) -> str:
        """时间范围: '2026-01-01\\n      - 2026-06-30' → '2026-01-01 ~ 2026-06-30'"""
        cleaned = BacktestReader._clean(text)
        return cleaned.replace(" - ", " ~ ")

    @staticmethod
    def _parse_int(text: str):
        """解析整数: '100,000' → 100000,空串/-- → None"""
        cleaned = BacktestReader._clean(text).replace(",", "")
        if not cleaned or cleaned == "--":
            return None
        try:
            return int(cleaned)
        except (ValueError, TypeError):
            return cleaned

    def list_all_backtests(self) -> list[dict]:
        """浏览器模式抓聚宽平台最近 10 条回测(backtest/all 页面首页)

        用于浏览器模式 (--browser)。HTTP 模式有专属实现,见 http_transport.list_all_backtests。
        """
        self._log.info(">>> 浏览器抓取聚宽 backtest/all 首页")
        self.page.goto(self._ALL_BACKTEST_URL, wait_until="networkidle", timeout=30000)
        items = self._parse_all_rows()
        self._log.info(f"backtest/all 浏览器抓取 {len(items)} 条")
        return items

    def _parse_all_rows(self) -> list[dict]:
        """解析当前页面 table#backtest-feed-table 的所有数据行"""
        rows = self.page.locator("table#backtest-feed-table tr.backtest-tr").all()
        items: list[dict] = []
        for row in rows:
            cells = row.locator("td").all()
            if len(cells) < 18:
                continue
            item: dict = {}
            for field, idx, parser_name in self._ALL_BACKTEST_COLUMNS:
                parser = getattr(self, parser_name)
                item[field] = parser(cells[idx].text_content())
            items.append(item)
        return items
