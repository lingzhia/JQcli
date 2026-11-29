"""浏览器生命周期：CDP 留着、agent 关掉。

语义（2026-11-29 与用户确认）：
- **CDP 模式**（`--cdp` / `--browser`）：浏览器是给人看的——开发阶段要盯着
  程序点了什么、错在哪一步。所以窗口必须可见，且无论接管已有 Chrome 还是
  自己拉起一个，命令结束后都**不关闭**。9222 被占着是正常状态。
- **agent 模式**（`--agent`）：自动化/CI 用，无头、每次一个独立 context，
  结束后**必须关闭**。

背景：148500f 曾让 CDP 自启的浏览器无头并在退出时杀掉，与上述定位相反。
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient  # noqa: E402
from core.playwright_manager import PlaywrightManager  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeProc:
    def __init__(self):
        self.terminated = False

    def terminate(self):
        self.terminated = True


def _client(*, agent=False):
    """构造一个不碰网络/浏览器的 JQClient 壳子，只测退出逻辑。"""
    client = JQClient.__new__(JQClient)
    client.agent = agent
    client._browser = SimpleNamespace(quit_calls=0)
    client._browser.quit = lambda: setattr(
        client._browser, "quit_calls", client._browser.quit_calls + 1
    )
    client._page = object()
    client._logged_in = True
    client._browser_transport = None
    client._trace_network = False
    client._har_path = None

    logs = []
    client._log = SimpleNamespace(info=lambda msg: logs.append(msg))
    return client, logs


def test_exit_closes_agent_browser():
    """agent 模式：独立 context 用完即弃，必须关闭。"""
    client, _ = _client(agent=True)
    browser = client._browser  # __exit__ 会把 client._browser 置 None，先留引用
    client.__exit__(None, None, None)
    assert browser.quit_calls == 1


def test_exit_keeps_cdp_browser_it_attached_to():
    """接管用户已开的 Chrome 时不能关，那是用户的进程。"""
    client, logs = _client(agent=False)
    browser = client._browser
    client.__exit__(None, None, None)
    assert browser.quit_calls == 0
    assert any("保留浏览器状态" in m for m in logs)


def test_exit_keeps_cdp_browser_it_launched_itself():
    """CDP 自己拉起的浏览器也不关：跑完要能回看它点了什么。"""
    client, logs = _client(agent=False)
    browser = client._browser
    client.__exit__(None, None, None)
    assert browser.quit_calls == 0
    assert any("保留浏览器状态" in m for m in logs)


def test_quit_leaves_chrome_process_running():
    """CDP 自启的 Chrome 由用户自己关，quit() 只是断开 Playwright。"""
    manager = PlaywrightManager()
    proc = _FakeProc()
    manager.chrome_process = proc
    manager.quit()
    assert proc.terminated is False
    assert manager.chrome_process is proc


def test_quit_is_noop_without_chrome_process():
    manager = PlaywrightManager()
    manager.quit()  # 没有自建进程时不应抛异常
    assert manager.chrome_process is None


def test_quit_closes_cookie_mode_browser():
    """agent 的 cookies 模式由 Playwright 托管，quit() 要真的关掉。"""
    closed = []
    manager = PlaywrightManager()
    manager._is_cookie_mode = True
    manager.browser = SimpleNamespace(close=lambda: closed.append(True))
    manager.quit()
    assert closed == [True]
    assert manager._is_cookie_mode is False


def test_cdp_launch_args_stay_visible():
    """回归守护：CDP 两条启动路径都不能出现无头参数。"""
    source = open(
        os.path.join(_REPO_ROOT, "core", "playwright_manager.py"), encoding="utf-8"
    ).read()
    assert "--headless" not in source
    assert "--new-window" in source
    # 兜底路径（Playwright 内置 Chromium）固定可见
    assert "headless=False," in source
