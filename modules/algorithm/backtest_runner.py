"""
modules.algorithm.backtest_runner - 回测执行

负责：run_backtest（提交回测、轮询、获取 backtestId）
依赖：内部自动构造 StrategyLifecycle + CodeManager
"""

import re
import time

from modules.algorithm._base import BasePage
from modules.algorithm.code_manager import CodeManager
from modules.algorithm.strategy_lifecycle import StrategyLifecycle


class BacktestRunner(BasePage):
    """回测执行：run_backtest"""

    def __init__(self, page, timeout=30):
        super().__init__(page, timeout)
        self._lifecycle = StrategyLifecycle(page, timeout)
        self._code = CodeManager(page, timeout)

    def run_backtest(self, name, start_time=None, end_time=None, base_capital=None, frequency="day", local_file_path=None):
        """运行回测策略。

        Args:
            name: 策略名称（支持模糊匹配）
            start_time: 开始时间 "YYYY-MM-DD" 或 "YYYY-MM-DD HH:MM:SS"
            end_time: 结束时间
            base_capital: 起始资金，默认 100000
            frequency: 频率，默认 "day"
            local_file_path: 本地策略文件路径，如有则自动替换策略代码

        Returns:
            dict: 包含 backtestId 和 url，运行失败返回 None
        """
        self._log.info(f">>> 运行回测策略: {name}")

        matched = self._lifecycle.open_strategy(name, auto_create=True)
        if not matched:
            return None

        if local_file_path:
            self._log.info(f">>> 检测到本地文件，自动替换策略代码: {local_file_path}")
            time.sleep(2)
            if not self._code.replace_code(name, local_file_path, matched):
                self._log.error("代码替换失败，跳过运行")
                return None
            self._wait_for_backtest_button_ready()

        try:
            self.page.wait_for_selector("#daily-new-backtest-button", timeout=10000)
            self.page.wait_for_selector("#startTime", timeout=10000)
            self.page.wait_for_selector("#endTime", timeout=10000)
            time.sleep(1)

            if start_time:
                self.page.evaluate(
                    "(val) => { var i=document.querySelector('#startTime'); i.value=val; i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); }",
                    start_time
                )
                time.sleep(0.3)
                start_val = self.page.locator("#startTime").input_value()
                self._log.info(f"开始日期: {start_val} (期望: {start_time})")

            if end_time:
                self.page.evaluate(
                    "(val) => { var i=document.querySelector('#endTime'); i.value=val; i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); }",
                    end_time
                )
                time.sleep(0.3)
                end_val = self.page.locator("#endTime").input_value()
                self._log.info(f"结束日期: {end_val} (期望: {end_time})")

            if base_capital:
                self.page.evaluate(
                    "(val) => { var i=document.querySelector('#daily_backtest_capital_base_box'); i.value=val; i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); }",
                    str(base_capital)
                )
                time.sleep(0.3)

            if frequency:
                self.page.evaluate(
                    "(val) => { var i=document.querySelector('#frequency'); i.value=val; i.dispatchEvent(new Event('input',{bubbles:true})); i.dispatchEvent(new Event('change',{bubbles:true})); }",
                    frequency
                )
                time.sleep(0.3)

            self.page.evaluate("""
                () => {
                    var btn = document.querySelector('#daily-new-backtest-button');
                    if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                }
            """)
            self._log.info("已点击运行回测按钮，等待回测启动...")

            current_url = self.page.url
            backtest_id = None
            max_wait = 60
            check_interval = 2
            waited = 0
            popup_check_start = 0

            while waited < max_wait:
                time.sleep(check_interval)
                waited += check_interval
                current_url = self.page.url

                if waited >= popup_check_start:
                    popup_text = self._check_credit_popup()
                    if popup_text:
                        self._log.error(f"回测失败: {popup_text}")
                        raise RuntimeError(popup_text)

                if "backtestId=" in current_url:
                    m = re.search(r"backtestId=([^&]+)", current_url)
                    if m:
                        backtest_id = m.group(1)
                        self._log.info(f"从 URL 获取到 backtestId: {backtest_id}")
                        break

                try:
                    backtest_links = self.page.locator("a[href*='backtestId=']").all()
                    for link in backtest_links:
                        href = link.get_attribute("href") or ""
                        if "backtestId=" in href:
                            m = re.search(r"backtestId=([^&]+)", href)
                            if m:
                                backtest_id = m.group(1)
                                self._log.info(f"从链接获取到 backtestId: {backtest_id}")
                                break
                    if backtest_id:
                        break
                except Exception:
                    pass

            if not backtest_id:
                self._log.error(f"回测系统异常：等待超时未能获取 backtestId")
                return None

            result = {
                "backtestId": backtest_id,
                "url": current_url,
            }
            self._log.info(f"回测启动成功: backtestId={backtest_id}")
            return result

        except Exception as e:
            self._log.error(f"运行回测失败: {e}")
            return None

    def _wait_for_backtest_button_ready(self, timeout=30):
        """等待回测按钮可用（编译完成）"""
        self._log.info("等待编译完成...")
        max_wait = timeout
        for i in range(max_wait):
            try:
                btn = self.page.locator("#daily-new-backtest-button")
                if btn.count() > 0:
                    btn_text = btn.first.text_content(timeout=2000).strip()
                    if "运行回测" in btn_text or btn_text == "运行回测":
                        self._log.info(f"编译完成，按钮已就绪（等待 {i+1} 秒）")
                        time.sleep(0.5)
                        return True
                    self._log.debug(f"当前按钮文本: {btn_text}")
            except Exception as e:
                self._log.debug(f"检查按钮状态: {e}")
            time.sleep(1)
        self._log.warning(f"等待编译完成超时（{max_wait}秒），继续执行")
        return False
