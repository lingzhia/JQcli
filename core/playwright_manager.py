from playwright.sync_api import Error as PlaywrightError, sync_playwright
import configparser
import json
import time
import os
import random
import shutil
import subprocess
import sys

from core.logger import logger
from core import paths


def browser_data_dir():
    """Playwright 持久化 profile 目录：~/.jqcli/browser_data（含 cookie）。"""
    return paths.browser_data_dir()

# 常见真实浏览器 User-Agent 列表
USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]


# 一次性 cookie：OAuth 授权链的 state 参数，流程结束即失效。
# 聚宽每次 OAuth 会写入一条形如 `user-<uid>-oauth-state-<random>` 的 cookie，名字每次都不同，
# 按 (name, domain) 去重对它们无效 → 无限累积。累积几百条后 Cookie 请求头被撑到 200KB+，
# nginx 直接回 400（Request Header Or Cookie Too Large），表现为「策略不存在 / 日志拉不到」。
_EPHEMERAL_COOKIE_MARKERS = ("oauth-state",)


def is_ephemeral_cookie(cookie: dict) -> bool:
    """判断是否为一次性 cookie（OAuth state 等），不应写入持久化文件。"""
    name = str(cookie.get("name") or "").lower()
    return any(marker in name for marker in _EPHEMERAL_COOKIE_MARKERS)


def filter_persistable_cookies(cookies: list[dict]) -> list[dict]:
    """剔除一次性 cookie，避免 cookies 文件无限膨胀撑爆请求头。"""
    return [c for c in cookies if not is_ephemeral_cookie(c)]


def normalize_cookie_for_playwright(cookie: dict) -> dict:
    """把 https 侧写出的 cookie 记录规整成 Playwright `add_cookies` 能接受的形状。

    httpx 的 cookie jar 用 `expires=None` 表示会话 cookie，Playwright 只接受数字
    （-1 = 会话 cookie）。直接透传会报
    `BrowserContext.add_cookies: cookies[N].expires: expected float, got object`，
    整批 cookie 加载失败 → 浏览器模式退化成未登录。
    """
    item = dict(cookie)
    expires = item.get("expires")
    # bool 是 int 的子类，先排除掉再判断数字，避免 True/False 被当成时间戳
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        item["expires"] = -1
    for flag in ("httpOnly", "secure"):
        if flag in item and not isinstance(item[flag], bool):
            item[flag] = bool(item[flag])
    return item


