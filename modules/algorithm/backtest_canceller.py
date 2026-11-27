"""
modules.algorithm.backtest_canceller - 回测取消

负责：cancel(backtest_id) 三步流程
  1. 导航到回测详情页
  2. 点击 #cancel-backtest-button 触发取消
  3. 处理 .modal.bootstrap-dialog 二次确认弹窗（点"确认"）
  4. 轮询 get_backtest_status 直到 status="已取消"

依赖：BacktestReader（识别 cancelled 状态）

实测发现（2026-07-06 端到端验证）：
- 取消按钮选择器：#cancel-backtest-button（class="cancel-button"）
- 二次确认弹窗：.modal.bootstrap-dialog type-primary fade size-normal
- 弹窗内"确认"按钮：textContent 精确等于 "确认"，class="btn btn-primary"
- 弹窗有延迟出现（点取消后 1-2s 内才完全显示）
- 取消后平台实时显示"已取消，实际耗时XX"，但 history API 有 30+ 秒缓存延迟
- dispatchEvent 不触发平台前端合成事件，必须用 Playwright 真 click
"""
import re
import time

from modules.algorithm._base import BasePage
from modules.algorithm.backtest_reader import BacktestReader


# 弹窗等待时间（实测 1-2s 出现，2s 余量）
MODAL_WAIT_SEC = 2
# 弹窗内"确认"按钮文本（精确匹配，避免误中"确认支付"等）
CONFIRM_TEXT_EXACT = "确认"
# 取消等待 cancelled 的总超时
VERIFY_TIMEOUT_SEC = 60
# 轮询间隔
VERIFY_INTERVAL_SEC = 2


