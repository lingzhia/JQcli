"""验证所有运行期产物都落在用户目录，不写进项目目录。

背景：
- 仓库曾把日志、登录截图、浏览器 profile、HAR 抓包、回测结果都写在项目
  根目录下的 log/ img/ browser_data/ traces/，这些文件含真实手机号、
  cookie 和登录截图。虽然 .gitignore 挡住了提交，但一旦有人用 `git add -f`
  或换工具操作就会泄露，开源前必须从根上挪走。

  回测产物 result_jq/ 与研究环境下载文件不在此列：前者落在策略文件所在
  目录，后者落在当前目录，属于用户主动要的产出。

判据：
1. core.paths 提供的各目录都在 ~/.jqcli 下
2. JQCLI_HOME 能覆盖根目录
3. 各模块实际使用的目录与 core.paths 一致（不硬编码项目根）
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import paths  # noqa: E402


class TestPathsDefaults(unittest.TestCase):
    """默认根目录为 ~/.jqcli。"""

    def setUp(self):
        patcher = patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(paths.HOME_ENV, None)

    def test_user_dir_defaults_to_dot_jqcli_under_home(self):
        self.assertEqual(paths.user_dir(), os.path.expanduser("~/.jqcli"))

    def test_all_subdirs_live_under_user_dir(self):
        root = paths.user_dir()
        for name in (
            paths.log_dir(),
            paths.img_dir(),
            paths.traces_dir(),
            paths.browser_data_dir(),
        ):
            self.assertTrue(
                name.startswith(root + os.sep),
                f"{name} 不在 {root} 下",
            )

    def test_subdir_names(self):
        self.assertEqual(os.path.basename(paths.log_dir()), "log")
        self.assertEqual(os.path.basename(paths.img_dir()), "img")
        self.assertEqual(os.path.basename(paths.traces_dir()), "traces")
        self.assertEqual(os.path.basename(paths.browser_data_dir()), "browser_data")

    def test_ensure_creates_directory(self):
        import tempfile

        tmp = tempfile.mkdtemp()
        target = os.path.join(tmp, "a", "b")
        self.assertEqual(paths.ensure(target), target)
        self.assertTrue(os.path.isdir(target))


class TestPathsOverride(unittest.TestCase):
    """JQCLI_HOME 覆盖根目录。"""

    def test_env_override(self):
        with patch.dict(os.environ, {paths.HOME_ENV: "/tmp/jqcli_test_home"}):
            self.assertEqual(paths.user_dir(), "/tmp/jqcli_test_home")
            self.assertEqual(paths.log_dir(), "/tmp/jqcli_test_home/log")

    def test_env_override_expands_tilde(self):
        with patch.dict(os.environ, {paths.HOME_ENV: "~/custom_jqcli"}):
            self.assertEqual(paths.user_dir(), os.path.expanduser("~/custom_jqcli"))


class TestModulesUseUserDir(unittest.TestCase):
    """各模块解析出的目录必须与 core.paths 一致。"""

    def test_logger_default_dir(self):
        from core.logger import JQLogger

        # 单例已存在时 __new__ 不会重算，直接验证 _log_dir 落在用户目录
        logger = JQLogger()
        self.assertTrue(
            logger._log_dir.startswith(paths.user_dir() + os.sep),
            f"日志目录 {logger._log_dir} 不在 {paths.user_dir()} 下",
        )

    def test_captcha_img_dir(self):
        from core import captcha

        self.assertEqual(captcha.img_dir(), paths.img_dir())

    def test_login_img_dir(self):
        from core import login

        self.assertEqual(login.img_dir(), paths.img_dir())

    def test_score_reader_default_img_dir(self):
        from modules.score import reader

        self.assertEqual(reader.default_img_dir(), paths.img_dir())

    def test_score_checker_default_img_dir(self):
        from modules.score import checker

        self.assertEqual(checker.default_img_dir(), paths.img_dir())

    def test_backtest_reader_img_dir(self):
        from modules.algorithm import backtest_reader

        self.assertEqual(backtest_reader.img_dir(), paths.img_dir())

    def test_browser_transport_traces_dir(self):
        from api.transport import browser_transport

        self.assertEqual(browser_transport.traces_dir(), paths.traces_dir())

    def test_playwright_browser_data_dir(self):
        from core import playwright_manager

        self.assertEqual(playwright_manager.browser_data_dir(), paths.browser_data_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)