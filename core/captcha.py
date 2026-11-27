"""滑块验证码处理 - 图片截取、距离计算、滑块拖拽"""

import os
import time
import re
import io
import base64
import cv2
from PIL import Image
import ddddocr

from core.logger import logger
from core import paths


def img_dir():
    """截图目录：~/.jqcli/img（验证码与登录页截图含账号信息，不写进项目）。"""
    return paths.img_dir()


class Captcha:
    """滑块验证码处理类"""

    def __init__(self, page, hk_img_path, bg_img_path):
        self.page = page
        self.hk_img_path = hk_img_path
        self.bg_img_path = bg_img_path
        self._log = logger.captcha

    def check_verification_needed(self):
        """检查是否需要验证码"""
        time.sleep(1)
        captcha_elements = self.page.locator("#yth_captchar").all()
        return len(captcha_elements) > 0

    def close_verification_dialog(self):
        """关闭验证码对话框"""
        try:
            close_button = self.page.locator(".el-dialog__headerbtn").first
            if close_button.is_visible():
                close_button.click()
                self._log.info("已点击关闭按钮关闭验证码对话框")
                time.sleep(1)
                return
        except Exception:
            pass
        try:
            self.page.keyboard.press("Escape")
            self._log.info("已通过 ESC 键关闭验证码对话框")
            time.sleep(1)
        except Exception as e:
            self._log.warning("关闭验证码对话框时发生错误: %s", str(e))

    def handle_verification(self, max_attempts=3):
        """处理滑块验证码"""
        attempt_count = 0
        while attempt_count < max_attempts:
            attempt_count += 1
            self._log.info("开始处理滑块验证码，第 %d 次尝试", attempt_count)
            success = self.solve_slider_captcha()
            if success:
                time.sleep(2)
                if not self.check_verification_needed():
                    self._log.info("验证码处理成功")
                    return True
            time.sleep(2)
        self._log.error("验证码处理尝试 %d 次后仍失败", max_attempts)
        self.close_verification_dialog()
        return False

    def solve_slider_captcha(self):
        """解决滑块验证码"""
        try:
            # 等待 xy_img 元素出现
            try:
                self.page.wait_for_selector("#xy_img", timeout=10000)
            except Exception:
                self._log.error("等待 xy_img 元素超时")
                return False

            xy_img_element = self.page.locator("#xy_img").first
            xy_img_base64 = xy_img_element.get_attribute("style")
            self._log.info("滑块图base64获取完成")

            pattern = r"base64,([^\)]+)\"\)"
            matches = re.findall(pattern, xy_img_base64)
            if not matches:
                self._log.error("未能提取到滑块图base64数据")
                return False

            xy_img_base64 = matches[0]
            image_data = base64.b64decode(xy_img_base64)
            image_file = io.BytesIO(image_data)
            image = Image.open(image_file)
            image.save(self.hk_img_path, "PNG")
            self._log.info("滑块图片已保存")

            # 隐藏滑块，获取背景图片
            self.page.evaluate("document.getElementById('xy_img').style.display = 'none';")
            self.get_background_image()
            self.page.evaluate("document.getElementById('xy_img').style.display = '';")
            self._log.info("验证码图片截取完成")

            distance = self.calculate_slider_distance(attempt_count=int(time.time()) % 2)
            self._log.info("计算得到滑块移动距离: %s", distance)

            slider_button = self.page.locator(".valid-code__drag-handle").first
            if slider_button:
                slider_box = slider_button.bounding_box()
                if slider_box:
                    # source_position 是相对于元素 bounding box 左上角的坐标
                    # target_position 也是相对于元素的坐标
                    # 这模仿了 drag_and_drop 的行为
                    center_x = slider_box["width"] / 2
                    center_y = slider_box["height"] / 2
                    # 使用 drag_and_drop，但用 force=True 确保可靠
                    self.page.drag_and_drop(
                        ".valid-code__drag-handle",
                        ".valid-code__drag-handle",
                        source_position={"x": center_x, "y": center_y},
                        target_position={"x": center_x + distance, "y": center_y},
                        steps=20,
                        force=True
                    )
                    self._log.info("滑块拖拽完成")
                    return True
            else:
                self._log.error("找不到滑块按钮")
                return False
        except Exception as e:
            self._log.error("处理滑块验证码时发生错误: %s", str(e))
            return False

    def get_background_image(self):
        """获取验证码背景图片"""
        os.makedirs(img_dir(), exist_ok=True)
        pic_path = os.path.join(img_dir(), "pictures.png")
        self.page.screenshot(path=pic_path)
        page_snap_obj = Image.open(pic_path)
        captcha_element = self.page.locator("#yth_captchar").first
        time.sleep(1)
        box = captcha_element.bounding_box()
        # bounding_box() 返回视口坐标，需补偿页面滚动偏移
        scroll_x = self.page.evaluate("window.scrollX")
        scroll_y = self.page.evaluate("window.scrollY")
        left = box["x"] + scroll_x
        top = box["y"] + scroll_y
        self._log.info("验证码位置 %s * %s (scroll: %s, %s)", left, top, scroll_x, scroll_y)
        right = left + box["width"]
        bottom = top + box["height"]
        image_obj = page_snap_obj.crop((left, top, right, bottom))
        image_obj.save(self.bg_img_path)
        self._log.debug("验证码背景图片存储完成")

    def calculate_slider_distance(self, attempt_count=0):
        """计算滑块移动距离"""
        # 只使用 OpenCV，ddddocr 不稳定
        distance = self.get_pos_cv()
        self._log.info("[滑块距离] 使用 OpenCV 计算得到距离: %s", distance)
        return distance

    def get_pos_cv(self):
        """使用OpenCV计算滑块位置"""
        try:
            bg_img = cv2.imread(self.bg_img_path)
            hk_img = cv2.imread(self.hk_img_path)
            bg_img = cv2.GaussianBlur(bg_img, (5, 5), 0, 0)
            hk_img = cv2.GaussianBlur(hk_img, (5, 5), 0, 0)
            bg_edge = cv2.Canny(bg_img, 200, 400)
            tp_edge = cv2.Canny(hk_img, 200, 400)
            res = cv2.matchTemplate(bg_edge, tp_edge, cv2.TM_CCOEFF_NORMED)
            min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(res)
            self._log.debug("[OpenCV] 模板匹配得分: %.4f, 位置: %s", max_val, max_loc)
            return max_loc[0]
        except Exception as e:
            self._log.error("OpenCV计算距离时发生错误: %s", str(e))
            return 0


class CaptchaSolver:
    """滑块验证码处理器（共享类）"""

    def __init__(self, page, img_dir=None):
        if img_dir is None:
            img_dir = paths.img_dir()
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
        left = box["x"]
        top = box["y"]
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

                self.page.evaluate("document.getElementById('xy_img').style.display='none';")
                self._get_background_image()
                self.page.evaluate("document.getElementById('xy_img').style.display='';")

                distance = self._calc_distance_dddd()
                if distance == 0:
                    distance = self._calc_distance_cv()
                if distance == 0:
                    self._log.error("距离计算为 0，重试")
                    self._close_dialog()
                    time.sleep(1)
                    continue

                if not self._drag_slider(distance):
                    self._close_dialog()
                    time.sleep(1)
                    continue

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