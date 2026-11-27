"""
modules.algorithm.code_manager - 策略代码管理

负责：replace_code（用本地文件替换策略代码）
"""

import os
import time

from modules.algorithm._base import BasePage


class CodeManager(BasePage):
    """代码管理：replace_code"""

    def replace_code(self, strategy_name, local_file_path, matched=None):
        """用本地文件内容替换指定策略的代码。

        Args:
            strategy_name: 策略名称（支持模糊匹配）
            local_file_path: 本地策略文件路径
            matched: 可选的策略匹配信息（已 open_strategy 则传，避免重复查找）

        Returns:
            bool: 成功返回 True，失败返回 False
        """
        self._log.info(f">>> 替换策略代码: {strategy_name} <- {local_file_path}")

        if not os.path.exists(local_file_path):
            self._log.error(f"本地文件不存在: {local_file_path}")
            return False

        with open(local_file_path, "r", encoding="utf-8") as f:
            new_code = f.read()

        if matched is None:
            from modules.algorithm.strategy_lifecycle import StrategyLifecycle
            lifecycle = StrategyLifecycle(self.page, self.timeout)
            matched = lifecycle.open_strategy(strategy_name)
            if not matched:
                return False

        time.sleep(2)

        try:
            result = self.page.evaluate("""
                (code) => {
                    var editor = document.querySelector('.ace_editor');
                    if (!editor || !editor.env || !editor.env.editor) {
                        return {success: false, error: 'editor not found'};
                    }

                    var aceEditor = editor.env.editor;
                    aceEditor.setValue(code, -1);

                    var textarea = editor.querySelector('textarea') ||
                                   editor.env.editor.textInput.element;

                    if (textarea) {
                        textarea.dispatchEvent(new Event('input', {bubbles: true, cancelable: true}));
                        textarea.dispatchEvent(new Event('change', {bubbles: true, cancelable: true}));
                    }

                    return {
                        success: true,
                        length: aceEditor.getValue().length,
                        preview: aceEditor.getValue().substring(0, 50)
                    };
                }
            """, new_code)
            self._log.info(f"编辑器设置结果: {result}")
            time.sleep(1)

            save_btn = self.page.locator("#algo-save-button")
            if save_btn.is_visible():
                save_btn.click()
                time.sleep(3)

                edit_url = f"https://www.joinquant.com/algorithm/index/edit?algorithmId={matched['algorithmId']}&backtest=0"
                self.page.goto(edit_url)
                time.sleep(4)

                saved_code = self.page.evaluate("""
                    () => {
                        var editor = document.querySelector('.ace_editor');
                        if (editor && editor.env && editor.env.editor) {
                            return editor.env.editor.getValue();
                        }
                        return null;
                    }
                """)

                if saved_code and len(saved_code) > 0:
                    if saved_code[:200] == new_code[:200]:
                        self._log.info(f"代码替换并保存成功 ({len(saved_code)} 字符)")
                        return True
                    else:
                        self._log.warning(f"保存后验证失败：期望 {len(new_code)} 字符，实际 {len(saved_code)} 字符")
                else:
                    self._log.error("保存后无法获取编辑器内容")
                return False

            self._log.error("保存按钮不可见")
            return False

        except Exception as e:
            self._log.error(f"替换代码失败: {e}")
            return False
