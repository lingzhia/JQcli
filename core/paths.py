"""运行时数据目录解析。

含账号信息、在项目目录里容易被误提交的运行期文件统一落在用户目录：

- 日志：含账号手机号、接口参数
- 截图：登录页/验证码/报错截图，含账号信息
- 浏览器 profile：含 cookie 与登录态
- HAR 抓包：含完整请求头与 cookie

回测产物（result_jq/）与研究环境下载文件不在其中：前者落在策略文件所在
目录，后者落在当前目录或 --save-dir 指定的位置，都是用户主动要的产出。

默认根目录 ``~/.jqcli``，可用环境变量 ``JQCLI_HOME`` 覆盖（测试、多份
配置隔离、把数据放到外置磁盘时用）。
"""

import os

#: 覆盖默认用户目录的环境变量
HOME_ENV = "JQCLI_HOME"

#: 默认根目录名，相对用户 home
DEFAULT_HOME_DIRNAME = ".jqcli"


def user_dir() -> str:
    """返回运行时数据根目录的绝对路径（不保证存在）。"""
    override = os.environ.get(HOME_ENV)
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.expanduser(os.path.join("~", DEFAULT_HOME_DIRNAME))


def _sub(name: str) -> str:
    return os.path.join(user_dir(), name)


def log_dir() -> str:
    """日志目录。"""
    return _sub("log")


def img_dir() -> str:
    """截图目录：登录页、验证码、回测报错截图。"""
    return _sub("img")


def traces_dir() -> str:
    """浏览器 HAR 抓包目录。"""
    return _sub("traces")


def browser_data_dir() -> str:
    """Playwright 持久化浏览器 profile 目录（含 cookie）。"""
    return _sub("browser_data")


def ensure(path: str) -> str:
    """确保目录存在并返回它。"""
    os.makedirs(path, exist_ok=True)
    return path