"""积分查询模块"""

import time
from core.logger import logger


class Fetcher:
    """积分查询类"""

    def __init__(self, page):
        self.page = page
        self._log = logger.fetcher

    def get_final_score(self):
        """获取最终积分"""
        try:
            self.page.goto("https://www.joinquant.com/view/user/floor?type=creditsdesc")
            time.sleep(3)

            # 方法1：尝试精确选择器
            selector = (
                "body > section > main > div > div.jq-user-floor-container > div > "
                "div.jq-user-floor__div-head.boxStyle > div.jq-user-floor__div-body.jq-user-floor-clear > "
                "div:nth-child(1) > p > span"
            )
            try:
                self.page.wait_for_selector(selector, timeout=5000)
                score_element = self.page.locator(selector).first
                if score_element:
                    score = score_element.text_content()
                    self._log.info(f"最终积分：{score}")
                    return score
            except Exception:
                pass

            # 方法2：查找积分值（尝试多种选择器）
            score_selectors = [
                ".jq-user-floor__div-body .score-value",
                ".user-floor-score",
                "[class*='floor'] [class*='score']",
                ".jq-user-floor-container span",
            ]
            for sel in score_selectors:
                try:
                    elements = self.page.locator(sel).all()
                    for el in elements:
                        text = el.text_content() or ""
                        if text.strip().isdigit() or (text.strip().endswith("积分") and len(text.strip()) < 20):
                            score = text.strip()
                            self._log.info(f"最终积分：{score}")
                            return score
                except Exception:
                    continue

            # 方法3：查找页面中所有数字作为积分
            try:
                all_spans = self.page.locator("span").all()
                for span in all_spans:
                    text = span.text_content() or ""
                    if text.strip().isdigit() and int(text.strip()) > 0:
                        score = text.strip()
                        self._log.info(f"最终积分：{score}")
                        return score
            except Exception:
                pass

            self._log.warning("无法获取最终积分")
            return None
        except Exception as e:
            self._log.error(f"获取最终积分时发生错误: {str(e)}")
            return None