class PlaywrightManager:
    """Playwright 浏览器管理类 - 替代 Selenium WebDriver"""

    def __init__(self, config_file="config.ini"):
        self.config_file = config_file
        self._log = logger.browser
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self._headless = False
        self._is_cookie_mode = False  # 标记是否为 Cookie 模式
        self.chrome_process = None  # subprocess 拉起的 Chrome（仅本进程自己启动时存在）

    # ---------------------------------------------------------------- 启动
    def _launch_persistent_context(self, **kwargs):
        """启动并返回一个持久化 context，默认使用 Playwright 内置 Chromium。

        程序与系统 Chrome 解耦：内置浏览器缺失时直接报错并给出安装指引，
        不再偷偷回退到 `channel="chrome"`——那样会把「机器上装没装 Chrome」
        变成隐藏的运行差异，CI 与本地跑出两套行为。

        需要复现真实 Chrome 时（例如排查浏览器指纹相关的问题），设环境变量
        `JQCLI_PLAYWRIGHT_CHANNEL=chrome` 显式指定，属于开发者主动选择。
        """
        channel = os.environ.get("JQCLI_PLAYWRIGHT_CHANNEL", "").strip()
        if channel:
            kwargs["channel"] = channel
        try:
            return self.playwright.chromium.launch_persistent_context(**kwargs)
        except PlaywrightError as exc:
            message = str(exc)
            if channel or "Executable doesn't exist" not in message:
                raise
            raise RuntimeError(
                "未找到 Playwright 内置 Chromium，请先执行 `playwright install chromium`；"
                "若要改用系统 Chrome，可设 JQCLI_PLAYWRIGHT_CHANNEL=chrome"
            ) from exc

    def init_webdriver(self, debugger_address=None, headless=True):
        """初始化 CDP 浏览器（只服务 CLI 的显式 `--cdp` 开发模式）

        适用范围：默认的 `--browser`/`--agent` 与 hybrid 降级路径都走
        `init_browser_cookie_mode`（Playwright 内置 Chromium，无需系统 Chrome），
        不会进到本方法。这里会启动/接管一个可见的系统 Chrome，因此要求机器上
        装了 Google Chrome 或 Chromium。

        优先尝试通过 CDP 连接到已启动的 Chrome，
        只有连接失败时才启动新的 Chrome 进程（保持登录状态）。

        Returns:
            tuple: (page, new_browser_launched)
        """
        start_time = time.time()
        self._headless = headless
        self._log.info(f"[Playwright] 开始初始化 (headless={headless})")

        # 启动 Playwright
        self.playwright = sync_playwright().start()

        # 优先尝试 CDP 连接已启动的 Chrome（默认尝试本地 9222 端口）
        if debugger_address is None:
            debugger_address = "127.0.0.1:9222"
        try:
            import urllib.request
            # 显式禁用代理探测:urllib 默认会读 macOS 系统代理配置
            # (System Preferences → Network → Proxies),即使 HTTP_PROXY 环境变量没设,
            # 也可能走 PAC 自动代理导致本机 127.0.0.1:9222 拿不到 200 OK
            _no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies={}))
            response = _no_proxy_opener.open(f"http://{debugger_address}/json/version", timeout=3)
            version_data = json.loads(response.read())
            browser_cdp_url = version_data.get("webSocketDebuggerUrl")
            if browser_cdp_url:
                self._log.info(f"[Playwright] 尝试 CDP 连接: {browser_cdp_url}")
                self.browser = self.playwright.chromium.connect_over_cdp(browser_cdp_url)
                self._log.info(f"[Playwright] CDP 连接成功")
                # CDP 连接时，通过 contexts 获取所有 pages
                self.context = self.browser.contexts[0]
                self._inject_anti_detection()
                all_pages = self.browser.contexts[0].pages
                self._log.info(f"[Playwright] contexts[0].pages 数量: {len(all_pages)}")
                for i, p in enumerate(all_pages):
                    self._log.info(f"[Playwright]   第{i}个页面: {p.url}")
                # 查找 JoinQuant 页面（优先选择已登录页面，跳过登录页面）
                joinquant_page = None
                for p in all_pages:
                    if "joinquant" in p.url.lower():
                        # 跳过登录页面
                        if "/user/login" in p.url:
                            continue
                        joinquant_page = p
                        self._log.info(f"[Playwright] 找到 JoinQuant 已登录页面: {p.url}")
                        break
                if joinquant_page:
                    self.page = joinquant_page
                    self.context = joinquant_page.context
                elif all_pages:
                    self.page = all_pages[0]
                    self.context = self.page.context
                    self._log.info(f"[Playwright] 复用已有页面: {self.page.url}")
                else:
                    # 没有已有页面，创建新页面
                    self.context = self.browser.new_context()
                    self.page = self.context.new_page()
                    self._log.info(f"[Playwright] 创建新页面用于 CDP 会话")
                self._log.info(f"[Playwright] 初始化完成，耗时 {time.time() - start_time:.2f}s")
                return self.page, False  # 复用已有浏览器，不清除缓存
        except Exception as e:
            self._log.info(f"[Playwright] CDP 连接失败 ({e})，将启动新浏览器")

        # CDP 连接失败，启动独立的 Chrome 进程（用 subprocess，不绑定 Playwright 生命周期）
        # 先清理可能存在的残留 Chrome 进程，避免端口冲突
        self._cleanup_residual_chrome()

        user_data_dir = browser_data_dir()
        os.makedirs(user_data_dir, exist_ok=True)

        # 清理 user_data_dir 下的 Singleton* 僵尸锁(指向已不存在 PID)
        # 上次异常退出后 lock 文件残留,新 Chrome 会等锁释放卡住 30 秒
        for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            lock_path = os.path.join(user_data_dir, lock_name)
            if os.path.islink(lock_path) or os.path.exists(lock_path):
                try:
                    os.remove(lock_path)
                    self._log.info(f"[Playwright] 已清理僵尸锁: {lock_name}")
                except Exception as e:
                    self._log.warning(f"[Playwright] 清理 {lock_name} 失败: {e}")

        # 查找系统 Chrome（仅 --cdp 需要；--browser 用 Playwright 内置 Chromium）
        chrome_paths = [
            # macOS
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            # Windows：默认安装、Program Files (x86)、用户级安装
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
            # Linux：发行版包管理与 snap/flatpak 的常见落点
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
        chrome_exe = None
        for path in chrome_paths:
            if os.path.exists(path):
                chrome_exe = path
                break
        if chrome_exe is None:
            # 兜底：PATH 里能直接找到的 Chrome/Chromium（Windows 的 chrome.exe 也走这里）
            for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
                chrome_exe = shutil.which(name)
                if chrome_exe:
                    break

        if chrome_exe:
            user_agent = random.choice(USER_AGENTS)
            # 用 subprocess 启动独立的 Chrome 进程
            chrome_args = [
                chrome_exe,
                "--remote-debugging-port=9222",
                f"--user-data-dir={user_data_dir}",
                f"--user-agent={user_agent}",
            ]
            # CDP 模式的浏览器是给人看的：开发阶段要盯着程序点了什么、错在哪一步，
            # 所以这里始终开可见窗口，不做无头。需要无头的是 --agent 的 cookies 模式
            # （CI 场景，走 init_browser_cookie_mode 的 playwright launch）。
            chrome_args.append("--new-window")
            chrome_args.append("--start-maximized")

            self._log.info(f"[Playwright] 启动独立 Chrome 进程")
            self.chrome_process = subprocess.Popen(
                chrome_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # 等待 Chrome 启动
            import urllib.request
            _no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies={}))
            for _ in range(30):
                try:
                    response = _no_proxy_opener.open(f"http://127.0.0.1:9222/json/version", timeout=2)
                    version_data = json.loads(response.read())
                    browser_cdp_url = version_data.get("webSocketDebuggerUrl")
                    if browser_cdp_url:
                        self._log.info(f"[Playwright] Chrome 已启动，CDP 连接中...")
                        break
                    # 端口可达但 CDP WebSocket 端点尚未注册完成,等下一轮
                    time.sleep(1)
                except Exception:
                    time.sleep(1)
            else:
                # 超时前先区分两种失败模式,便于排查
                if self.chrome_process.poll() is not None:
                    rc = self.chrome_process.returncode
                    raise Exception(
                        f"Chrome 进程已退出 (rc={rc}),可能是启动参数/沙箱/--user-data-dir 权限问题"
                    )
                raise Exception(
                    "Chrome 启动超时:进程仍在但 CDP 调试端口 9222 超过 30 秒未就绪 "
                    "(macOS 沙箱初始化慢 + --user-data-dir 首次创建配置),可手动 'lsof -i :9222' 排查"
                )

            self.browser = self.playwright.chromium.connect_over_cdp(browser_cdp_url)
            self._log.info(f"[Playwright] CDP 连接成功")
            # 复用 Chrome 原生的 context，不要创建新的
            self.context = self.browser.contexts[0]
            self._inject_anti_detection()
            if self.context.pages:
                self.page = self.context.pages[0]
            else:
                self.page = self.context.new_page()
            self._log.info(f"[Playwright] 使用 Chrome 原生 context")
        else:
            # 回退到 Playwright 内置 Chrome
            self._log.info(f"[Playwright] 未找到系统 Chrome，使用 Playwright 内置 Chrome")
            user_agent = random.choice(USER_AGENTS)
            self.context = self._launch_persistent_context(
                # CDP 模式一律可见，理由同上（给用户看程序在做什么）。
                headless=False,
                user_data_dir=user_data_dir,
                user_agent=user_agent,
                args=["--new-window", "--remote-debugging-port=9222"]
            )
            self.browser = self.context.browser
            if self.context.pages:
                self.page = self.context.pages[0]
            else:
                self.page = self.context.new_page()
            self._inject_anti_detection()

        self._log.info(f"[Playwright] 初始化完成，耗时 {time.time() - start_time:.2f}s")
        return self.page, True  # 启动了新浏览器，需要清除缓存

    def safe_find_element(self, by, value, timeout=10):
        """安全查找元素"""
        selector = self._by_to_selector(by, value)
        try:
            self.page.wait_for_selector(selector, timeout=timeout * 1000, state="attached")
            return self.page.locator(selector).first
        except Exception as e:
            self._log.warning(f"元素未找到: {selector}")
            return None

    def safe_click_element(self, by, value, timeout=10):
        """安全点击元素"""
        selector = self._by_to_selector(by, value)
        element = self.safe_find_element(by, value, timeout)
        if element:
            try:
                element.scroll_into_view_if_needed()
                element.click()
                return True
            except Exception as e:
                self._log.error(f"点击元素失败: {str(e)}")
                return False
        return False

    def _inject_anti_detection(self):
        """注入反检测脚本，隐藏 webdriver 属性"""
        anti_detection_script = """
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });
        """
        try:
            # 对已有页面注入
            for page in self.context.pages:
                page.add_init_script(anti_detection_script)
            # 对新页面也生效：给 context 添加 init script
            self.context.add_init_script(anti_detection_script)
            self._log.info("[Playwright] 反检测脚本已注入")
        except Exception as e:
            self._log.warning(f"[Playwright] 反检测脚本注入失败: {e}")

    def _by_to_selector(self, by, value):
        """将 Selenium By 转换为 Playwright selector"""
        if isinstance(by, str):
            if "CSS" in by.upper():
                return value
            elif "XPATH" in by.upper():
                return f"xpath={value}"
            elif "ID" in by.upper():
                return f"#{value}"
            elif "NAME" in by.upper():
                return f"[name='{value}']"
            elif "TEXT" in by.upper():
                return f"text={value}"
        return value

    def new_page(self):
        """创建新标签页"""
        self.page = self.context.new_page()
        self._log.info(f"[Playwright] 创建新标签页")
        return self.page

    def close_page(self, page):
        """关闭标签页"""
        if page:
            page.close()
            self._log.info(f"[Playwright] 关闭标签页")

    def get_pages(self):
        """获取所有页面"""
        return self.context.pages

    def _cleanup_residual_chrome(self):
        """清理残留的 Chrome 进程，避免端口冲突

        只在 `--cdp` 启动独立系统 Chrome 之前调用。按平台选工具：Windows 用
        netstat + taskkill，macOS/Linux 用 lsof 与 pgrep。工具缺失时只记日志
        跳过——容器和精简镜像经常不装 lsof，不能因此中断初始化。
        """
        try:
            if sys.platform == "win32":
                self._cleanup_residual_win32()
            else:
                self._cleanup_residual_posix()
        except Exception as e:
            # 清理是尽力而为的前置动作，任何失败都不能挡住后面的 Chrome 启动
            self._log.warning(f"[Playwright] 清理残留 Chrome 进程失败: {e}")

    def _cleanup_residual_posix(self):
        """lsof 与 pgrep 各自独立处理：一种方式失败不影响另一种。"""
        finders = (
            ("lsof", ["lsof", "-i", ":9222", "-t"]),
            ("pgrep", ["pgrep", "-f", "Chrome.*remote-debugging-port=9222"]),
        )
        for name, argv in finders:
            if not shutil.which(name):
                self._log.info(f"[Playwright] 未找到 {name}，跳过该方式的残留进程清理")
                continue
            try:
                result = subprocess.run(argv, capture_output=True, text=True)
                pids = [p for p in result.stdout.split() if p]
                if not pids:
                    continue
                self._log.info(f"[Playwright] 发现残留 Chrome 进程 ({name.upper()}: {pids})，清理中...")
                for pid in pids:
                    try:
                        subprocess.run(["kill", "-9", pid], capture_output=True)
                    except Exception as e:
                        self._log.warning(f"[Playwright] 清理进程 {pid} 失败: {e}")
                time.sleep(1)
                self._log.info("[Playwright] 残留 Chrome 进程已清理")
            except Exception as e:
                self._log.warning(f"[Playwright] {name} 清理残留进程失败: {e}")

    def _cleanup_residual_win32(self):
        """netstat 找 9222 端口的监听进程，taskkill 强制结束。"""
        try:
            out = subprocess.run(
                ["netstat", "-ano"], capture_output=True, text=True
            ).stdout
        except Exception as e:
            self._log.warning(f"[Playwright] netstat 执行失败: {e}")
            return
        pids = set()
        for line in out.splitlines():
            if ":9222" not in line:
                continue
            parts = line.split()
            if len(parts) >= 5 and parts[-1].isdigit():
                pids.add(parts[-1])
        if not pids:
            return
        self._log.info(f"[Playwright] 发现残留 Chrome 进程 (NETSTAT: {sorted(pids)})，清理中...")
        for pid in pids:
            try:
                subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
            except Exception as e:
                self._log.warning(f"[Playwright] 清理进程 {pid} 失败: {e}")

    def quit(self):
        """关闭浏览器

        CDP 连接时不断开连接（browser.close() 会关闭 Chrome），
        只停止 Playwright 即可断开调试会话，Chrome 保持运行。
        subprocess 启动的 Chrome 同理：CDP 模式是给人看的，跑完窗口留着。

        Cookies 模式（launch_persistent_context 创建的 context）：需要关闭浏览器。
        """
        # Cookies 模式：需要关闭浏览器
        if self._is_cookie_mode and self.browser:
            try:
                self.browser.close()
                self._log.info("[Playwright] 浏览器已关闭（Cookie 模式）")
            except Exception as e:
                self._log.warning(f"[Playwright] 关闭浏览器时出错: {e}")
            self._is_cookie_mode = False

        if self.playwright:
            try:
                self.playwright.stop()
                self._log.info("[Playwright] Playwright 已停止")
            except Exception as e:
                self._log.warning(f"[Playwright] 停止时出错: {e}")

        # subprocess 拉起的 Chrome 不属于 Playwright 的托管对象，stop() 不会带走它。
        # CDP 模式的浏览器是给人看的（跑完要能回看它点了什么），所以这里故意
        # 不 terminate，进程保持运行，下次同一条命令会直接接管它、复用登录态。
        if getattr(self, "chrome_process", None) is not None:
            self._log.info("[Playwright] Chrome 进程保持运行（CDP 模式，供下次接管）")

        time.sleep(0.5)

    def screenshot(self, path):
        """页面截图"""
        if self.page:
            self.page.screenshot(path=path)

    def init_browser_cookie_mode(self, cookies_file: str, headless: bool = True):
        """使用 cookies 初始化浏览器（每次新建 isolated context）

        不连接 CDP，每次创建新的 isolated context，加载 cookies 文件实现登录。

        Args:
            cookies_file: cookies JSON 文件路径
            headless: 是否无头模式

        Returns:
            tuple: (page, context)
        """
        start_time = time.time()
        self._headless = headless
        self._is_cookie_mode = True  # 标记为 Cookie 模式
        self._log.info(f"[Playwright] Cookie 模式初始化 (cookies_file={cookies_file}, headless={headless})")

        # 启动 Playwright
        self.playwright = sync_playwright().start()

        # 创建新的 isolated context（不是 CDP 连接）
        user_agent = random.choice(USER_AGENTS)
        self.context = self._launch_persistent_context(
            headless=headless,
            user_data_dir=None,  # cookie 模式不需要持久化 user_data
            user_agent=user_agent,
            args=["--new-window"],
        )
        self.browser = self.context.browser

        # 注入反检测脚本
        self._inject_anti_detection()

        # 获取或创建页面
        if self.context.pages:
            self.page = self.context.pages[0]
        else:
            self.page = self.context.new_page()

        # 加载 cookies
        if not self._load_cookies(cookies_file):
            self._log.warning(f"[Playwright] cookies 加载失败或文件不存在: {cookies_file}")

        self._log.info(f"[Playwright] Cookie 模式初始化完成，耗时 {time.time() - start_time:.2f}s")
        return self.page, self.context

    def _load_cookies(self, cookies_file: str) -> bool:
        """从文件加载 cookies

        Args:
            cookies_file: cookies JSON 文件路径

        Returns:
            bool: 加载是否成功
        """
        if not os.path.exists(cookies_file):
            self._log.warning(f"[Playwright] Cookies 文件不存在: {cookies_file}")
            return False

        try:
            with open(cookies_file, "r") as f:
                cookies = json.load(f)

            # 过滤有效 cookies（并剔除历史遗留的 OAuth state 垃圾，实现自愈）
            valid_cookies = filter_persistable_cookies(
                [c for c in cookies if c.get("name") and c.get("value")]
            )
            dropped = len(cookies) - len(valid_cookies)
            if dropped:
                self._log.info(f"[Playwright] 已跳过 {dropped} 个一次性 cookie（OAuth state）")
            self.context.add_cookies([normalize_cookie_for_playwright(c) for c in valid_cookies])
            self._log.info(f"[Playwright] 已加载 {len(valid_cookies)} 个 cookies")
            return True
        except Exception as e:
            self._log.error(f"[Playwright] Cookies 加载失败: {e}")
            return False

    def save_cookies(self, cookies_file: str) -> bool:
        """保存当前 cookies 到文件

        Args:
            cookies_file: 保存路径

        Returns:
            bool: 保存是否成功
        """
        if not self.context:
            self._log.error("[Playwright] Context 未初始化，无法保存 cookies")
            return False

        try:
            new_cookies = filter_persistable_cookies(self.context.cookies())
            # 合并现有文件中的 cookie，避免覆盖 HTTP 模式依赖的 cookie
            # （如 jupyter-hub-token / _xsrf 等 Playwright context 不返回的 JupyterHub 会话 cookie）
            existing: list[dict] = []
            try:
                with open(cookies_file) as f:
                    existing = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                pass
            existing = filter_persistable_cookies(existing)
            new_keys = {(c.get("name"), c.get("domain", "")) for c in new_cookies}
            for c in existing:
                key = (c.get("name"), c.get("domain", ""))
                if key not in new_keys:
                    new_cookies.append(c)
            os.makedirs(os.path.dirname(cookies_file) or ".", exist_ok=True)
            with open(cookies_file, "w") as f:
                json.dump(new_cookies, f, indent=2)
            self._log.info(f"[Playwright] 已保存 {len(new_cookies)} 个 cookies 到 {cookies_file}（新增 {len(new_cookies) - len(existing)} 个）")
            return True
        except Exception as e:
            self._log.error(f"[Playwright] Cookies 保存失败: {e}")
            return False