class BacktestCanceller(BasePage):
    """回测取消：三步流程（点取消 → 二次确认 → 等状态）"""

    def __init__(self, page, timeout=30):
        super().__init__(page, timeout)
        self._reader = BacktestReader(page, timeout)

    def cancel(self, backtest_id: str, verify_timeout: int = VERIFY_TIMEOUT_SEC) -> dict:
        """取消正在运行的回测。

        流程：
          1. 导航到 detail 页
          2. 校验 inprogress pane 可见（非 running 不允许取消）
          3. 点击 #cancel-backtest-button
          4. 等二次确认弹窗，点"确认"
          5. 轮询 get_backtest_status 等 cancelled

        Args:
            backtest_id: 回测 ID
            verify_timeout: 等待 cancelled 状态的总超时（秒）

        Returns:
            dict: {"success": bool, "status": "已取消"/"未知", "reason": "..."}
        """
        self._log.info(f">>> 取消回测: {backtest_id}")

        # 1. 导航到详情页
        detail_url = f"https://www.joinquant.com/algorithm/backtest/detail?backtestId={backtest_id}"
        self.page.goto(detail_url)
        time.sleep(3)

        # 2. 校验状态：必须是 running
        pane_info = self._check_inprogress_pane()
        if not pane_info["found"]:
            return {"success": False, "status": "未知", "reason": "未找到 .inprogress-backtest-pane 元素"}
        if not pane_info["visible"]:
            current_status = self._reader.get_backtest_status(backtest_id, refresh=False)
            return {
                "success": False,
                "status": current_status.get("status", "未知"),
                "reason": f"回测不在运行中（pane.visible=False，status={current_status.get('status')}）",
            }

        # 3. 点击取消按钮
        click_result = self._click_cancel_button()
        if not click_result["ok"]:
            return {"success": False, "status": "运行中", "reason": click_result["reason"]}

        # 4. 等二次确认弹窗 + 点"确认"
        confirm_result = self._click_modal_confirm()
        if not confirm_result["ok"]:
            return {"success": False, "status": "运行中", "reason": confirm_result["reason"]}

        # 5. 轮询 get_backtest_status 等 cancelled
        deadline = time.time() + verify_timeout
        while time.time() < deadline:
            status = self._reader.get_backtest_status(backtest_id, refresh=False)
            s = status.get("status", "未知")
            self._log.info(f"[verify] status={s}, elapsed={status.get('elapsed', '')}")
            if s == "已取消":
                return {"success": True, "status": "已取消", "elapsed": status.get("elapsed", "")}
            if s in ("失败", "错误"):
                return {"success": False, "status": s, "reason": "回测已失败"}
            time.sleep(VERIFY_INTERVAL_SEC)

        return {
            "success": False,
            "status": "运行中",
            "reason": f"等待 cancelled 超时（{verify_timeout}s）",
        }

    def _check_inprogress_pane(self) -> dict:
        """检查 .inprogress-backtest-pane 是否存在 + 可见。"""
        return self.page.evaluate("""() => {
            const pane = document.querySelector('.inprogress-backtest-pane');
            if (!pane) return {found: false, visible: false};
            return {
                found: true,
                visible: !pane.className.includes('hidden'),
                class: pane.className
            };
        }""")

    def _click_cancel_button(self) -> dict:
        """点击 #cancel-backtest-button。"""
        try:
            btn = self.page.locator("#cancel-backtest-button")
            if btn.count() == 0:
                return {"ok": False, "reason": "#cancel-backtest-button 未找到"}
            text = btn.first.text_content().strip()
            self._log.info(f"[cancel] 点击取消按钮，text='{text}'")
            # 真 click 触发完整 pointer 事件链（dispatchEvent 聚宽前端不响应）
            btn.first.click()
            return {"ok": True, "text": text}
        except Exception as e:
            return {"ok": False, "reason": f"点击异常: {e}"}

    def _click_modal_confirm(self) -> dict:
        """等二次确认弹窗出现，点"确认"按钮。"""
        # 等弹窗（实测 1-2s 出现）
        deadline = time.time() + MODAL_WAIT_SEC * 2
        modal_info = None
        while time.time() < deadline:
            modal_info = self._find_confirm_button()
            if modal_info.get("found"):
                break
            time.sleep(0.5)
        if not modal_info or not modal_info.get("found"):
            return {
                "ok": False,
                "reason": f"等待弹窗超时（{MODAL_WAIT_SEC * 2}s），弹窗未出现",
            }

        # 用 mouse.click 坐标（避免 :has-text 误中"确认支付"等其他按钮）
        rect = modal_info["rect"]
        cx = rect["x"] + rect["w"] / 2
        cy = rect["y"] + rect["h"] / 2
        self._log.info(f"[modal] 弹窗内'确认'按钮坐标 ({cx}, {cy})，text='{modal_info['text']}'")
        try:
            self.page.mouse.click(cx, cy)
            return {"ok": True, "text": modal_info["text"]}
        except Exception as e:
            return {"ok": False, "reason": f"点击弹窗'确认'失败: {e}"}

    def _find_confirm_button(self) -> dict:
        """在 .modal.bootstrap-dialog 内找 textContent 精确等于"确认"的按钮。

        精确匹配是为避免误中"确认支付"等带"确认"前缀的其他按钮（实测发现）。

        过滤逻辑：只用 display/visibility/opacity/rect 判定可见性，**不用 offsetParent**。
        Bootstrap modal 用 position: fixed，祖先 transform 会让 offsetParent 变 null（实测 2026-07-06），
        但弹窗本身仍可见（display: block, opacity: 1, rect 有尺寸）。
        """
        return self.page.evaluate(f"""() => {{
            const modals = document.querySelectorAll('.modal.bootstrap-dialog');
            for (const m of modals) {{
                const cs = getComputedStyle(m);
                // 关键：不查 offsetParent（fixed modal 在 transform 祖先下 offsetParent=null 但仍可见）
                if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
                const mrect = m.getBoundingClientRect();
                if (mrect.width === 0 || mrect.height === 0) continue;
                const btns = m.querySelectorAll('button');
                for (const b of btns) {{
                    if (b.textContent.trim() === {CONFIRM_TEXT_EXACT!r}) {{
                        const r = b.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0) {{
                            return {{
                                found: true,
                                text: b.textContent.trim(),
                                cls: b.className,
                                rect: {{x: r.x, y: r.y, w: r.width, h: r.height}}
                            }};
                        }}
                    }}
                }}
            }}
            return {{found: false}};
        }}""")
