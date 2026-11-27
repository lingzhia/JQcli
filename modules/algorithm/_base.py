"""
modules.algorithm._base - 共享 page 工具方法

所有 strategy 操作的子模块（lifecycle / code / runner / reader）共用：
- _close_dialog: 关闭弹窗/引导层
- _check_credit_popup: 检测积分不足弹窗
"""

import time

from core.logger import logger


class BasePage:
    """Strategy/Backtest page 操作的基类。

    子类：StrategyLifecycle / CodeManager / BacktestRunner / BacktestReader。
    所有子模块的入口都是 `StrategyList(page)` 模式，所以基类只接受 page + timeout。
    """

    def __init__(self, page, timeout=30):
        self.page = page
        self.timeout = timeout
        self._log = logger.browser

    def _close_dialog(self):
        """关闭可能存在的对话框 / 引导层"""
        try:
            dialog = self.page.locator(".modal.bootstrap-dialog")
            if dialog.is_visible():
                btn = dialog.locator("button.btn-primary")
                btn.click()
                time.sleep(0.5)
        except Exception:
            pass

        try:
            overlay = self.page.locator(".introjs-overlay")
            if overlay.is_visible():
                overlay.click()
                time.sleep(0.5)
        except Exception:
            pass

        try:
            self.page.evaluate("""
                var overlay = document.querySelector('.introjs-overlay');
                var helperLayer = document.querySelector('.introjs-helperLayer');
                if (overlay) overlay.remove();
                if (helperLayer) helperLayer.remove();
            """)
        except Exception:
            pass

    def _check_credit_popup(self):
        """检测积分不足提示弹窗。

        Returns:
            str: 弹窗提示文本（截 200 字），无弹窗返回 None
        """
        try:
            modals = self.page.locator(".modal.bootstrap-dialog").all()
            for modal in modals:
                if not modal.is_visible():
                    continue
                modal_text = modal.text_content() or ""
                if "免费回测时间不足" in modal_text or "积分不足" in modal_text:
                    return modal_text[:200]
        except Exception:
            pass
        return None
