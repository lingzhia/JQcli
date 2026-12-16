"""
jqcli Python API 主类

AI Agent 通过 JQClient 调用所有功能。
支持 context manager 模式管理浏览器生命周期。
"""

import os
import sys
import time
import json
import re
import shutil
import configparser
from typing import Optional
from datetime import datetime

# 添加项目根目录到路径
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _project_root)

from core.logger import logger
from core import paths
from core.playwright_manager import PlaywrightManager, filter_persistable_cookies
from core.login import Login
from modules.algorithm.strategy_lifecycle import StrategyLifecycle

from api.result import ApiResult
from api.models import (
    BacktestResult,
    StrategyInfo,
    BacktestHistoryRecord,
    FileInfo,
    ScoreTaskResult,
    dict_to_backtest_result,
    dict_to_strategy_info,
    dict_to_backtest_history_record,
    dict_to_file_info,
    dict_to_score_task_result,
)
from api.transport.dispatcher import TransportDispatcher, Mode
from api.decorators import dispatch_op
from transport.client import ApiClient, merge_persisted_cookies


class JQClient:
    """AI Agent 调用主入口

    用法:
        with JQClient() as client:
            result = client.run_score_task()
            if result.success:
                print(result.data.total_score)
    """

    # 登录态缓存相关常量
    STATE_FILE = os.path.join(os.path.expanduser("~/.jqcli"), ".jqcli_state.json")  # 状态文件路径
    LOGIN_CHECK_INTERVAL = 300  # 5分钟间隔（秒）

    def _read_state(self) -> dict:
        """读取状态文件"""
        try:
            if os.path.exists(JQClient.STATE_FILE):
                with open(JQClient.STATE_FILE, "r") as f:
                    return json.load(f)
        except (ValueError, IOError):
            pass
        return {"last_login_check": 0, "username": None}

    def _write_state(self, state: dict) -> None:
        """写入状态文件。临时账号模式（self.account 非空）跳过，避免污染默认账号缓存。"""
        if getattr(self, "account", None) is not None:
            self._log.debug(f"[JQClient] 临时账号模式，跳过 .jqcli_state.json 写入")
            return
        try:
            with open(JQClient.STATE_FILE, "w") as f:
                json.dump(state, f, indent=2)
        except IOError as e:
            self._log.warning(f"状态文件写入失败: {e}")

    def __init__(
        self,
        config_path: str = "config.ini",
        headless: bool = True,
        debug: bool = False,
        account: str | None = None,
        agent: bool = True,
        cookies_file: str | None = None,
        mode: Mode = "hybrid",
        trace_network: bool = False,
    ):
        """
        Args:
            config_path: 配置文件路径（默认 config.ini）
            headless: 是否无头模式运行浏览器
            debug: 是否开启调试模式（保存截图）
            account: 账号名称（account1/account2/account3）
            agent: 浏览器路径是否走 agent 模式（默认 True）：Playwright 内置 Chromium、
                无头、独立 context、用完即关，不依赖系统 Chrome。传 False 走 CDP 开发模式。
                CLI 层只有显式 `--cdp` 会传 False，其余模式（含 --browser/--agent）保持默认。
            cookies_file: cookies 文件路径（默认从配置读取或使用 joinquant_cookies.json）
            mode: 运输模式，hybrid（默认）/ http / browser
            trace_network: 是否录制浏览器网络请求到 HAR 文件(写入 JQCLI/traces/)
        """
        self.config_path = config_path
        # 相对路径相对于 ~/.jqcli 解析，避免 cwd 变化导致读错配置
        if not os.path.isabs(self.config_path):
            user_dir = os.path.expanduser("~/.jqcli")
            if self.config_path == "config.ini":
                # config.ini 默认到 ~/.jqcli/config.ini
                self.config_path = os.path.join(user_dir, self.config_path)
            else:
                self.config_path = os.path.join(_project_root, self.config_path)

        # 确保 ~/.jqcli 目录存在
        user_dir = os.path.dirname(self.config_path)
        if user_dir == os.path.expanduser("~/.jqcli"):
            os.makedirs(user_dir, exist_ok=True)

        self.headless = headless
        self.debug = debug
        self.account = account
        self.agent = agent
        self._mode: Mode = mode
        self._dispatcher: TransportDispatcher | None = None

        self._config = configparser.ConfigParser(interpolation=None)
        if os.path.exists(self.config_path):
            self._config.read(self.config_path, encoding="utf-8")
        else:
            # 首次运行：从模板初始化配置文件，并提示用户。
            # 模板随 core 包一起分发，兼容源码运行与 pip 安装两种形态。
            example_config = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "..", "core", "config.ini.example"
            )
            example_config = os.path.normpath(example_config)
            if os.path.exists(example_config):
                with open(example_config, "r", encoding="utf-8") as f:
                    example_content = f.read()
                with open(self.config_path, "w", encoding="utf-8") as f:
                    f.write(example_content)
                self._config.read(self.config_path, encoding="utf-8")
                logger.main.warning(f"[JQClient] 配置文件不存在，已创建模板: {self.config_path}")
                logger.main.warning(f"[JQClient] 请编辑该文件，填写账号信息后再运行")

        self._username: str = ""
        self._password: str = ""
        self._log = logger.main

        # 账号需先加载，cookies 文件按账号分桶
        self._load_account_config()

        # cookies_file 需在 _config 与账号都确定后再解析
        self.cookies_file = self._resolve_cookies_file(cookies_file)

        self._browser: Optional[PlaywrightManager] = None
        self._page = None
        self._logged_in = False
        # 浏览器是本进程新起的（True）还是接管了已在运行的 Chrome（False）。
        # 只关自己起的那个：接管来的浏览器是用户的进程，杀了等于把用户的窗口一起关掉。
        self._http: Optional[ApiClient] = None

        # 运输层（按需初始化，lazy）
        self._http_transport = None
        self._browser_transport = None

        # 网络抓取配置
        self._trace_network = trace_network
        self._har_path: str | None = None
        #: probe 对照用（designs/11-browser-as-spec.md）：记录本次会话发出的 HTTP 请求
        self._probe_tap = None

    def _init_transports(self):
        """初始化运输层（lazy初始化，浏览器登录后调用）"""
        if self._http is not None and self._http_transport is None:
            from api.transport.http_transport import HttpTransport
            self._http_transport = HttpTransport(
                self._http, self._log, username=self._username,
            )
        if self._browser_transport is None:
            from api.transport.browser_transport import BrowserTransport
            self._browser_transport = BrowserTransport(
                self._browser, self._log, trace_network=self._trace_network,
            )

    def _get_dispatcher(self) -> TransportDispatcher:
        """获取或创建调度器（lazy）"""
        if self._dispatcher is None:
            self._dispatcher = TransportDispatcher(
                http_transport=self._http_transport,
                browser_transport=self._browser_transport,
                mode=self._mode,
                log=self._log,
            )
        return self._dispatcher

    def _dispatch(self, operation: str, http_func, browser_func) -> ApiResult:
        """统一调度接口（用于返回 ApiResult 的操作）"""
        self._init_transports()
        return self._get_dispatcher().dispatch(operation, http_func, browser_func)

    def _dispatch_run_backtest(self, http_func, browser_func):
        """回测专用调度接口"""
        self._init_transports()
        return self._get_dispatcher().dispatch_run_backtest(http_func, browser_func)

    def _load_accounts(self) -> list[dict]:
        """加载所有账号配置（支持新旧格式兼容）

        优先读取 [account_N] 格式；若无则回退到旧 [joinquant] accountN_* 格式。

        Returns:
            list of {"index": int, "name": str, "username": str, "password": str}
        """
        # 1. 尝试新格式 [account_N]
        new_accounts = []
        for section in self._config.sections():
            if section.startswith("account_"):
                try:
                    idx = int(section.split("_", 1)[1])
                except ValueError:
                    continue
                new_accounts.append({
                    "index": idx,
                    "name": self._config.get(section, "name", fallback=""),
                    "username": self._config.get(section, "username", fallback=""),
                    "password": self._config.get(section, "password", fallback=""),
                })

        if new_accounts:
            new_accounts.sort(key=lambda x: x["index"])
            return new_accounts

        # 2. 回退到旧格式 [joinquant] accountN_username/password
        old_accounts = []
        account_map = {
            "account1": ("account1_username", "account1_password"),
            "account2": ("account2_username", "account2_password"),
            "account3": ("account3_username", "account3_password"),
        }
        for name, (u_key, p_key) in account_map.items():
            username = self._config.get("joinquant", u_key, fallback="")
            password = self._config.get("joinquant", p_key, fallback="")
            if username:
                old_idx = int(name[-1]) - 1
                old_accounts.append({
                    "index": old_idx,
                    "name": name,
                    "username": username,
                    "password": password,
                })
        return old_accounts

    def _load_account_config(self):
        """加载当前激活账号的凭据。

        优先级：self.account（临时账号模式）> active_index（默认账号模式）。
        临时账号模式不改 active_index，不改 .jqcli_state.json（由 _write_state 守护）。
        """
        accounts = self._load_accounts()

        if not accounts:
            self._username = ""
            self._password = ""
            return

        # 临时账号模式：self.account 优先于 active_index
        if self.account is not None:
            target_idx = self._resolve_account_to_index(self.account, accounts)
            if target_idx is not None:
                active = next(a for a in accounts if a["index"] == target_idx)
                self._username = active["username"]
                self._password = active["password"]
                self._log.debug(
                    f"[JQClient] 临时账号模式：使用 account_{target_idx} "
                    f"({active['username']})"
                )
                return
            self._log.warning(
                f"[JQClient] --account '{self.account}' 找不到匹配账号，回退到默认账号"
            )

        # 默认账号模式：基于 active_index
        active_index = self._config.getint("settings", "active_index", fallback=0)
        account_map = {a["index"]: a for a in accounts}

        if active_index not in account_map:
            active_index = accounts[0]["index"]

        active = account_map[active_index]
        self._username = active["username"]
        self._password = active["password"]

    def _resolve_account_to_index(self, spec, accounts: list[dict]) -> int | None:
        """把 --account 入参解析成账号 index。

        支持三种形式（按顺序匹配）：
        1. 数字字符串 → 直接当 index
        2. name（account1/account2 等）
        3. username（手机号）

        Args:
            spec: --account 命令行入参
            accounts: _load_accounts() 返回的账号列表

        Returns:
            匹配的 index，找不到返回 None
        """
        if spec is None:
            return None
        # 1) 数字 → 直接当 index
        try:
            idx = int(spec)
            if any(a["index"] == idx for a in accounts):
                return idx
        except (ValueError, TypeError):
            pass
        # 2) name 匹配
        for a in accounts:
            if a["name"] == spec:
                return a["index"]
        # 3) username 匹配
        for a in accounts:
            if a["username"] == spec:
                return a["index"]
        return None

    def _save_cookies(self) -> None:
        """保存当前浏览器 cookies 到文件"""
        if self._browser and self.cookies_file:
            if self._browser.save_cookies(self.cookies_file):
                self._log.info(f"[JQClient] 已保存 cookies 到 {self.cookies_file}")
            else:
                self._log.warning(f"[JQClient] 保存 cookies 失败")

    def _delete_cookies_file(self) -> None:
        """删除当前账号的 cookies 文件(用于 cookie 失效后清理)

        只在 HTTP check_auth_status 检测到聚宽业务失败(cookie 过期)时调用。
        删除后下次 auth status 走"文件不存在"快速路径,避免重复调聚宽。
        """
        if not self.cookies_file:
            return
        try:
            os.remove(self.cookies_file)
            self._log.info(f"[JQClient] 已删除过期 cookies 文件: {self.cookies_file}")
        except FileNotFoundError:
            pass
        except OSError as e:
            self._log.warning(f"[JQClient] 删除 cookies 文件失败: {e}")

    def _resolve_cookies_file(self, cookies_file: str | None = None) -> str:
        """解析 cookies 文件路径

        统一在 ~/.jqcli 下，按账号分桶。

        优先级：显式 cookies_file > self.account（临时账号）> active_index（默认账号）。

        Args:
            cookies_file: 直接指定的 cookies 文件路径（显式传入则不做分桶）

        Returns:
            str: 解析后的 cookies 文件绝对路径
        """
        if cookies_file:
            return os.path.abspath(cookies_file)

        accounts = self._load_accounts()

        # 临时账号模式：用 self.account 对应的 index
        if self.account is not None:
            target_idx = self._resolve_account_to_index(self.account, accounts)
            if target_idx is not None:
                per_account = os.path.join(
                    os.path.expanduser("~/.jqcli"),
                    f"joinquant_cookies_account_{target_idx}.json",
                )
                return per_account

        # 默认账号模式：active_index
        active_index = self._config.getint("settings", "active_index", fallback=0)
        account_map = {a["index"]: a for a in accounts}
        if active_index in account_map:
            active = f"account_{active_index}"
        else:
            active = f"account_{accounts[0]['index']}" if accounts else "account0"

        per_account = os.path.join(os.path.expanduser("~/.jqcli"), f"joinquant_cookies_{active}.json")
        return per_account

    def _ensure_http_client(self) -> ApiResult:
        """确保 HTTP 客户端已初始化（从本地 Cookie 文件加载）

        Cookie 文件不存在时自动通过 HTTP 登录创建，无需先走浏览器。
        """
        if self._http is not None:
            return ApiResult.ok(None)

        if not os.path.exists(self.cookies_file):
            self._log.info(f"[JQClient] Cookie 文件不存在，尝试 HTTP 自动登录")
            login_result = self._do_http_login()
            if not login_result.success:
                return ApiResult.err(f"Cookie 文件不存在且自动登录失败: {login_result.error}")
            # 登录成功后 cookie 文件已写入，继续加载

        try:
            with open(self.cookies_file, "r") as f:
                cookies = json.load(f)

            # 历史文件里可能残留大量 OAuth state 垃圾，不剔除会把请求头撑爆（nginx 400）
            cookies = filter_persistable_cookies(cookies)

            # 从 Cookie 列表提取 cookie 字符串
            cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name") and c.get("value"))

            self._http = ApiClient(
                "https://www.joinquant.com",
                cookie=cookie_str,
                timeout=30,
                cookie_refresher=self._make_cookie_refresher(),
                on_cookie_change=self._make_on_cookie_change(),
            )
            self._http._tap = getattr(self, "_probe_tap", None)
            # 同时初始化 HTTP transport
            from api.transport.http_transport import HttpTransport
            self._http_transport = HttpTransport(
                self._http, self._log, username=self._username,
            )
            return ApiResult.ok(None)
        except Exception as e:
            return ApiResult.err(f"初始化 HTTP 客户端失败: {e}")

    def _do_http_login(self) -> ApiResult[dict]:
        """执行 HTTP 登录：获取 cookie → 保存到文件 → 更新状态缓存

        Returns:
            ApiResult[dict]: 成功时 data 包含 {"cookie_str": "...", "cookies": [...], "username": "..."}
            失败时通过 metadata.is_user_error 标记用户输入错误（密码错、账号错等），
            让上层 dispatcher 知道不应 fallback 到浏览器
        """
        if not self._username or not self._password:
            self._log.warning("[JQClient] HTTP 登录需要用户名和密码")
            return ApiResult.err("HTTP 登录需要用户名和密码", operation="login")

        login_http = ApiClient("https://www.joinquant.com", timeout=30)
        # 登录用的是独立的一次性 client，probe 对照也要能看到它发的请求
        login_http._tap = getattr(self, "_probe_tap", None)
        from api.transport.http_transport import HttpTransport
        transport = HttpTransport(login_http, self._log, username=self._username)
        try:
            result = transport.login_with_password(self._username, self._password)
        finally:
            login_http.close()

        if not result.success:
            self._log.warning(f"[JQClient] HTTP 登录失败: {result.error}")
            # 透传 metadata（如 is_user_error）但排除 operation（由调用方决定）
            extra_meta = {k: v for k, v in (result.metadata or {}).items() if k != "operation"}
            return ApiResult.err(
                result.error or "HTTP 登录失败",
                operation="login",
                **extra_meta,
            )

        new_cookies = result.data["cookies"]
        # 保存 cookies 到文件。
        # 注意：_do_http_login 是主站重新登录，只会拿到主站 cookie；
        # 磁盘上的 JupyterHub 凭证（jupyter-hub-token / user-<uid>）必须保留，
        # 否则每次重登都把研究环境打成未登录（冷启动时会被反复触发）。
        existing: list = []
        try:
            with open(self.cookies_file, "r") as f:
                existing = json.load(f) or []
        except (FileNotFoundError, ValueError, OSError):
            existing = []
        merged_cookies = merge_persisted_cookies(new_cookies, existing)
        os.makedirs(os.path.dirname(self.cookies_file), exist_ok=True)
        with open(self.cookies_file, "w") as f:
            json.dump(merged_cookies, f, indent=2)

        # 转换为 cookie 字符串（含保留下来的 Jupyter 凭证，供 jar 重建用）
        cookie_str = "; ".join(
            f"{c['name']}={c['value']}"
            for c in merged_cookies
            if c.get("name") and c.get("value")
        )
        self._log.info(
            f"[JQClient] HTTP 登录成功，{len(new_cookies)} 个 cookies 已保存"
            f"（保留 {len(merged_cookies) - len(new_cookies)} 个 Jupyter 凭证）"
        )

        # 不更新登录态缓存：HTTP 验证成功不等于浏览器有 cookie（CDP 模式复用 Chrome 会话 cookie
        # 会随浏览器重启失效，让 CDP 流程在 score 时实际验证更可靠）。state.json 仅记录
        # 浏览器登录路径（_do_login / _verify_cdp_mode B 情况）的状态。

        return ApiResult.ok(
            {"cookie_str": cookie_str, "cookies": new_cookies, "username": self._username},
            cookies_count=len(new_cookies),
        )

    def _make_cookie_refresher(self):
        """创建 cookie 自动刷新回调（闭包捕获 self，供 ApiClient 在 401/403 时调用）"""
        def refresh() -> str | None:
            result = self._do_http_login()
            if not result.success:
                return None
            return result.data.get("cookie_str")
        return refresh

    def _make_on_cookie_change(self):
        """创建 cookie 变更回调（供 ApiClient 在 jar 变化时调用，写入 cookie 文件）。

        主要场景：研究环境 OAuth 链完成后，jar 新增 jupyter-hub-token / _xsrf 等 JupyterHub cookie，
        持久化后下次启动 HTTP 模式就能直接用，无需再走浏览器或重新 OAuth。

        写入策略：合并 jar 中所有 cookie + 原文件中 jar 没有的 cookie（保留 cdn 子域 cookie 等），
        避免覆盖原文件里 ApiClient.jar 看不见的同 name 不同 domain 的 cookie。
        """
        import json as _json
        cookies_file = self.cookies_file

        def on_change(cookies: list[dict]) -> None:
            if not cookies_file or not cookies:
                return
            try:
                # 剔除一次性 cookie（OAuth state 每次名字都不同，按 name 去重拦不住，
                # 不清理会无限累积、撑爆请求头导致全站 400）
                cookies = filter_persistable_cookies(cookies)
                # 读取原文件，保留 jar 看不见的 cookie（如 cdn.joinquant.com 子域）
                existing: list[dict] = []
                try:
                    with open(cookies_file) as f:
                        existing = _json.load(f)
                except (FileNotFoundError, _json.JSONDecodeError):
                    pass
                jar_keys = {(c.get("name"), c.get("domain", "")) for c in cookies}
                for c in filter_persistable_cookies(existing):
                    key = (c.get("name"), c.get("domain", ""))
                    if key not in jar_keys:
                        cookies.append(c)
                os.makedirs(os.path.dirname(cookies_file) or ".", exist_ok=True)
                with open(cookies_file, "w") as f:
                    _json.dump(cookies, f, indent=2)
                self._log.info(
                    f"[JQClient] OAuth 链完成，已持久化 {len(cookies)} 个 cookie 到 {cookies_file}"
                )
            except Exception as e:
                self._log.warning(f"[JQClient] cookie 持久化失败: {e}")

        return on_change

    def _ensure_browser(self) -> ApiResult:
        """确保浏览器已初始化并登录"""
        if self._browser is None:
            result = self._init_browser()
            if not result.success:
                return result

        # 清理其他标签页，仅保留聚宽标签页
        self._cleanup_extra_tabs()

        # 检查是否已登录
        if not self._logged_in:
            if self.agent:
                result = self._verify_cookies_mode()
            else:
                result = self._verify_cdp_mode()
            if not result.success:
                return result

        # 确保 BrowserTransport 持有最新的 browser 引用
        # （BrowserTransport 可能在 browser 初始化前就构造了，那时 self._browser 为 None）
        if self._browser is not None and (self._browser_transport is None or self._browser_transport._browser is None):
            from api.transport.browser_transport import BrowserTransport
            self._browser_transport = BrowserTransport(
                self._browser, self._log, trace_network=self._trace_network,
            )

        return ApiResult.ok(None)

    def _init_browser(self) -> ApiResult:
        """初始化浏览器"""
        self._browser = PlaywrightManager(self.config_path)
        try:
            if self.agent:
                # Agent 模式：直接用 cookies 初始化，不尝试 CDP
                self._page, self._context = self._browser.init_browser_cookie_mode(
                    cookies_file=self.cookies_file,
                    headless=self.headless,
                )
                self._log.info("[JQClient] 浏览器初始化完成（Agent 模式）")
            else:
                # CDP 模式（仅 --cdp 传 agent=False 时进入，非默认路径）
                self._page, _ = self._browser.init_webdriver(headless=self.headless)
                self._log.info("[JQClient] 浏览器初始化完成（CDP 模式）")
            return ApiResult.ok(None)
        except Exception as e:
            self._log.error(f"[JQClient] 浏览器初始化失败: {e}")
            # 浏览器初始化失败时清除登录态缓存（Agent/CDP 两种模式共用此兜底）
            state = self._read_state()
            if "last_login_check" in state:
                del state["last_login_check"]
            if "username" in state:
                del state["username"]
            self._write_state(state)
            self._log.info("[JQClient] 已清除登录态缓存")
            return ApiResult.err(f"浏览器初始化失败: {e}")

    def _verify_cookies_mode(self) -> ApiResult:
        """验证 Cookie 模式登录状态"""
        try:
            self._browser.page.goto("https://www.joinquant.com/usercenter/index", wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
            current_url = self._browser.page.url

            if "mainFloor" in current_url or "creditsdesc" in current_url or "usercenter" in current_url:
                self._log.info("[JQClient] Agent 模式：已登录")
                self._logged_in = True
                return ApiResult.ok(None)

            # 如果跳转到登录页，说明 cookies 无效，尝试自动登录
            if "login" in current_url:
                self._log.warning("[JQClient] Cookie 已过期或无效，尝试自动刷新...")

                # 使用 Login 类重新登录
                login = Login(self._browser.page, config_file=self.config_path, username=self._username, password=self._password, debug=self.debug)
                if login.login_web():
                    # 登录成功后保存 cookies
                    if self._browser.save_cookies(self.cookies_file):
                        self._log.info(f"[JQClient] Agent 模式：自动刷新 cookies 成功，保存到 {self.cookies_file}")
                    else:
                        self._log.warning("[JQClient] Agent 模式：登录成功但保存 cookies 失败")
                    self._logged_in = True
                    return ApiResult.ok(None)
                else:
                    self._log.error("[JQClient] Agent 模式：自动刷新登录失败")
                    return ApiResult.err("Cookies 已过期，自动刷新登录失败")

        except Exception as e:
            self._log.error(f"[JQClient] Agent 模式验证失败: {e}")
            return ApiResult.err(f"Agent 模式验证失败: {e}")
        return ApiResult.ok(None)

    def _verify_cdp_mode(self) -> ApiResult:
        """验证 CDP 模式登录状态

        逻辑（三步走）：
        1. 缓存有效 → 直接跳过
        2. 缓存无效 → 打开 floor?type=setting 页面
           - 跳转到登录页 → session 失效，直接登录
           - 没跳转 → 提取手机号验证
             * 手机号匹配 → 更新缓存，继续
             * 手机号不匹配 → 跳转登录页，登录正确账号
        """
        state = self._read_state()
        elapsed = time.time() - state.get("last_login_check", 0)
        cached_username = state.get("username")

        # 情况 A：缓存有效（<300秒）+ 手机号匹配 → 直接跳过登录
        if elapsed < JQClient.LOGIN_CHECK_INTERVAL and cached_username == self._username:
            self._log.info(f"[JQClient] 登录态缓存有效（{int(elapsed)}秒前已检查），手机号匹配，跳过登录")
            self._logged_in = True
            return ApiResult.ok(None)

        # 情况 B：缓存无效或手机号不匹配，需要从页面验证
        self._log.info(f"[JQClient] 缓存无效或手机号不匹配（elapsed={int(elapsed)}秒，cached={cached_username}），通过页面验证")

        # 查找聚宽已有标签页
        joinquant_page = None
        try:
            all_pages = self._browser.context.pages if self._browser.context else [self._browser.page]
            for p in all_pages:
                if "joinquant" in p.url.lower():
                    if "/user/login" in p.url:
                        continue
                    joinquant_page = p
                    self._log.info(f"[JQClient] 切换到聚宽已有标签页: {p.url[:60]}")
                    break
        except Exception as e:
            self._log.warning(f"[JQClient] 获取页面列表失败: {e}")

        # 确定要操作的页面
        if joinquant_page:
            page = joinquant_page
        else:
            # 没有聚宽页面，检查当前页面是否可用
            page = self._browser.page
            try:
                _ = page.url  # 触发 detached frame 检测
            except Exception:
                self._log.info("[JQClient] 当前页面已失效，创建新页面")
                if self._browser.context:
                    page = self._browser.context.new_page()
                elif self._browser.browser:
                    page = self._browser.browser.new_page()
                else:
                    return ApiResult.err("无法创建新页面", operation="login")
                self._browser.page = page
                self._page = page

        # 步骤1：打开 floor?type=setting，检查是否跳转到登录页
        try:
            page.goto("https://www.joinquant.com/view/user/floor?type=setting", wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            # 页面 goto 失败（frame detached），尝试创建新页面重试
            if "detached" in str(e).lower() or "target" in str(e).lower():
                self._log.info(f"[JQClient] 页面导航失败 ({e})，创建新页面重试")
                if self._browser.context:
                    page = self._browser.context.new_page()
                    self._browser.page = page
                    self._page = page
                    page.goto("https://www.joinquant.com/view/user/floor?type=setting", wait_until="domcontentloaded", timeout=30000)
                else:
                    return ApiResult.err("无法创建新页面", operation="login")
            else:
                raise
        time.sleep(2)

        # 检查 session 是否失效（跳转到登录页）
        if "/user/login" in page.url:
            self._log.info("[JQClient] session 已失效，跳转登录页")
            # 尝试注入 jqcli 缓存的 cookies 恢复 session，失败再走完整登录
            if self._try_inject_cookies_to_cdp(page):
                self._log.info("[JQClient] cookies 注入后页面恢复，继续验证手机号")
                # 注入成功，继续下面的手机号提取流程
            else:
                return self._do_login()

        # 步骤2：session 未失效，提取手机号验证
        phone = self._extract_phone_from_page(page)
        if phone:
            if phone == self._username:
                # 手机号匹配，更新缓存
                state = self._read_state()
                state["last_login_check"] = time.time()
                state["username"] = phone
                self._write_state(state)
                self._log.info(f"[JQClient] 手机号验证通过（{phone}），已登录")
                self._logged_in = True
                self._save_cookies()
                return ApiResult.ok(None)
            else:
                # 步骤3：手机号不匹配，跳转到登录页登录正确账号
                self._log.warning(f"[JQClient] 页面手机号 {phone} 与配置账号 {self._username} 不匹配，跳转登录页")
                page.goto("https://www.joinquant.com/user/login/index?type=login", wait_until="domcontentloaded", timeout=30000)
                time.sleep(2)
                return self._do_login()
        else:
            # 提取手机号失败，执行登录
            return self._do_login()

    def _try_inject_cookies_to_cdp(self, page) -> bool:
        """CDP 模式下 session 失效时，尝试把 jqcli 缓存的 cookies 注入当前 context。

        成功返回 True（页面已恢复非登录态），失败返回 False。
        """
        if not self.cookies_file or not os.path.exists(self.cookies_file):
            self._log.info("[JQClient] 没有缓存的 cookies 文件，跳过注入")
            return False

        try:
            with open(self.cookies_file, "r") as f:
                cookies = json.load(f)
        except Exception as e:
            self._log.warning(f"[JQClient] 读取 cookies 文件失败: {e}")
            return False

        # 剔除一次性 cookie，避免把历史垃圾重新灌回浏览器
        cookies = filter_persistable_cookies(cookies) if isinstance(cookies, list) else cookies

        if not isinstance(cookies, list) or not cookies:
            self._log.info("[JQClient] cookies 文件为空，跳过注入")
            return False

        # 过滤有效 cookies，确保有 domain（Playwright add_cookies 需要）
        valid_cookies = []
        for c in cookies:
            if not isinstance(c, dict):
                continue
            name = c.get("name")
            value = c.get("value")
            if not name or not value:
                continue
            domain = c.get("domain", "")
            # jqcli 保存的 cookies 有些 domain 是空字符串（来自 httpx jar 的 www.joinquant.com）
            # 统一补成 www.joinquant.com，确保能注入 CDP context
            if not domain:
                domain = "www.joinquant.com"
            # httpx jar 用 expires=None 表示会话 cookie，Playwright 只认数字（-1 = 会话）
            expires = c.get("expires")
            if isinstance(expires, bool) or not isinstance(expires, (int, float)):
                expires = -1
            valid_cookies.append({
                "name": name,
                "value": value,
                "domain": domain,
                "path": c.get("path", "/"),
                "expires": expires,
                "httpOnly": c.get("httpOnly", False),
                "secure": c.get("secure", False),
                "sameSite": c.get("sameSite", "Lax"),
            })

        if not valid_cookies:
            self._log.info("[JQClient] 没有可注入的有效 cookies")
            return False

        try:
            context = page.context
            context.add_cookies(valid_cookies)
            self._log.info(f"[JQClient] 已向 CDP context 注入 {len(valid_cookies)} 个 cookies")
        except Exception as e:
            self._log.warning(f"[JQClient] 注入 cookies 到 CDP context 失败: {e}")
            return False

        # 注入后重新访问目标页，检查是否仍跳转登录页
        try:
            page.goto("https://www.joinquant.com/view/user/floor?type=setting", wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
            if "/user/login" not in page.url:
                self._log.info("[JQClient] cookies 注入成功，页面已恢复登录态")
                return True
            self._log.info("[JQClient] cookies 注入后仍跳转登录页，cookies 已失效")
            return False
        except Exception as e:
            self._log.warning(f"[JQClient] 注入 cookies 后刷新页面失败: {e}")
            return False

    def _extract_phone_from_page(self, page) -> str | None:
        """从账号设置页面提取手机号

        前提：调用方已跳转到 floor?type=setting 页面，且未跳转到登录页

        逻辑：
        1. 点击"账号安全"tab
        2. 用 JS 提取手机号

        Args:
            page: Playwright page 对象（已处于 floor?type=setting 页面）

        Returns:
            str | None: 提取到的手机号，失败返回 None
        """
        try:
            time.sleep(3)  # 等待页面完全加载

            # 使用 JavaScript 点击"账号安全"tab（避免在 evaluate 字符串中使用 return）
            try:
                page.evaluate("""
                    var found = false;
                    document.querySelectorAll('a, span, div, li').forEach(function(el) {
                        if (!found && el.textContent.trim() === '账号安全') {
                            el.click();
                            found = true;
                        }
                    });
                """)
                self._log.info("[JQClient] 已点击账号安全tab")
                time.sleep(2)
            except Exception as e:
                self._log.warning(f"[JQClient] 点击账号安全tab失败: {e}")

            # 使用 JavaScript 查找手机号（保留"手机号"标签过滤，但去掉长度限制）
            try:
                result = page.evaluate("""
                    var phone = null;
                    var all = document.querySelectorAll('*');
                    for (var i = 0; i < all.length; i++) {
                        var text = all[i].textContent || '';
                        // 保留"手机号"标签过滤，避免匹配到无关的11位数字
                        if (text.includes('手机号')) {
                            var match = text.match(/1[3-9]\\d{9}/);
                            if (match) {
                                phone = match[0];
                                break;
                            }
                        }
                    }
                    phone;
                """)
                if result:
                    self._log.info(f"[JQClient] 从页面提取到手机号: {result}")
                    return result
            except Exception as e:
                self._log.warning(f"[JQClient] 查找手机号失败: {e}")

            self._log.warning("[JQClient] 页面中未找到手机号")
            return None

        except Exception as e:
            self._log.warning(f"[JQClient] 获取手机号失败: {e}")
            return None

    def _do_login(self) -> ApiResult:
        """执行登录"""
        login = Login(self._browser.page, config_file=self.config_path, username=self._username, password=self._password)
        try:
            if not login.login_web():
                return ApiResult.err("登录失败，请检查账号密码和验证码")

            # 登录成功后，从页面提取真实手机号并写入缓存
            phone = self._extract_phone_from_page(self._browser.page)
            if phone:
                state = self._read_state()
                state["last_login_check"] = time.time()
                state["username"] = phone
                self._write_state(state)
                self._log.info(f"[JQClient] 登录完成，手机号验证通过（{phone}）")
            else:
                # 无法提取手机号时，使用配置中的手机号（兜底）
                state = self._read_state()
                state["last_login_check"] = time.time()
                state["username"] = self._username
                self._write_state(state)
                self._log.warning("[JQClient] 登录完成，但无法从页面提取手机号，使用配置手机号")

            self._logged_in = True
            self._save_cookies()
            return ApiResult.ok(None)
        except Exception as e:
            self._log.error(f"[JQClient] 登录异常: {e}")
            return ApiResult.err(f"登录异常: {e}")

    # ===== 生命周期管理 =====

    def login(self) -> ApiResult[dict]:
        """执行登录

        HTTP 优先：用账号密码 HTTP 登录 /user/login/doLoginByText 获取 cookie
        失败 fallback 浏览器：打开浏览器完成登录（可处理验证码）

        Returns:
            ApiResult[dict]: 成功时 data 包含 {"logged_in": True}
        """

        def http_func():
            login_result = self._do_http_login()
            if not login_result.success:
                # 透传 metadata（如 is_user_error=True），让 dispatcher 知道是否 fallback
                return login_result

            # 重新初始化 HTTP 客户端，使用新 cookie
            self._http = None
            self._http_transport = None
            init_result = self._ensure_http_client()
            if not init_result.success:
                self._log.warning(f"[JQClient] 重新初始化 HTTP 客户端失败: {init_result.error}")

            self._logged_in = True
            return ApiResult.ok({"logged_in": True, "username": self._username})

        def browser_func():
            result = self._ensure_browser()
            if not result.success:
                return ApiResult.err(result.error, operation="login")
            return ApiResult.ok({"logged_in": True, "username": self._username})

        return self._dispatch("login", http_func, browser_func)

    def keep_alive(self) -> ApiResult[None]:
        """保持会话活跃（延长浏览器生命周期）

        Returns:
            ApiResult[None]
        """
        if self._browser is None:
            return ApiResult.err("浏览器未初始化，请先调用 login()")
        self._log.info("[JQClient] keep_alive")
        return ApiResult.ok(None)

    def logout(self) -> ApiResult[None]:
        """关闭浏览器，结束会话

        Returns:
            ApiResult[None]
        """
        self._log.info("[JQClient] 关闭浏览器")
        if self._browser:
            try:
                self._browser.quit()
            except Exception as e:
                self._log.warning(f"[JQClient] 关闭浏览器时出错: {e}")
            self._browser = None
            self._page = None
            self._logged_in = False
        return ApiResult.ok(None)

    def __enter__(self) -> "JQClient":
        """context manager 入口"""
        return self

    def __exit__(self, *args) -> None:
        """context manager 退出

        - CDP 模式：保留浏览器（无论接管已有 Chrome 还是自己拉起一个）——
          这条路是给人看的，程序跑完窗口要留着，方便回看它到底点了什么。
        - Agent 模式：关闭浏览器（每次创建独立 context，执行后关闭）
        """
        # 任务结束前先 dump HAR(必须在浏览器/transport 还活着时调用)
        if self._browser_transport is not None and self._trace_network:
            self._har_path = self._browser_transport.dump_har()

        if self.agent:
            self._log.info("[JQClient] Agent 模式：关闭浏览器")
            if self._browser:
                self._browser.quit()
                self._browser = None
                self._page = None
                self._logged_in = False
        else:
            self._log.info("[JQClient] CDP 模式：保留浏览器状态")

    @property
    def har_path(self) -> str | None:
        """最近一次 dump 出来的 HAR 文件路径(未启用 trace_network 时为 None)"""
        return self._har_path

    def check_auth_status(self) -> ApiResult[dict]:
        """检查当前认证状态

        HTTP 模式：通过 getUserInfo 验证 cookie 有效性和手机号匹配
        浏览器模式：检查页面 URL 判断登录态
        """

        def http_func():
            result = self._ensure_http_client()
            if not result.success:
                # Cookie 文件不存在/不可用 → 直接返回,不发 HTTP 请求
                return ApiResult.ok({
                    "authenticated": False,
                    "mode": "http",
                    "status": "no_cookie_file",
                    "reason": "Cookie 文件不存在",
                })
            status_result = self._http_transport.check_auth_status()
            # 业务失败(cookie 失效)→ 删除 cookies 文件,下次直接走快速路径
            if status_result.data.get("status") == "expired":
                self._delete_cookies_file()
            return status_result

        def browser_func():
            state = self._read_state()
            cached_username = state.get("username")
            last_check = state.get("last_login_check", 0)
            elapsed = time.time() - last_check

            if not self._browser:
                return ApiResult.ok({
                    "authenticated": False,
                    "mode": "browser",
                    "reason": "浏览器未启动",
                    "cached_username": cached_username,
                    "cache_age_seconds": int(elapsed),
                })

            try:
                page_url = self._browser.page.url if self._browser.page else ""
            except Exception:
                page_url = ""

            is_logged_in = self._logged_in or any(
                kw in page_url for kw in ["mainFloor", "creditsdesc", "usercenter"]
            )

            if is_logged_in:
                return ApiResult.ok({
                    "authenticated": True,
                    "mode": "browser",
                    "browser_connected": True,
                    "page_url": page_url,
                    "cached_username": cached_username,
                    "cache_valid": elapsed < JQClient.LOGIN_CHECK_INTERVAL,
                    "cache_age_seconds": int(elapsed),
                })
            else:
                return ApiResult.ok({
                    "authenticated": False,
                    "mode": "browser",
                    "reason": "未检测到登录状态",
                    "browser_connected": True,
                    "page_url": page_url,
                    "cached_username": cached_username,
                    "cache_age_seconds": int(elapsed),
                })

        return self._dispatch("check_auth_status", http_func, browser_func)

    def update_auth(self) -> ApiResult[dict]:
        """检查登录状态和手机号，更新缓存；失效时自动登录

        HTTP 模式：通过 getUserInfo 验证，失效时 HTTP 登录
        浏览器模式：强制刷新页面检查，失效时浏览器登录
        """

        def http_func():
            # 1. 尝试初始化 HTTP 客户端（基于已有 cookie 文件）
            init_result = self._ensure_http_client()

            # 2. 如果有 cookie，先验证登录状态
            auth = None
            if init_result.success:
                auth = self._http_transport.check_auth_status()
                if auth.success and auth.data.get("authenticated") and auth.data.get("phone_match"):
                    # 不更新登录态缓存：HTTP 验证成功不等于浏览器有 cookie（见 _do_http_login 注释）。
                    self._logged_in = True
                    return auth

            # 3. 没有 cookie / cookie 失效 / 手机号不匹配 → 尝试 HTTP 密码登录
            if not self._username or not self._password:
                if not init_result.success:
                    return ApiResult.err(
                        "未配置账号密码，且无 cookie 文件，无法登录",
                        operation="update_auth",
                    )
                # 无密码配置但有 cookie 文件 —— 返回当前状态
                return auth

            login_result = self.login()
            if login_result.success:
                auth = self._http_transport.check_auth_status()
                if auth.success:
                    auth.data["cookies_updated"] = True
                return auth

            # 4. 登录失败 → 透传错误和 metadata（is_user_error=True 表示密码/账号错）
            #    dispatcher 看到 is_user_error 会跳过 fallback 到浏览器（密码错浏览器也没用）
            #    注意：必须排除 operation 字段，否则会和显式传入的 operation 冲突
            extra_meta = {k: v for k, v in (login_result.metadata or {}).items() if k != "operation"}
            return ApiResult.err(
                login_result.error or "HTTP 登录失败",
                operation="update_auth",
                **extra_meta,
            )

        def browser_func():
            # 强制刷新：清除缓存时间戳，让 _verify_cdp_mode 做完整检查
            state = self._read_state()
            state["last_login_check"] = 0
            self._write_state(state)
            self._logged_in = False

            result = self._ensure_browser()
            if not result.success:
                return ApiResult.err(result.error, operation="update_auth")

            state = self._read_state()
            return ApiResult.ok({
                "authenticated": True,
                "mode": "browser",
                "phone": state.get("username", ""),
                "phone_match": state.get("username") == self._username,
                "cache_age_seconds": 0,
            })

        return self._dispatch("update_auth", http_func, browser_func)

    def save_cookies(self, cookies_file: str | None = None) -> ApiResult:
        """保存当前登录态 cookies 到文件

        Args:
            cookies_file: 保存路径（None 则使用实例的 cookies_file）

        Returns:
            ApiResult: 保存结果
        """
        if self._browser is None:
            return ApiResult.err("浏览器未初始化")

        target_file = cookies_file or self.cookies_file
        if self._browser.save_cookies(target_file):
            self._log.info(f"[JQClient] Cookies 已保存: {target_file}")
            return ApiResult.ok({"cookies_file": target_file})
        return ApiResult.err("保存 cookies 失败")

    def _cleanup_extra_tabs(self):
        """清理其他标签页，仅保留聚宽标签页"""
        if self._browser is None:
            return
        all_pages = self._browser.get_pages()
        joinquant_page = None
        for p in all_pages:
            if "joinquant" in p.url.lower() and "/user/login" not in p.url:
                joinquant_page = p
                break

        if joinquant_page and len(all_pages) > 1:
            self._log.info(f"[JQClient] 找到聚宽标签页，开始清理其他标签页（当前共 {len(all_pages)} 个）")
            main_page = joinquant_page
            pages_to_close = [p for p in all_pages if p != main_page]
            for p in pages_to_close:
                try:
                    p.close()
                    self._log.debug(f"[JQClient] 已关闭: {p.url[:50]}")
                except Exception as e:
                    self._log.debug(f"[JQClient] 关闭标签页失败: {e}")
            self._browser.page = main_page
            self._page = main_page
            self._log.info("[JQClient] 已关闭其他标签页，仅保留聚宽标签页")

    # ===== 回测辅助方法 =====

    def _find_backtest_log(
        self,
        strategy_name: str,
        backtest_id: str,
        runtime: str = "",
        start_date: str = "",
        end_date: str = "",
        capital: int | None = None,
    ) -> tuple[str | None, str | None]:
        """在研究环境 logs/ 目录中查找匹配的回测日志（调度层，仅负责路由）

        匹配策略（按优先级,具体由 transport.research.find_backtest_log 实现）：
        1. 按 runtime 段(mode + YYYYMMDD + HHMM)精确匹配,jqtool 写的日志都用此格式
        2. 按 start_date / end_date / capital 精确匹配(兼容旧调用)
        3. 策略名兜底匹配
        """
        if self._mode == "browser":
            if self._browser_transport is None:
                return None, None
            result = self._browser_transport.find_backtest_log(
                strategy_name, backtest_id,
                runtime=runtime,
                start_date=start_date, end_date=end_date, capital=capital,
            )
        else:
            # http / hybrid
            if self._http_transport is None:
                return None, None
            result = self._http_transport.find_backtest_log(
                strategy_name, backtest_id,
                runtime=runtime,
                start_date=start_date, end_date=end_date, capital=capital,
            )

        if result.success:
            data = result.data
            log_name, notes = (None, None)
            if isinstance(data, tuple):
                log_name, notes = data
            elif data is not None:
                log_name = data
            # fallback: notes 经 HTTP/浏览器 transport 透传到 metadata
            if notes is None and result.metadata:
                notes = result.metadata.get("notes")
            if log_name:
                note_suffix = f" ({notes})" if notes else ""
                self._log.info(f"[JQClient] 通过 {self._mode} 匹配到日志: {log_name}{note_suffix}")
            else:
                if notes:
                    self._log.info(f"[JQClient] 通过 {self._mode} 未匹配到日志 ({notes})")
            return log_name, notes
        self._log.warning(f"[JQClient] 查找日志失败({self._mode}): {result.error}")
        return None, None

    def _parse_capital_from_log_name(self, log_name: str) -> Optional[int]:
        """从日志文件名解析起始资金"""
        m = re.search(r'_(\d{8})_\d{4}_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})_(\d+)\.log$', log_name)
        return int(m.group(4)) if m else None

    def _result_dir_name(self, strategy_dir: str, log_name: str, started_at: datetime = None) -> str:
        """结果目录名：backtest_<策略目录名>_<运行时间>_<开始日期>_<结束日期>_<资金>

        日期不带横线、时间到秒；与 LingRun 的 result_ling 目录同名同构。
        """
        strategy = os.path.basename(os.path.normpath(strategy_dir))
        m = re.search(r'_(\d{8})_\d{4}_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})_(\d+)\.log$', log_name)
        run_time = (started_at or datetime.now()).strftime('%Y%m%d_%H%M%S')
        if not m:
            return f"backtest_{strategy}_{run_time}"
        start = m.group(2).replace('-', '')
        end = m.group(3).replace('-', '')
        return f"backtest_{strategy}_{run_time}_{start}_{end}_{m.group(4)}"

    def _download_log_and_organize(self, strategy_name: str, log_name: str, local_file_path: str, backtest_result: dict = None, started_at: datetime = None):
        """下载日志并整理到 result_jq/ 目录

        Args:
            strategy_name: 策略名称
            log_name: 日志文件名
            local_file_path: 本地策略文件路径
            backtest_result: 回测结果字典
            started_at: 回测启动时间（结果目录名里的运行时间）
        """
        # 确定输出目录
        strategy_dir = os.path.dirname(os.path.abspath(local_file_path)) if local_file_path else os.getcwd()
        result_dir = os.path.join(strategy_dir, "result_jq")
        os.makedirs(result_dir, exist_ok=True)

        # 下载日志 — 根据模式选择传输方式
        log_path = f"logs/{log_name}"
        if self._mode == "browser":
            dl_result = self._browser_transport.download_research_file(log_path, result_dir)
            saved = dl_result.data if dl_result.success else None
        else:
            # http / hybrid：走纯 HTTP 下载
            dl_result = self._http_transport.download_research_file(log_path, result_dir)
            saved = dl_result.data if dl_result.success else None

        if not saved:
            self._log.warning(f"[JQClient] 日志下载失败: {log_path}")
            return False

        self._log.info(f"[JQClient] 日志已下载: {saved}")

        # 整理到子目录（目录名按策略目录名统一规范，内部文件名与目录名同 stem）
        dir_name = self._result_dir_name(strategy_dir, log_name, started_at)
        target_dir = os.path.join(result_dir, dir_name)
        os.makedirs(target_dir, exist_ok=True)

        # 移动日志
        log_file_name = dir_name + os.path.splitext(os.path.basename(saved))[1]
        shutil.move(saved, os.path.join(target_dir, log_file_name))
        # 复制策略文件（如果存在）
        if local_file_path and os.path.exists(local_file_path):
            strategy_copy = os.path.join(target_dir, f"{strategy_name}.py")
            shutil.copy(local_file_path, strategy_copy)

        summary_saved = False
        html_saved = False

        # 保存回测结果摘要
        if backtest_result:
            summary_path = os.path.join(target_dir, "summary.json")
            try:
                with open(summary_path, "w", encoding="utf-8") as f:
                    json.dump(backtest_result, f, ensure_ascii=False, indent=2)
                summary_saved = True
                self._log.info(f"[JQClient] 回测结果摘要已保存: {summary_path}")
            except Exception as e:
                self._log.warning(f"[JQClient] 保存回测结果摘要失败: {e}")

            # 生成 HTML 可视化报告
            if backtest_result.get("status") == "回测完成":
                try:
                    from modules.algorithm.backtest_report import generate_backtest_html_report
                    html_path = os.path.join(target_dir, "report.html")
                    generate_backtest_html_report(backtest_result, output_path=html_path)
                    html_saved = True
                    self._log.info(f"[JQClient] HTML 报告已生成: {html_path}")
                except Exception as e:
                    self._log.warning(f"[JQClient] HTML 报告生成失败: {e}")

        # 自动解析交易/持仓(按父项目策略目录 skill 规范,纯本地)
        log_full_path = os.path.join(target_dir, log_file_name)
        try:
            from modules.parse import parse_trades, parse_holdings
            stem = dir_name
            trades = parse_trades(log_full_path)
            holdings = parse_holdings(log_full_path)
            with open(os.path.join(target_dir, f"{stem}.trades.json"), "w", encoding="utf-8") as f:
                json.dump(trades, f, ensure_ascii=False, indent=2)
            with open(os.path.join(target_dir, f"{stem}.holdings.json"), "w", encoding="utf-8") as f:
                json.dump(holdings, f, ensure_ascii=False, indent=2)
            self._log.info(
                f"[JQClient] 已解析: {len(trades)} 笔交易 + {len(holdings)} 天持仓 → {target_dir}"
            )
        except Exception as e:
            self._log.warning(f"[JQClient] 自动解析失败: {e}")

        # 更新回测结果注册表
        if backtest_result:
            try:
                from modules.algorithm.registry import BacktestRegistry
                BacktestRegistry.set_registry_dir(result_dir)
                basic = backtest_result.get("basic", {})
                timestamps = backtest_result.get("timestamps", {})
                entry = {
                    "strategy_name": strategy_name,
                    "backtest_id": backtest_result.get("backtest_id", ""),
                    "start_time": timestamps.get("start_time", ""),
                    "end_time": timestamps.get("end_time", ""),
                    "capital": self._parse_capital_from_log_name(log_name),
                    "frequency": backtest_result.get("frequency", ""),
                    "status": backtest_result.get("status", ""),
                    "basic": basic,
                    "dir": os.path.basename(target_dir),
                }
                BacktestRegistry.add_entry(entry)
                self._log.info("[JQClient] 注册表已更新")
            except Exception as e:
                self._log.warning(f"[JQClient] 注册表更新失败: {e}")

        self._log.info(f"[JQClient] 日志下载完成！结果目录: {target_dir}")
        return dir_name

    def _validate_backtest_params(
        self,
        strategy_name: str | None,
        file_path: str | None,
        start_date: str,
        end_date: str,
        capital: int,
    ) -> list[str]:
        """校验回测命令参数

        Returns:
            错误信息列表，空列表表示校验通过
        """
        import datetime
        errors = []
        today = datetime.date.today()

        # 策略名称校验
        if not strategy_name or not strategy_name.strip():
            errors.append("策略名称不能为空")
        elif file_path and os.path.isfile(file_path):
            # 如果是文件路径，策略名应与文件名一致
            expected_name = os.path.splitext(os.path.basename(file_path))[0]
            if strategy_name.strip() != expected_name:
                errors.append(f"策略名称 '{strategy_name}' 与文件名 '{os.path.basename(file_path)}' 不匹配")

        # 开始时间校验（如果提供）
        if start_date:
            start_date = start_date.strip()
            try:
                start_dt = datetime.datetime.strptime(start_date, "%Y-%m-%d").date()
                if start_dt >= today:
                    errors.append(f"开始时间必须是今天以前: {start_date}")
            except ValueError:
                errors.append(f"开始时间格式无效: {start_date}，应为 YYYY-MM-DD")
        else:
            # 默认开始时间是策略文件创建日期之前，这里不强制
            pass

        # 结束时间校验（如果提供）
        if end_date:
            end_date = end_date.strip()
            try:
                end_dt = datetime.datetime.strptime(end_date, "%Y-%m-%d").date()
                if end_dt >= today:
                    errors.append(f"结束时间必须是今天以前: {end_date}")
            except ValueError:
                errors.append(f"结束时间格式无效: {end_date}，应为 YYYY-MM-DD")

        # 开始时间和结束时间的合理性校验
        if start_date and end_date:
            try:
                start_dt = datetime.datetime.strptime(start_date.strip(), "%Y-%m-%d").date()
                end_dt = datetime.datetime.strptime(end_date.strip(), "%Y-%m-%d").date()
                if start_dt >= end_dt:
                    errors.append(f"开始时间 {start_date} 不能晚于或等于结束时间 {end_date}")
            except ValueError:
                pass  # 日期格式错误已在各自校验中报告

        # 起始资金校验
        if capital is not None and capital <= 0:
            errors.append(f"起始资金必须大于 0: {capital}")

        return errors

    def _validate_strategy_file(self, strategy_file: str, strategy_name: str) -> list[str]:
        """校验策略文件的日志配置

        Returns:
            错误信息列表，空列表表示校验通过
        """
        import re
        errors = []
        try:
            with open(strategy_file, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            return [f"无法读取策略文件: {e}"]

        if not re.search(r"from\s+jqtool\s+import\s+", content):
            errors.append("未导入 jqtool 模块")

        # 2026-07-12: setup_quant 改为 import 阶段自动调用,策略代码不再需要显式调用。
        # 仅在策略未 import jqtool 时报 setup 未调用（避免误判）。
        # from jqtool import * 已经在上面 import 检查里强制,这里跳过 setup_* 校验。

        # 2026-07-12: 移除 on_strategy_end / force_flush_log 硬性要求。
        # 端到端验证(jqstrategies_test/_test_no_on_strategy_end/):策略**不定义**
        # on_strategy_end 时,JQ 引擎仍会在策略结束时自动调用 globals['on_strategy_end'](context),
        # 命中 setup_quant 注入的 _on_strategy_end_wrapper,后者通过 try/finally
        # 兜底 force_flush_log。所以策略不必显式定义这两个。

        # 2026-07-12: setup_quant 不再接收策略名参数,策略名 = 文件名的校验已无意义,
        # 跳过原 setup_* 参数解析逻辑。

        return errors

    # ===== 积分模块 =====

    @dispatch_op("run_score_task")
    def run_score_task(self, transport, /) -> ApiResult[ScoreTaskResult]:
        """执行积分任务（签到 + 阅读文章，仅浏览器支持）

        Returns:
            ApiResult[ScoreTaskResult]
        """
        return transport.run_score_task()

    @dispatch_op("query_score")
    def query_score(self, transport, /) -> ApiResult[int]:
        """查询当前总积分（仅浏览器支持）

        Returns:
            ApiResult[int]: 当前总积分
        """
        return transport.query_score()

    # ===== 策略管理 =====

    @dispatch_op("list_strategies")
    def list_strategies(self, transport, /) -> ApiResult[list[StrategyInfo]]:
        """列出所有策略

        Returns:
            ApiResult[list[StrategyInfo]]
        """
        return transport.list_strategies()

    @dispatch_op("create_strategy")
    def create_strategy(
        self, transport, /, name: str, strategy_type: str = "empty"
    ) -> ApiResult[StrategyInfo]:
        """创建新策略

        Args:
            name: 策略名称
            strategy_type: 策略类型（empty/stock/future/margin/multi_factor/portfolio）

        Returns:
            ApiResult[StrategyInfo]
        """
        return transport.create_strategy(name, strategy_type)

    def open_strategy(self, name: str) -> ApiResult[StrategyInfo]:
        """打开策略

        Args:
            name: 策略名称（支持模糊匹配）

        Returns:
            ApiResult[StrategyInfo]
        """
        result = self._ensure_browser()
        if not result.success:
            return ApiResult.err(result.error, operation="login")

        try:
            lifecycle = StrategyLifecycle(self._browser.page)
            strategy = lifecycle.open_strategy(name, auto_create=False)
            if strategy:
                return ApiResult.ok(dict_to_strategy_info(strategy), strategy_name=name)
            return ApiResult.err(f"未找到策略: {name}")
        except Exception as e:
            self._log.error(f"[JQClient] 打开策略失败: {e}")
            return ApiResult.err(f"打开策略失败: {e}", operation="open_strategy")

    def _post_backtest_process(
        self,
        strategy_name_for_run: str,
        resolved_file_path: str | None,
        backtest_id: str,
        final_result: dict,
        log_name: str | None,
    ) -> BacktestResult:
        """回测完成后的结果转换（strategies run 和 backtest 共用）"""
        return dict_to_backtest_result(final_result)

    def _write_backtest_record(
        self,
        strategy_name_for_run: str,
        resolved_file_path: str,
        backtest_id: str,
        final_result: dict,
        log_name: str | None,
        started_at: datetime = None,
    ) -> None:
        """仅 backtest <文件> 路径调用：下载日志 + 写入 SQLite"""
        if not resolved_file_path:
            return
        result_dir, log_path = "", ""
        if log_name:
            try:
                dir_name = self._download_log_and_organize(
                    strategy_name_for_run,
                    log_name,
                    resolved_file_path,
                    backtest_result=final_result,
                    started_at=started_at,
                )
                from modules.algorithm.registry import BacktestRegistry
                result_dir = BacktestRegistry.REGISTRY_DIR or ""
                if dir_name:
                    log_path = os.path.join(result_dir, dir_name, dir_name + os.path.splitext(log_name)[1])
            except Exception as e:
                self._log.warning(f"[JQClient] 日志下载失败: {e}")
        else:
            self._log.warning("[JQClient] 未找到匹配的日志文件")

        try:
            from modules.history import add_record, BacktestRecord
            basic = final_result.get("basic", {})
            timestamps = final_result.get("timestamps", {})
            record = BacktestRecord(
                strategy_name=strategy_name_for_run or "",
                local_file_path=resolved_file_path or "",
                backtest_id=backtest_id,
                start_time=timestamps.get("start_time", ""),
                end_time=timestamps.get("end_time", ""),
                capital=self._parse_capital_from_log_name(log_name) if log_name else None,
                frequency=final_result.get("frequency", ""),
                status=final_result.get("status", ""),
                total_return=basic.get("total_return"),
                annualized_return=basic.get("annualized_return"),
                excess_return=basic.get("excess_return"),
                benchmark_return=basic.get("benchmark_return"),
                alpha=basic.get("alpha"),
                beta=basic.get("beta"),
                sharpe_ratio=basic.get("sharpe_ratio"),
                sortino_ratio=basic.get("sortino_ratio"),
                volatility=basic.get("volatility"),
                max_drawdown=basic.get("max_drawdown"),
                win_rate=basic.get("win_rate"),
                result_dir=result_dir,
                log_path=log_path,
            )
            add_record(record)
            self._log.info("[JQClient] SQLite 历史记录已写入")
        except Exception as e:
            self._log.warning(f"[JQClient] SQLite 历史写入失败: {e}")

    def run_backtest(
        self,
        name: str | None = None,
        file_path: str | None = None,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
        use_credit: bool = False,
    ) -> ApiResult[BacktestResult]:
        """运行回测

        Args:
            name: 策略名称（已创建好的策略）
            file_path: 本地策略文件路径（会自动创建策略并运行）
            start_date: 开始日期，格式 YYYY-MM-DD
            end_date: 结束日期，格式 YYYY-MM-DD
            capital: 起始资金
            frequency: 频率（daily/minute/tick）
            use_credit: 免费时长不足时使用积分

        Returns:
            ApiResult[BacktestResult]
        """
        # 确定策略名称和文件路径
        strategy_name_for_run = name
        resolved_file_path = file_path

        # name 为空但 file_path 有值时，从 file_path 提取策略名
        if not strategy_name_for_run and file_path:
            is_file = os.path.isfile(file_path)
            if is_file:
                strategy_name_for_run = os.path.splitext(os.path.basename(file_path))[0]
                resolved_file_path = os.path.abspath(file_path)
                self._log.info(f"[JQClient] 从 file_path 提取策略名: {strategy_name_for_run}")

        # name 有值时，检查是否传入的是文件路径
        if strategy_name_for_run:
            is_file = os.path.isfile(strategy_name_for_run)
            looks_like_path = os.path.sep in strategy_name_for_run or "/" in strategy_name_for_run
            if is_file or looks_like_path:
                strategy_name_for_run = os.path.splitext(os.path.basename(strategy_name_for_run))[0]
                if is_file and not resolved_file_path:
                    resolved_file_path = os.path.abspath(strategy_name_for_run)
                self._log.info(f"[JQClient] 检测到文件路径，提取策略名: {strategy_name_for_run}")

        # 1. 参数校验
        param_errors = self._validate_backtest_params(
            strategy_name_for_run,
            resolved_file_path,
            start_date,
            end_date,
            capital,
        )
        if param_errors:
            error_msg = "; ".join(param_errors)
            self._log.error(f"[JQClient] 参数校验失败: {error_msg}")
            return ApiResult.err(f"参数校验失败: {error_msg}", operation="run_backtest")

        # 2. 策略文件内容校验（仅当提供文件路径时）
        if resolved_file_path and os.path.isfile(resolved_file_path):
            file_errors = self._validate_strategy_file(resolved_file_path, strategy_name_for_run)
            if file_errors:
                error_msg = "; ".join(file_errors)
                self._log.error(f"[JQClient] 策略文件校验失败: {error_msg}")
                return ApiResult.err(f"策略文件校验失败: {error_msg}", operation="run_backtest")

        # 标准化频率值：daily -> day
        normalized_freq = "day" if frequency == "daily" else frequency

        # runtime 必须在 _dispatch_run_backtest 之前抓。jqtool 的日志文件名
        # (_generate_log_name) 是在策略 initialize(context) 第一次 log.info()
        # 时生成的，对应"回测启动时间"；_dispatch_run_backtest 是同步阻塞到回测
        # 完成的，结束后再抓就晚了 —— 回测跨分钟时两侧 minute 不一致，
        # find_backtest_log 严格语义下返回 None。常用模式就是分钟内完成，
        # 跨分钟属已知边界，重跑即可。
        started_at = datetime.now()
        runtime = started_at.strftime('%Y%m%d_%H%M')

        # 3. 调度执行
        def http_func():
            result = self._ensure_http_client()
            if not result.success:
                return None, None, None, f"HTTP 请求失败: {result.error}"
            return self._http_transport.run_backtest(
                name=strategy_name_for_run,
                file_path=resolved_file_path,
                start_date=start_date,
                end_date=end_date,
                capital=capital,
                frequency=normalized_freq,
                use_credit=use_credit,
            )

        def browser_func():
            result = self._ensure_browser()
            if not result.success:
                return None, None, None, f"浏览器初始化失败: {result.error}"
            return self._browser_transport.run_backtest(
                name=strategy_name_for_run,
                file_path=resolved_file_path,
                start_date=start_date,
                end_date=end_date,
                capital=capital,
                frequency=normalized_freq,
                use_credit=use_credit,
            )

        bt_id, res_data, fin_res, err = self._dispatch_run_backtest(http_func, browser_func)

        # 4. 结果处理
        if err:
            return ApiResult.err(err, operation="run_backtest", backtest_id=bt_id)

        # 成功：后处理——查找研究环境日志
        # 仅 one-click backtest <file> 路径需要把日志落盘到 result_jq/ 与 SQLite，
        # strategies run 仅打印结果，不应触发研究环境查询。
        log_name = None
        notes = None
        if resolved_file_path:
            self._log.info(f"[回测] 查找日志文件...")
            log_name, notes = self._find_backtest_log(
                strategy_name_for_run, bt_id,
                runtime=runtime,
                start_date=start_date, end_date=end_date, capital=capital,
            )
            if log_name:
                self._log.info(f"[回测] ✓ 日志找到: {log_name}")
            else:
                detail_suffix = f"; {notes}" if notes else ""
                self._log.warning(
                    f"[回测] ✗ 日志未找到 "
                    f"(T1={runtime}, T2={start_date}~{end_date}, M1={capital}){detail_suffix}"
                )
        backtest_data = self._post_backtest_process(
            strategy_name_for_run, resolved_file_path,
            bt_id, fin_res, log_name,
        )
        if resolved_file_path:
            self._write_backtest_record(
                strategy_name_for_run, resolved_file_path,
                bt_id, fin_res, log_name,
                started_at=started_at,
            )
        return ApiResult.ok(backtest_data, backtest_id=bt_id, status="回测完成")

    def run_strategies(
        self,
        name: str,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
        use_credit: bool = False,
    ) -> ApiResult[BacktestResult]:
        """运行策略回测（平台已有代码，不上传）

        给 strategies run 命令使用。

        Args:
            name: 策略名称（已创建好的策略）
            start_date: 开始日期，格式 YYYY-MM-DD
            end_date: 结束日期，格式 YYYY-MM-DD
            capital: 起始资金
            frequency: 频率（daily/minute/tick）

        Returns:
            ApiResult[BacktestResult]
        """
        # 标准化频率值：daily -> day
        normalized_freq = "day" if frequency == "daily" else frequency

        # 1. 调度执行
        def http_func():
            result = self._ensure_http_client()
            if not result.success:
                return None, None, None, f"HTTP 请求失败: {result.error}"
            return self._http_transport.run_strategies(
                name=name,
                start_date=start_date,
                end_date=end_date,
                capital=capital,
                frequency=normalized_freq,
                use_credit=use_credit,
            )

        def browser_func():
            result = self._ensure_browser()
            if not result.success:
                return None, None, None, f"浏览器初始化失败: {result.error}"
            # 浏览器模式不支持 use_credit（积分是 HTTP API 概念，浏览器/手动操作不扣积分），
            # 不透传 use_credit 给 _browser_transport.run_strategies
            return self._browser_transport.run_strategies(
                name=name,
                start_date=start_date,
                end_date=end_date,
                capital=capital,
                frequency=normalized_freq,
            )

        bt_id, res_data, fin_res, err = self._dispatch_run_backtest(http_func, browser_func)

        # 2. 结果处理
        if err:
            return ApiResult.err(err, operation="run_strategies", backtest_id=bt_id)

        # 成功：后处理（不查找研究环境日志，不写 result_jq/ 记录）
        backtest_data = self._post_backtest_process(name, None, bt_id, fin_res, None)
        return ApiResult.ok(backtest_data, backtest_id=bt_id, status="回测完成")

    @dispatch_op("get_backtest_result")
    def get_backtest_result(self, transport, /, backtest_id: str, start_date: str = "", end_date: str = "") -> ApiResult[BacktestResult]:
        """获取回测结果详情（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            backtest_id: 回测 ID
            start_date: 回测开始日期（透传自命令行，直接用作 timestamps）
            end_date: 回测结束日期

        Returns:
            ApiResult[BacktestResult]
        """
        return transport.get_backtest_result(backtest_id, start_date=start_date, end_date=end_date)

    @dispatch_op("get_backtest_trades")
    def get_backtest_trades(self, transport, /, backtest_id: str) -> ApiResult[list]:
        """获取回测交易记录（仅 trades，HTTP 优先，降级浏览器）

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult[list[TradeRecord]]: data 是 TradeRecord 列表
        """
        return transport.get_backtest_trades(backtest_id)

    @dispatch_op("get_backtest_positions")
    def get_backtest_positions(self, transport, /, backtest_id: str) -> ApiResult[list]:
        """获取回测每日持仓（仅 daily_position，HTTP 优先，降级浏览器）

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult[list[DailyHolding]]: data 是 DailyHolding 列表
        """
        return transport.get_backtest_positions(backtest_id)

    @dispatch_op("get_strategy_history")
    def get_strategy_history(self, transport, /, strategy_name: str) -> ApiResult[list[BacktestHistoryRecord]]:
        """获取策略的回测历史（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            strategy_name: 策略名称

        Returns:
            ApiResult[list[BacktestHistoryRecord]]
        """
        return transport.get_strategy_history(strategy_name)

    @dispatch_op("list_backtests")
    def list_backtests(
        self,
        transport, /,
        strategy_name: str,
        status: str = "all",
        limit: int = 50,
        all_items: bool = False,
        compile_only: bool = False,
    ) -> ApiResult:
        """列出指定策略的回测记录（优先 HTTP，降级浏览器）

        Args:
            strategy_name: 策略名称（必填）
            status: 状态筛选（all/done/failed/running）
            limit: 返回数量限制
            all_items: 是否返回全部
            compile_only: 是否仅列出编译记录

        Returns:
            ApiResult: 回测记录列表
        """
        return transport.list_backtests(
            strategy_name=strategy_name, status=status, limit=limit,
            all_items=all_items, compile_only=compile_only,
        )

    @dispatch_op("list_all_backtests")
    def list_all_backtests(self, transport, /) -> ApiResult:
        """列出聚宽平台最近 10 条回测（仅浏览器模式，无 HTTP 端点）

        通过浏览器抓取 https://www.joinquant.com/algorithm/backtest/all 首页。

        Returns:
            ApiResult: list[dict],每条含 17 字段(index/strategy_name/created_at/
                       time_range/capital/duration/frequency/.../status/python_version)
        """
        return transport.list_all_backtests()

    @dispatch_op("get_backtest_statistics")
    def get_backtest_statistics(self, transport, /, backtest_id: str) -> ApiResult:
        """获取回测统计指标（优先 HTTP，降级浏览器）

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult: 统计指标
        """
        return transport.get_backtest_statistics(backtest_id)

    @dispatch_op("get_backtest_logs")
    def get_backtest_logs(
        self,
        transport, /,
        backtest_id: str,
        offset: int = 0,
        error: bool = False,
        all_items: bool = True,
        max_pages: int = 50,
    ) -> ApiResult:
        """获取回测日志（优先 HTTP，降级浏览器）

        Args:
            backtest_id: 回测 ID
            offset: 分页偏移
            error: 是否只获取错误日志
            all_items: 是否获取全部
            max_pages: 最大页数

        Returns:
            ApiResult: 回测日志
        """
        return transport.get_backtest_logs(
            backtest_id, offset=offset, error=error,
            all_items=all_items, max_pages=max_pages,
        )

    @dispatch_op("cancel_backtest")
    def cancel_backtest(self, transport, /, backtest_id: str) -> ApiResult:
        """取消正在运行的回测

        浏览器独占操作（HTTP 无对应端点）：在 BROWSER_ONLY_OPERATIONS 注册，
        dispatcher 直接走 BrowserTransport.cancel_backtest（BacktestCanceller 三步流程）。
        给 CLI `strategies cancel <backtest_id>` 用。

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult[dict]: 成功返回 {"status": "已取消", "elapsed": "03分07秒"}
        """
        return transport.cancel_backtest(backtest_id)

    @dispatch_op("delete_backtest_record")
    def delete_backtest_record(self, transport, /, backtest_id: str, compile_only: bool = False) -> ApiResult:
        """删除回测记录（优先 HTTP，降级浏览器）

        Args:
            backtest_id: 回测 ID
            compile_only: 是否仅删除编译记录

        Returns:
            ApiResult[bool]: 成功返回 True
        """
        return transport.delete_backtest_record(backtest_id, compile_only)

    @dispatch_op("get_backtest_detail")
    def get_backtest_detail(self, transport, /, backtest_id: str) -> ApiResult:
        """获取回测详情（优先 HTTP，降级浏览器）

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult: 回测详情
        """
        return transport.get_backtest_detail(backtest_id)

    @dispatch_op("get_backtest_error")
    def get_backtest_error(self, transport, /, backtest_id: str) -> ApiResult[str]:
        """获取失败回测的错误日志（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            backtest_id: 回测 ID

        Returns:
            ApiResult[str]: 错误日志内容
        """
        return transport.get_backtest_error(backtest_id)

    # ===== 本地日志解析(纯本地,不调用 HTTP/浏览器) =====

    def parse_log_trades(self, log_path: str) -> list[dict]:
        """从本地日志文件中提取所有 [交易] 行(按父项目策略目录 skill §2.1 规范)。

        纯本地方法,无需登录认证。返回 list[dict],与
        `jqcli backtest parse trades <file>` 的 JSON 输出 schema 一致。
        """
        from modules.parse import parse_trades
        return parse_trades(log_path)

    def parse_log_holdings(self, log_path: str) -> list[dict]:
        """从本地日志文件中提取所有 [盘后] 段(按父项目策略目录 skill §2.2 规范)。

        纯本地方法,无需登录认证。返回 list[DailySnapshot],每日 snapshot 含
        `holdings` 子列表(空仓日为空)。与 `jqcli backtest parse holdings <file>`
        的 JSON 输出 schema 一致。
        """
        from modules.parse import parse_holdings
        return parse_holdings(log_path)

    @dispatch_op("get_strategy_code")
    def get_strategy_code(self, transport, /, strategy_name: str, save_path: str | None = None) -> ApiResult[str]:
        """从平台获取策略代码（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            strategy_name: 策略名称（支持模糊匹配）
            save_path: 保存路径（可选，不提供则返回代码内容）

        Returns:
            ApiResult[str]: save_path 提供时返回保存路径，否则返回代码内容
        """
        return transport.get_strategy_code(strategy_name, save_path)

    # ===== 研究环境文件 =====

    @dispatch_op("list_research_files")
    def list_research_files(self, transport, /, path: str = "") -> ApiResult[list[FileInfo]]:
        """列出研究环境文件

        Args:
            path: 相对路径，"" 表示根目录，例 "logs" 或 "logs/sub"

        Returns:
            ApiResult[list[FileInfo]]
        """
        return transport.list_research_files(path)

    @dispatch_op("show_research_file")
    def show_research_file(self, transport, /, name: str) -> ApiResult[str]:
        """查看研究环境文件内容（不写入本地）

        Args:
            name: 文件名（支持子目录语法 logs/file.log）

        Returns:
            ApiResult[str]: 文件内容（notebook 已格式化为 JSON 字符串）
        """
        return transport.show_research_file(name)

    @dispatch_op("create_research_file")
    def create_research_file(self, transport, /, name: str, file_type: str = None) -> ApiResult[FileInfo]:
        """创建研究环境文件/文件夹

        Args:
            name: 文件/文件夹名称
            file_type: 类型（notebook/text/folder/python2/terminal），
                      None 时根据后缀自动判断：.ipynb→notebook，其他→text

        Returns:
            ApiResult[FileInfo]
        """
        if file_type is None:
            file_type = "notebook" if name.endswith(".ipynb") else "text"
        return transport.create_research_file(name, file_type)

    @dispatch_op("delete_research_files")
    def delete_research_files(
        self, transport, /, names: list[str], permanent: bool = False
    ) -> ApiResult[dict]:
        """删除研究环境文件
        - permanent=False 移入回收站，permanent=True 永久删除

        Args:
            names: 文件名列表
            permanent: 是否永久删除

        Returns:
            ApiResult[dict]: 删除结果 {"deleted": N, "failed": M, "details": [...]}
        """
        return transport.delete_research_files(names, permanent)

    @dispatch_op("rename_research_file")
    def rename_research_file(self, transport, /, old_name: str, new_name: str) -> ApiResult[str]:
        """重命名研究环境文件

        Args:
            old_name: 原文件名（含路径）
            new_name: 新文件名

        Returns:
            ApiResult[str]: 新文件名
        """
        return transport.rename_research_file(old_name, new_name)

    @dispatch_op("download_research_file")
    def download_file(self, transport, /, name: str, save_dir: str = None) -> ApiResult[str]:
        """下载研究环境文件到本地

        Args:
            name: 文件名或路径
            save_dir: 保存目录

        Returns:
            ApiResult[str]: 实际保存的本地路径
        """
        return transport.download_research_file(name, save_dir)

    @dispatch_op("upload_research_file")
    def upload_file(self, transport, /, local_path: str) -> ApiResult[FileInfo]:
        """上传本地文件到研究环境

        Args:
            local_path: 本地文件路径

        Returns:
            ApiResult[FileInfo]
        """
        return transport.upload_research_file(local_path)

    @dispatch_op("replace_strategy_code")
    def replace_strategy_code(self, transport, /, strategy_name: str, local_file_path: str) -> ApiResult[bool]:
        """替换策略代码（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            strategy_name: 策略名称（支持模糊匹配）
            local_file_path: 本地策略文件路径

        Returns:
            ApiResult[bool]: 成功返回 True
        """
        return transport.replace_strategy_code(strategy_name, local_file_path)

    @dispatch_op("rename_strategy")
    def rename_strategy(self, transport, /, strategy_name: str, new_name: str) -> ApiResult[bool]:
        """重命名策略（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            strategy_name: 策略名称（支持模糊匹配）
            new_name: 新名称

        Returns:
            ApiResult[bool]: 成功返回 True
        """
        return transport.rename_strategy(strategy_name, new_name)

    def delete_strategy(self, name: str) -> ApiResult[bool]:
        """删除策略（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            name: 策略名称（支持模糊匹配）

        Returns:
            ApiResult[bool]: 成功返回 True
        """
        def http_func():
            result = self._ensure_http_client()
            if not result.success:
                return ApiResult.err(f"HTTP 请求失败: {result.error}", operation="delete_strategy")
            http_r = self._http_transport.delete_strategies([name])
            if http_r.success:
                return ApiResult.ok(True, name=name)
            return http_r

        def browser_func():
            result = self._ensure_browser()
            if not result.success:
                return ApiResult.err(result.error, operation="delete_strategy")
            http_r = self._browser_transport.delete_strategies([name])
            if http_r.success:
                return ApiResult.ok(True, name=name)
            return http_r

        return self._dispatch("delete_strategy", http_func, browser_func)

    @dispatch_op("delete_strategies")
    def delete_strategies(self, transport, /, names: list[str]) -> ApiResult[dict]:
        """批量删除策略（HTTP 优先，浏览器兜底；--nohttp 跳过 HTTP）

        Args:
            names: 策略名称列表（支持模糊匹配）

        Returns:
            ApiResult[dict]: {"success": [...], "failed": [...]}
        """
        return transport.delete_strategies(names)

    # ===== 社区 =====

    @dispatch_op("list_community_posts")
    def list_community_posts(
        self,
        transport, /,
        page_size: int = 50,
        max_pages: int | None = None,
        until: str | None = None,
        list_type: int = 1,
        tags: str = "",
        since_id: str | None = None,
    ) -> ApiResult:
        """列出社区最新帖子（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            page_size: 每页数量
            max_pages: 最大页数
            until: 截止时间
            list_type: 列表类型
            tags: 标签筛选
            since_id: 仅获取指定 ID 之后的帖子

        Returns:
            ApiResult: 帖子列表
        """
        return transport.list_community_posts(
            page_size=page_size, max_pages=max_pages, until=until,
            list_type=list_type, tags=tags, since_id=since_id
        )

    @dispatch_op("get_community_post_detail")
    def get_community_post_detail(
        self,
        transport, /,
        post_id: str,
        reply_page: int = 1,
        reply_pages: int = 1,
        all_replies: bool = False,
        with_backtest_stats: bool = False,
    ) -> ApiResult:
        """获取社区帖子详情（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            post_id: 帖子 ID
            reply_page: 回帖页码
            reply_pages: 回帖页数
            all_replies: 是否获取所有回帖
            with_backtest_stats: 是否包含回测统计

        Returns:
            ApiResult: 帖子详情
        """
        return transport.get_community_post_detail(
            post_id, reply_page=reply_page, reply_pages=reply_pages,
            all_replies=all_replies, with_backtest_stats=with_backtest_stats
        )

    @dispatch_op("clone_community_strategy")
    def clone_community_strategy(
        self,
        transport, /,
        post_id: str,
        backtest_id: str | None = None,
        reply_id: str | None = None,
        check_only: bool = False,
    ) -> ApiResult:
        """克隆社区策略（优先 HTTP，降级浏览器；--nohttp 跳过 HTTP）

        Args:
            post_id: 帖子 ID
            backtest_id: 回测 ID
            reply_id: 回帖 ID
            check_only: 是否仅检查

        Returns:
            ApiResult
        """
        return transport.clone_community_strategy(
            post_id, backtest_id=backtest_id, reply_id=reply_id, check_only=check_only
        )
