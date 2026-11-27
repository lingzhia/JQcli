#!/usr/bin/env python3
"""阅读积分模块 - Playwright 版本"""

import time
import re
import io
import base64
import cv2
from PIL import Image
import ddddocr

from core import paths
from core.logger import logger
from core.captcha import CaptchaSolver


def default_img_dir():
    """默认截图目录：~/.jqcli/img。"""
    return paths.img_dir()


class Reader:
    """滑块验证码处理器"""

    def __init__(self, page, img_dir=None):
        import os
        if img_dir is None:
            img_dir = default_img_dir()
        self.page = page
        self.img_dir = img_dir
        self.hk_img_path = os.path.join(img_dir, "xy_img.png")
        self.bg_img_path = os.path.join(img_dir, "yzm.png")
        self._log = logger.captcha
        os.makedirs(img_dir, exist_ok=True)

    def _wait_for_xy_img(self, timeout=20):
        """等待 xy_img 元素出现并可交互"""
        _t0 = time.time()
        self._log.debug(f"等待 xy_img 元素 (timeout={timeout}s)")
        try:
            self.page.wait_for_selector("#xy_img", timeout=timeout * 1000, state="visible")
            elapsed = time.time() - _t0
            self._log.debug(f"xy_img 元素出现，耗时 {elapsed:.1f}s")
            time.sleep(0.3)
            return self.page.locator("#xy_img").first
        except Exception:
            elapsed = time.time() - _t0
            self._log.debug(f"等待 xy_img 超时，耗时 {elapsed:.1f}s")
            return None

    def _get_base64_from_style(self, style_attr):
        """从 style 属性中提取 base64 数据"""
        p = re.compile(r'base64,([^)]+)', re.DOTALL)
        m = p.search(style_attr)
        return m.group(1) if m else None

    def _get_background_image(self):
        """截取验证码背景图"""
        self.page.screenshot(path=self.img_dir + "/captcha_page.png")
        page_snap = Image.open(self.img_dir + "/captcha_page.png")
        captcha_el = self.page.locator("#yth_captchar").first
        box = captcha_el.bounding_box()
        # bounding_box() 返回视口坐标，需补偿页面滚动偏移
        scroll_x = self.page.evaluate("window.scrollX")
        scroll_y = self.page.evaluate("window.scrollY")
        left = box["x"] + scroll_x
        top = box["y"] + scroll_y
        right = left + box["width"]
        bottom = top + box["height"]
        cropped = page_snap.crop((left, top, right, bottom))
        cropped.save(self.bg_img_path)
        self._log.debug(f"背景图已保存: {self.bg_img_path}")

    def _calc_distance_cv(self):
        """使用 OpenCV 计算滑块距离"""
        try:
            bg = cv2.imread(self.bg_img_path)
            hk = cv2.imread(self.hk_img_path)
            bg = cv2.GaussianBlur(bg, (3, 3), 0)
            hk = cv2.GaussianBlur(hk, (3, 3), 0)
            bg_edge = cv2.Canny(bg, 100, 300)
            hk_edge = cv2.Canny(hk, 100, 300)
            res = cv2.matchTemplate(bg_edge, hk_edge, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            self._log.debug(f"OpenCV 匹配: 位置={max_loc[0]}, 得分={max_val:.3f}")
            return max_loc[0]
        except Exception as e:
            self._log.error(f"OpenCV 计算失败: {e}")
            return 0

    def _calc_distance_dddd(self):
        """使用 ddddocr 计算滑块距离"""
        try:
            slide = ddddocr.DdddOcr(det=False, ocr=False)
            with open(self.hk_img_path, "rb") as f:
                target = f.read()
            with open(self.bg_img_path, "rb") as f:
                background = f.read()
            res = slide.slide_match(target, background, simple_target=False)
            self._log.debug(f"ddddocr 结果: {res}")
            target_x = res["target"][0]
            slider_half_width = 28
            distance = target_x - slider_half_width
            self._log.info(f"计算距离: {distance}px (原始:{target_x} - 半宽:{slider_half_width})")
            return distance
        except Exception as e:
            self._log.error(f"ddddocr 计算失败: {e}")
            return 0

    def _drag_slider(self, distance):
        """拖拽滑块"""
        try:
            slider = self.page.locator(".valid-code__drag-handle").first
            slider_box = slider.bounding_box()
            if slider_box:
                center_x = slider_box["width"] / 2
                center_y = slider_box["height"] / 2
                self.page.drag_and_drop(
                    ".valid-code__drag-handle",
                    ".valid-code__drag-handle",
                    source_position={"x": center_x, "y": center_y},
                    target_position={"x": center_x + distance, "y": center_y},
                    steps=10,
                    force=True
                )
                self._log.debug(f"滑块拖拽完成: distance={distance}")
                return True
            return False
        except Exception as e:
            self._log.error(f"滑块拖拽失败: {e}")
            return False

    def _yth_still_present(self):
        """检查验证码是否仍在"""
        time.sleep(1.5)
        return self.page.locator("#yth_captchar").count() > 0

    def _close_dialog(self):
        """关闭验证码对话框"""
        try:
            close_btn = self.page.locator(".el-dialog__headerbtn").first
            if close_btn.is_visible():
                close_btn.click()
                self._log.debug("点击关闭按钮")
        except Exception:
            try:
                self.page.keyboard.press("Escape")
                self._log.debug("ESC 关闭对话框")
            except Exception:
                self._log.warning("关闭对话框失败")
        time.sleep(1)

    def solve(self, max_attempts=5):
        """解决滑块验证码"""
        if not self.page.locator("#yth_captchar").count():
            self._log.info("未检测到验证码")
            return True

        for attempt in range(1, max_attempts + 1):
            self._log.info(f"=== 验证码尝试 {attempt}/{max_attempts} ===")

            xy_img_el = self._wait_for_xy_img(timeout=20)
            if not xy_img_el:
                self._log.warning("等待 xy_img 超时，使用经验距离 120")
                self._close_dialog()
                time.sleep(1)
                if not self.page.locator("#yth_captchar").count():
                    self._log.info("验证码已消失")
                    return True
                try:
                    slider = self.page.locator(".valid-code__drag-handle").first
                    distance = 120
                    self._log.info(f"使用经验距离: {distance}")
                    slider_box = slider.bounding_box()
                    if slider_box:
                        center_x = slider_box["width"] / 2
                        center_y = slider_box["height"] / 2
                        self.page.drag_and_drop(
                            ".valid-code__drag-handle",
                            ".valid-code__drag-handle",
                            source_position={"x": center_x, "y": center_y},
                            target_position={"x": center_x + distance, "y": center_y},
                            steps=10,
                            force=True
                        )
                    time.sleep(2)
                    if not self._yth_still_present():
                        self._log.info("验证码通过")
                        return True
                    self._close_dialog()
                    return False
                except Exception as e:
                    self._log.error(f"Fallback 拖拽失败: {e}")
                    self._close_dialog()
                    return False

            try:
                style = xy_img_el.get_attribute("style") or ""
                b64_data = self._get_base64_from_style(style)
                if not b64_data:
                    self._log.error("无法提取滑块图 base64")
                    self._close_dialog()
                    time.sleep(1)
                    continue

                image_data = base64.b64decode(b64_data)
                Image.open(io.BytesIO(image_data)).save(self.hk_img_path)
                self._log.debug("滑块图已保存")

                # 隐藏滑块，截取背景
                self.page.evaluate("document.getElementById('xy_img').style.display='none';")
                self._get_background_image()
                self.page.evaluate("document.getElementById('xy_img').style.display='';")

                # 计算距离
                distance = self._calc_distance_dddd()
                if distance == 0:
                    distance = self._calc_distance_cv()
                if distance == 0:
                    self._log.error("距离计算为 0，重试")
                    self._close_dialog()
                    time.sleep(1)
                    continue

                # 拖拽
                if not self._drag_slider(distance):
                    self._close_dialog()
                    time.sleep(1)
                    continue

                # 验证结果
                if not self._yth_still_present():
                    self._log.info("验证码通过！yth_captchar 已消失")
                    return True

                self._log.warning(f"第 {attempt} 次未通过，重试...")
                self._close_dialog()
                time.sleep(1.5)

                if not self.page.locator("#yth_captchar").count():
                    self._log.info("关闭对话框后验证码消失")
                    return True

            except Exception as e:
                self._log.error(f"处理验证码时异常: {e}")
                time.sleep(1)

        self._log.error("验证码多次尝试后失败")
        self._close_dialog()
        return False


class Reader:
    """阅读积分类"""

    def __init__(self, page, max_attempts=3):
        self.page = page
        self.max_attempts = max_attempts
        self._log = logger.reader

    def _get_captcha_solver(self):
        """获取验证码处理器"""
        return CaptchaSolver(self.page)

    def _find_read_card(self):
        """查找阅读积分卡片"""
        cards = self.page.locator(".floor-credit-card").all()
        for card in cards:
            try:
                header = card.locator(".el-card__header .header-title").first
                title = header.text_content().strip()
                if title == "浏览社区文章":
                    return card
            except Exception:
                continue
        return None

    def _safe_find_btn(self):
        """安全查找阅读积分按钮"""
        card = self._find_read_card()
        if not card:
            return None, None
        try:
            footer = card.locator(".card-footer .card-next").first
            # 找所有 button 元素
            buttons = footer.locator("button").all()
            if buttons:
                return (buttons[0], buttons[0])
            return None, None
        except Exception:
            return None, None

    def _close_validcode_dialog(self):
        """关闭验证码对话框"""
        try:
            close_btn = self.page.locator(".el-dialog__headerbtn").first
            if close_btn.is_visible():
                close_btn.click()
                self._log.debug("点击关闭按钮")
                time.sleep(1)
                return True
        except Exception:
            pass
        try:
            self.page.keyboard.press("Escape")
            self._log.debug("ESC 关闭对话框")
            time.sleep(1)
            return True
        except Exception:
            return False

    def _handle_captcha_if_present(self):
        """检测并处理验证码"""
        if self.page.locator("#yth_captchar").count() > 0:
            self._log.info("检测到滑块验证码，开始自动识别")
            solver = self._get_captcha_solver()
            solver.solve()
            time.sleep(1)

    def see_article(self):
        """阅读文章 - 点击"去看看"后调用，导航到社区文章页面并阅读"""
        credits_page_url = "https://www.joinquant.com/view/user/floor?type=creditsdesc"
        try:
            # 导航到社区文章列表页
            self.page.goto("https://www.joinquant.com/view/community/list?listType=1")
            time.sleep(3)

            # 找文章项（跳过置顶和精华），随机选择一篇
            import random
            article_item = None
            article_title = None
            items = self.page.locator(".jq-c-list_community__item").all()
            valid_items = []
            for item in items:
                try:
                    text = item.text_content() or ""
                    if "置顶" not in text and "精华" not in text:
                        valid_items.append(item)
                except Exception:
                    continue
            if valid_items:
                article_item = random.choice(valid_items)
                try:
                    article_title = article_item.locator(".jq-c-list_community__text").first.text_content().strip()
                    self._log.info(f"准备阅读文章: 《{article_title[:30]}》")
                except Exception:
                    article_title = "未知文章"
            else:
                self._log.warning("未找到有效文章项")
                self.page.goto(credits_page_url)
                time.sleep(2)
                return

            if not article_item:
                self._log.warning("未找到文章元素，返回积分页面")
                self.page.goto(credits_page_url)
                time.sleep(2)
                return

            # 记录当前所有标签页
            handles_before = list(self.page.context.pages)
            self._log.info(f"点击前标签页数量: {len(handles_before)}")

            # 点击文章项的文本区域
            try:
                text_el = article_item.locator('.jq-c-list_community__text').first
                if text_el:
                    text_el.click()
                    self._log.info("已点击文章文本元素")
            except Exception as e:
                try:
                    article_item.click()
                    self._log.info(f"点击文章项: {e}")
                except Exception as e2:
                    self._log.error(f"点击文章失败: {e2}")
                    self.page.goto(credits_page_url)
                    time.sleep(2)
                    return

            # 等待新标签页出现
            time.sleep(5)

            # 检查标签页变化
            handles_after = list(self.page.context.pages)
            self._log.info(f"点击后标签页数量: {len(handles_after)}")
            new_pages = [p for p in handles_after if p not in handles_before]
            self._log.info(f"新标签页数量: {len(new_pages)}")

            if new_pages:
                # 切换到新标签页并阅读
                article_page = new_pages[0]
                article_url = article_page.url
                self._log.info(f"切换到文章标签页: {article_url[:80]}")

                # 在文章页进行滚动，模拟真实阅读行为
                for i in range(3):
                    article_page.evaluate("window.scrollBy(0, 500)")
                    time.sleep(2)
                    article_page.evaluate("window.scrollBy(0, -200)")
                    time.sleep(1)

                # 在文章页停留足够时间确保阅读被服务器记录
                time.sleep(15)
                self._log.info(f"文章阅读完成，准备返回")

                # 关闭文章标签页
                article_page.close()
                time.sleep(1)
            else:
                # 同标签页导航，检测当前 URL
                current_url = self.page.url
                self._log.info(f"未检测到新标签页，当前URL: {current_url}")
                if "community" in current_url and "list" not in current_url:
                    self._log.info("已在文章页，进行滚动阅读")
                    for i in range(3):
                        self.page.evaluate("window.scrollBy(0, 500)")
                        time.sleep(2)
                        self.page.evaluate("window.scrollBy(0, -200)")
                        time.sleep(1)
                    time.sleep(15)
                else:
                    self._log.warning("仍在列表页，文章点击可能失败，尝试JS点击")
                    try:
                        # 尝试用 JavaScript 点击整个文章项
                        self.page.evaluate("(el) => el.click()", article_item.element_handle())
                        time.sleep(5)
                        handles_new = list(self.page.context.pages)
                        new_pages = [p for p in handles_new if p not in handles_before]
                        if new_pages:
                            article_page = new_pages[0]
                            article_url = article_page.url
                            self._log.info(f"JS点击切换到文章标签页: {article_url[:80]}")
                            for i in range(3):
                                article_page.evaluate("window.scrollBy(0, 500)")
                                time.sleep(2)
                            time.sleep(15)
                            article_page.close()
                        else:
                            self._log.warning("JS点击后仍无新标签页")
                            time.sleep(20)
                    except Exception as e:
                        self._log.error(f"JS点击失败: {e}")
                        time.sleep(20)

            # 回到积分页面
            self.page.goto(credits_page_url)
            time.sleep(2)

        except Exception as e:
            self._log.error(f"阅读文章时异常: {e}")
            try:
                self.page.goto(credits_page_url)
                time.sleep(2)
            except Exception:
                pass

    def get_reading_score(self):
        """获取阅读积分（含验证码自动处理）"""
        for attempt in range(1, self.max_attempts + 1):
            self._log.info(f"--- 阅读尝试 {attempt}/{self.max_attempts} ---")

            # 每次尝试前关闭可能存在的对话框
            self._close_validcode_dialog()

            btn, btn_for_click = self._safe_find_btn()
            if not btn:
                self._log.warning("未找到阅读积分按钮")
                time.sleep(2)
                continue

            button_text = btn.inner_text().strip()
            self._log.info(f"按钮文本: 「{button_text}」")

            if button_text == "已完成":
                self._log.info("今日阅读积分已领取")
                return True

            if button_text == "去看看":
                self._log.info("点击「去看看」去阅读文章...")
                btn_for_click.click()
                time.sleep(3)
                self.see_article()
                # 确保切换回积分页面
                self.page.goto("https://www.joinquant.com/view/user/floor?type=creditsdesc")
                time.sleep(3)
                self._handle_captcha_if_present()
                # 重新检查按钮状态
                btn2, _ = self._safe_find_btn()
                if btn2:
                    btn2_text = btn2.inner_text().strip()
                    self._log.info(f"阅读后按钮文本: 「{btn2_text}」")
                time.sleep(2)
                continue

            if button_text == "立即领取":
                self._log.info("点击「立即领取」...")
                btn_for_click.click()
                time.sleep(2)
                self._handle_captcha_if_present()
                time.sleep(2)
                continue

            self._log.warning(f"未知按钮状态: {button_text}")
            time.sleep(2)

        self._log.error("阅读积分获取多次尝试后失败")
        return False