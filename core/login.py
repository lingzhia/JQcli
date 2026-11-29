"""登录流程 - 填表单、处理验证码"""

import os
import time
import random
import configparser
from core.logger import logger
from core.captcha import Captcha
from core import paths


def img_dir():
    """截图目录：~/.jqcli/img（登录页截图含账号信息，不写进项目）。"""
    return paths.img_dir()


class Login:
    """登录流程类"""

    def __init__(self, page, config_file="config.ini", username=None, password=None, debug=False):
        self.page = page
        self.config_file = config_file
        self._log = logger.login
        self.debug = debug
        self.load_config(username, password)

    def load_config(self, username=None, password=None):
        """加载配置文件"""
        config = configparser.ConfigParser()
        config.read(self.config_file, encoding="utf-8")
        if username is None or password is None:
            # 新格式优先：[settings] active_index + [account_N]；旧格式
            # [joinquant] active_account + accountN_username 作为回退
            active_index = config.get("settings", "active_index", fallback="0")
            section = f"account_{active_index}"
            if config.has_section(section):
                username = username or config.get(section, "username", fallback=None)
                password = password or config.get(section, "password", fallback=None)
            if not username or not password:
                active = config.get("joinquant", "active_account", fallback="account1")
                username = username or config.get("joinquant", f"{active}_username", fallback=None)
                password = password or config.get("joinquant", f"{active}_password", fallback=None)
            self.username = username
            self.password = password
        else:
            self.username = username
            self.password = password
        # 图片路径：相对路径基于用户目录（~/.jqcli）解析，与运行期产物一致
        _root = paths.user_dir()
        hk_rel = config.get("paths", "hk_img_path", fallback="img/xy_img.png")
        bg_rel = config.get("paths", "bg_img_path", fallback="img/yzm.png")
        self.hk_img_path = hk_rel if os.path.isabs(hk_rel) else os.path.join(_root, hk_rel)
        self.bg_img_path = bg_rel if os.path.isabs(bg_rel) else os.path.join(_root, bg_rel)
        self.max_verification_attempts = config.getint("settings", "max_verification_attempts", fallback=5)

    def _human_type(self, text):
        """模拟人类打字"""
        for char in text:
            self.page.keyboard.type(char)
            time.sleep(random.uniform(0.05, 0.15))
        time.sleep(random.uniform(0.1, 0.3))

    def _clear_input(self, locator):
        """清空输入框"""
        try:
            elem = self.page.locator(locator).first
            elem.click()
            time.sleep(0.1)
            # 使用 Ctrl+A 全选然后删除
            elem.press("Control+a")
            self.page.keyboard.press("Backspace")
            time.sleep(0.1)
        except Exception as e:
            self._log.warning(f"清空输入框失败: {e}")

    def _random_scroll(self):
        """模拟人类浏览页面时的随机滚动"""
        scroll_count = random.randint(1, 2)
        for _ in range(scroll_count):
            scroll_amount = random.randint(100, 300)
            self.page.evaluate(f"window.scrollBy(0, {scroll_amount})")
            time.sleep(random.uniform(0.3, 0.6))
        if random.random() > 0.5:
            self.page.evaluate(f"window.scrollBy(0, -{random.randint(50, 150)})")
            time.sleep(random.uniform(0.2, 0.4))

    def _click_random_area(self):
        """点击页面随机区域，模拟人类随机焦点"""
        try:
            box = self.page.locator("body").bounding_box()
            if not box or box["width"] < 400 or box["height"] < 500:
                self._log.warning(f"页面尺寸过小，跳过随机点击")
                return
            x = random.randint(100, min(400, box["width"] - 50))
            y = random.randint(200, min(500, box["height"] - 50))
            self.page.mouse.click(x, y)
            time.sleep(random.uniform(0.2, 0.5))
        except Exception as e:
            self._log.warning(f"随机点击失败: {e}")

    PROBE_URL = "https://www.joinquant.com/user/account/getUserInfo"

    def _probe_logged_in(self):
        """用积分接口探测登录态。

        聚宽登录成功后落地页不固定（不一定是 view/user/floor?type=mainFloor），
        按 URL 判断会把成功误判成失败。这里改用「带浏览器 cookie 打一次
        getUserInfo，能拿到积分数据就算登录成功」——这也是用户的验收口径。
        """
        try:
            context = getattr(self.page, "context", None)
            request = getattr(context, "request", None) if context is not None else None
            headers = {
                "x-requested-with": "XMLHttpRequest",
                "accept": "application/json, text/plain, */*",
            }
            if request is not None:
                response = request.get(self.PROBE_URL, headers=headers, timeout=10000)
                if not getattr(response, "ok", False):
                    return False
                data = response.json()
            else:
                # 没有 context.request（真实浏览器里不会发生）时退回页面内 fetch
                data = self.page.evaluate(
                    "() => fetch('/user/account/getUserInfo', {credentials: 'include', "
                    "headers: {'x-requested-with': 'XMLHttpRequest'}})"
                    ".then(r => r.ok ? r.json() : null)"
                )
        except Exception as e:
            self._log.debug(f"登录态探测失败: {e}")
            return False
        if not isinstance(data, dict):
            return False
        return str(data.get("code")) == "00000" and bool(data.get("data"))

    def login_web(self):
        """登录到聚宽平台"""
        self.page.goto("https://www.joinquant.com/user/login/index?type=login")
        time.sleep(2)

        # debug: 登录页加载后截图
        if self.debug:
            self.page.screenshot(path=os.path.join(img_dir(), "login_page.png"))

        # 已经登录就不必再填表：用积分接口探测，不依赖落地 URL
        if self._probe_logged_in():
            self._log.info("已登录（积分接口可访问），跳过登录流程")
            return True

        current_url = self.page.url
        if current_url == "https://www.joinquant.com/user/login/index?type=login":
            # 模拟人类行为：先随机滚动页面
            self._random_scroll()
            time.sleep(random.uniform(0.3, 0.8))

            # 模拟人类：先点击页面空白处
            self._click_random_area()
            time.sleep(random.uniform(0.3, 0.6))

            # 输入用户名
            username_field = self.page.locator("input[name='username']").first
            if username_field:
                username_field.click()
                time.sleep(random.uniform(0.1, 0.2))
                self._clear_input("input[name='username']")
                self._human_type(self.username)
                self._log.info("用户名输入成功")
            else:
                self._log.error("找不到用户名输入框")
                return False

            # 输入密码前随机停顿
            time.sleep(random.uniform(0.4, 0.8))

            password_field = self.page.locator("input[name='pwd']").first
            if password_field:
                password_field.click()
                time.sleep(random.uniform(0.1, 0.2))
                self._clear_input("input[name='pwd']")
                self._human_type(self.password)
                self._log.info("密码输入成功")
            else:
                self._log.error("找不到密码输入框")
                return False

            # 勾选协议前随机停顿
            time.sleep(random.uniform(0.3, 0.6))

            agreement_checkbox = self.page.locator("#agreementBox").first
            if agreement_checkbox:
                if not agreement_checkbox.is_checked():
                    agreement_checkbox.click()
                self._log.info("用户协议已勾选")

            # 点击登录前额外随机等待
            time.sleep(random.uniform(0.6, 1.2))

            # 预检测：登录前先检查是否已有验证码弹窗（某些情况下输入过程中就会触发验证码）
            captcha_pre = Captcha(self.page, self.hk_img_path, self.bg_img_path)
            if captcha_pre.check_verification_needed():
                self._log.info("登录前检测到已有验证码弹窗，先处理")
                if not captcha_pre.handle_verification(self.max_verification_attempts):
                    self._log.error("预检测验证码处理失败")
                    return False
                time.sleep(1)

            login_button = self.page.locator(".login-submit").first
            if login_button:
                # 四种点击策略依次尝试：普通 click → force click → JS click → Enter 提交
                clicked = False
                last_error = None

                # 方法1: 普通 click
                try:
                    login_button.click()
                    self._log.info("登录请求已发送（方法1: 普通click）")
                    clicked = True
                except Exception as e:
                    last_error = e
                    self._log.warning(f"方法1失败: {e}")

                # 方法2: force click
                if not clicked:
                    try:
                        login_button.click(force=True)
                        self._log.info("登录请求已发送（方法2: force click）")
                        clicked = True
                    except Exception as e:
                        last_error = e
                        self._log.warning(f"方法2失败: {e}")

                # 方法3: JS click
                if not clicked:
                    try:
                        self.page.evaluate("(el) => el.click()", login_button.element_handle())
                        self._log.info("登录请求已发送（方法3: JS click）")
                        clicked = True
                    except Exception as e:
                        last_error = e
                        self._log.warning(f"方法3失败: {e}")

                # 方法4: Enter 提交
                if not clicked:
                    try:
                        password_field = self.page.locator("input[name='pwd']").first
                        if password_field:
                            password_field.press("Enter")
                            self._log.info("登录请求已发送（方法4: Enter提交）")
                            clicked = True
                    except Exception as e:
                        last_error = e
                        self._log.warning(f"方法4失败: {e}")

                if not clicked:
                    self._log.error(f"所有登录点击方法均失败: {last_error}")
                    return False

        # debug: 点击登录后截图
        if self.debug:
            self.page.screenshot(path=os.path.join(img_dir(), "login_after_click.png"))

        # 轮询检测验证码或登录成功（最多等 10 秒，每秒检测一次）
        captcha = Captcha(self.page, self.hk_img_path, self.bg_img_path)
        MAX_WAIT = 10
        for i in range(MAX_WAIT):
            # 主要判据：积分接口能访问即登录成功（落地页不固定，URL 判断不可靠）
            if self._probe_logged_in():
                self._log.info("登录成功（积分接口可访问）")
                return True
            if "mainFloor" in self.page.url:
                self._log.info("成功登录到主界面")
                return True
            if captcha.check_verification_needed():
                self._log.info("检测到需要验证码，开始处理")
                if not captcha.handle_verification(self.max_verification_attempts):
                    self._log.error("验证码处理失败")
                    return False
                time.sleep(1)
                continue
            if i < MAX_WAIT - 1:
                time.sleep(1)

        error_elements = self.page.locator(".error_tip").all()
        for err in error_elements:
            if err.is_visible():
                self._log.error("登录错误提示: %s", err.text_content())
                return False

        if self._probe_logged_in() or "mainFloor" in self.page.url:
            self._log.info("登录成功（积分接口可访问）")
            return True
        else:
            self._log.error("登录失败，当前URL: %s", self.page.url)
            os.makedirs(img_dir(), exist_ok=True)
            fail_path = os.path.join(img_dir(), "login_failed.png")
            self.page.screenshot(path=fail_path)
            self._log.info("登录失败截图已保存到 %s", fail_path)
            return False