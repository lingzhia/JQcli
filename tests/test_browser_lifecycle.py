"""浏览器生命周期：谁起的浏览器，谁负责关。

背景（2026-11-29 真机）：
- `--cdp` 在 9222 没被占用时，会用 subprocess 拉起一个 Chrome（用户数据目录
  `~/.jqcli/browser_data`），但 `quit()` 里只打了一行「Chrome 进程保持运行」，
  于是每跑一次就留一个后台 Chrome —— 用户看到的就是「命令跑完浏览器还开着」。
- 同一段代码还把 `headless` 只当成「加不加 --start-maximized」，subprocess 分支
  永远开可见窗口，所以哪怕默认 headless 也会弹浏览器。
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient  # noqa: E402
from core.playwright_manager import PlaywrightManager  # noqa: E402


class _FakeProc:
    def __init__(self):
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


def _client(*, agent=False, launched=False):
    """构造一个不碰网络/浏览器的 JQClient 壳子，只测退出逻辑。"""
    client = JQClient.__new__(JQClient)
    client.agent = agent
    client._launched_browser = launched
    client._browser = SimpleNamespace(quit_calls=0)
    client._browser.quit = lambda: setattr(client._browser, "quit_calls", client._browser.quit_calls + 1)
    client._page = object()
    client._logged_in = True
    client._browser_transport = None
    client._trace_network = False
    client._har_path = None

    logs = []
    client._log = SimpleNamespace(info=lambda msg: logs.append(msg))
    return client, logs


def test_exit_closes_agent_browser():
    client, _ = _client(agent=True)
    browser = client._browser  # __exit__ 会把 client._browser 置 None，先留引用
    client.__exit__(None, None, None)
    assert browser.quit_calls == 1


def test_exit_closes_browser_launched_by_this_process():
    client, _ = _client(agent=False, launched=True)
    browser = client._browser
    client.__exit__(None, None, None)
    assert browser.quit_calls == 1


def test_exit_keeps_browser_it_attached_to():
    """接管用户已开的 Chrome 时不能关，那是用户的进程。"""
    client, logs = _client(agent=False, launched=False)
    browser = client._browser
    client.__exit__(None, None, None)
    assert browser.quit_calls == 0
    assert any("保留浏览器状态" in m for m in logs)


def test_quit_terminates_chrome_it_launched():
    manager = PlaywrightManager()
    proc = _FakeProc()
    manager.chrome_process = proc
    manager.quit()
    assert proc.terminated is True
    assert manager.chrome_process is None


def test_quit_is_noop_without_chrome_process():
    manager = PlaywrightManager()
    manager.quit()  # 没有自建进程时不应抛异常
    assert manager.chrome_process is None


def test_quit_survives_terminate_failure():
    class _BadProc(_FakeProc):
        def terminate(self):
            raise OSError("boom")

    manager = PlaywrightManager()
    proc = _BadProc()
    manager.chrome_process = proc
    manager.quit()  # 只告警，不向外抛
    assert manager.chrome_process is None
