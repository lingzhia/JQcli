#!/usr/bin/env python3
"""签到积分模块 - 支持验证码自动处理"""

import time
import os
import sys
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


class CheckIn:
    """滑块验证码处理器"""

    def __init__(self, page, img_dir=None):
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

            # ddddocr 返回的是缺口中心位置，需减半宽才是正确距离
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
        try:
            return len(self.page.locator("#yth_captchar").all()) > 0
        except Exception:
            return False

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


class CheckIn:
    """签到积分类"""

    # 新版页面：签到卡片在 .floor-credit-card 中，通过 header-title="签到" 定位
    SIGN_CARD_SELECTOR = ".floor-credit-card:has(.header-title:text('签到'))"
    SIGN_BTN_SELECTOR = ".floor-credit-card:has(.header-title:text('签到')) .card-next > button"

    def __init__(self, page, max_attempts=3):
        self.page = page
        self.max_attempts = max_attempts
        self._log = logger.checker

    def _find_sign_card(self):
        """查找签到卡片"""
        cards = self.page.locator(".floor-credit-card").all()
        for card in cards:
            try:
                header = card.locator(".el-card__header").first
                title = header.locator(".header-title").first.text_content().strip()
                if title == "签到":
                    return card
            except Exception:
                continue
        return None

    def _get_captcha_solver(self):
        """获取验证码处理器"""
        return CaptchaSolver(self.page)

    def get_checkin_score(self):
        """获取签到积分（含验证码自动处理）"""
        for attempt in range(1, self.max_attempts + 1):
            self._log.info(f"--- 签到尝试 {attempt}/{self.max_attempts} ---")
            try:
                sign_card = self._find_sign_card()
                if not sign_card:
                    self._log.error("未找到签到卡片")
                    time.sleep(2)
                    continue

                card_next = sign_card.locator(".card-next").first
                buttons = card_next.locator("button").all()
                if not buttons:
                    self._log.error("签到卡片中未找到按钮")
                    time.sleep(2)
                    continue

                qiandao_button = buttons[0]
                button_text = qiandao_button.text_content().strip()
                self._log.info(f"签到按钮文本: 「{button_text}」")

                if button_text == "已签到":
                    self._log.info("今日已签到，无需重复操作")
                    return True

                if button_text == "签到":
                    self._log.info("点击签到按钮...")
                    qiandao_button.click()
                    time.sleep(1)

                    captcha_failed = False
                    if self.page.locator("#yth_captchar").count() > 0:
                        self._log.info("检测到滑块验证码，开始自动识别")
                        solver = self._get_captcha_solver()
                        captcha_result = solver.solve()
                        if not captcha_result:
                            self._log.error("CaptchaSolver.solve() 返回 False")
                            captcha_failed = True
                        time.sleep(2)

                    self._log.debug("验证码处理完成，等待页面响应...")
                    time.sleep(2)

                    # 重新查找签到按钮状态
                    sign_card_after = self._find_sign_card()
                    if sign_card_after:
                        card_next = sign_card_after.locator(".card-next").first
                        buttons = card_next.locator("button").all()
                        if not buttons:
                            self._log.warning("[Checker] 验证码处理后未找到签到按钮，可能页面结构已变化")
                        else:
                            text_after = buttons[0].text_content().strip()
                            self._log.info(f"按钮状态: 「{text_after}」")
                            if text_after == "已签到":
                                self._log.info("签到成功！按钮已变为「已签到」")
                                return True
                            else:
                                self._log.error(f"签到失败！按钮仍为「{text_after}」")
                                if captcha_failed:
                                    return False
                    else:
                        self._log.warning("[Checker] 验证码处理后未找到签到卡片")
            except Exception as e:
                self._log.error(f"签到过程异常: {e}")
            time.sleep(2)

        self._log.error("签到积分获取多次尝试后失败")
        return False