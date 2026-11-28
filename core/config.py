"""config - ``~/.jqcli/config.ini`` 的账号配置读写。

放在 core 层而不是 cli 层，因为账号配置不再是 ``auth`` 子命令的私有资产：
``setup`` 要按同样的 schema 建账号，``doctor`` 要读它做体检。两边共用一份
实现，schema 只有一处定义。

schema（新格式，``core/config.ini.example`` 即此）::

    [settings]
    active_index = 0

    [account_0]
    name = 主要账号
    username = 15500000000
    password = ...

旧格式 ``[joinquant] account1_username / account1_password`` 只读兼容，
写入时统一迁移成新格式（由 :func:`write_accounts_config` 完成）。

约定：所有函数都不抛异常，冲突通过返回值表达。密码只在内存与
``config.ini`` 之间流动，不写日志。
"""

import configparser
import os
import shutil

from core import paths

#: 配置文件名，位于 :func:`core.paths.user_dir` 下
CONFIG_FILENAME = "config.ini"

#: 旧格式所在的 section
LEGACY_SECTION = "joinquant"

#: 旧格式的键名
LEGACY_KEYS = (
    "account1_username", "account1_password",
    "account2_username", "account2_password",
    "account3_username", "account3_password",
    "active_account",
)

#: 配置文件权限：仅属主可读写
CONFIG_MODE = 0o600

#: 模板里的占位凭据。从模板复制出来的配置带着这些值，不能被当成真实账号，
#: 否则全新机器上 ``jqcli setup --check`` 会误判成「已经配好了」。
PLACEHOLDER_USERNAMES = frozenset({"155xxxxxxxx"})
PLACEHOLDER_PASSWORDS = frozenset({"your_password", "your_feishu_app_secret"})


def is_placeholder_credential(username: str, password: str) -> bool:
    """判断一组凭据是否只是模板占位符。"""
    return (username.strip() in PLACEHOLDER_USERNAMES
            or password.strip() in PLACEHOLDER_PASSWORDS)


def config_path() -> str:
    """配置文件的绝对路径（不保证存在）。"""
    return os.path.join(paths.user_dir(), CONFIG_FILENAME)


def template_path() -> str:
    """包内自带的配置模板路径。"""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "config.ini.example")


def restrict_permissions(path: str) -> None:
    """把配置文件权限收紧到 600（失败不报错，Windows 上不支持）。"""
    try:
        os.chmod(path, CONFIG_MODE)
    except OSError:
        pass


def ensure_config_file() -> tuple[str, bool]:
    """确保配置文件存在，不存在则从包内模板复制。

    Returns:
        ``(路径, 是否新建)``
    """
    paths.ensure(paths.user_dir())
    path = config_path()
    if os.path.exists(path):
        return path, False

    template = template_path()
    if os.path.exists(template):
        shutil.copyfile(template, path)
    else:
        # 模板丢失（打包异常）时退化为最小可用配置，保证后续步骤能跑
        with open(path, "w", encoding="utf-8") as f:
            f.write("[settings]\nactive_index = 0\n")
    restrict_permissions(path)
    return path, True


def read_accounts_config() -> tuple[configparser.ConfigParser, list[dict], int]:
    """读取配置、账号列表与默认账号索引。

    Returns:
        ``(config, accounts, active_index)``；文件不存在时 accounts 为空列表。
    """
    paths.ensure(paths.user_dir())
    path = config_path()
    config = configparser.ConfigParser(interpolation=None)
    if os.path.exists(path):
        try:
            config.read(path, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError, OSError):
            config = configparser.ConfigParser(interpolation=None)
    accounts = parse_accounts_from_config(config)
    return config, accounts, read_active_index(config)


def read_active_index(config: configparser.ConfigParser) -> int:
    """读 ``[settings] active_index``，非法或缺失时回退 0。"""
    try:
        return config.getint("settings", "active_index", fallback=0)
    except (ValueError, configparser.Error):
        return 0


def parse_accounts_from_config(config: configparser.ConfigParser) -> list[dict]:
    """解析账号列表：新格式优先，没有新格式再回退旧格式。"""
    new_accounts = []
    for section in config.sections():
        if not section.startswith("account_"):
            continue
        try:
            idx = int(section.split("_", 1)[1])
        except ValueError:
            continue
        username = config.get(section, "username", fallback="")
        password = config.get(section, "password", fallback="")
        if not username or is_placeholder_credential(username, password):
            continue
        new_accounts.append({
            "index": idx,
            "name": config.get(section, "name", fallback=""),
            "username": username,
            "password": password,
        })
    if new_accounts:
        new_accounts.sort(key=lambda x: x["index"])
        return new_accounts

    old_accounts = []
    for slot in (1, 2, 3):
        username = config.get(LEGACY_SECTION, f"account{slot}_username", fallback="")
        password = config.get(LEGACY_SECTION, f"account{slot}_password", fallback="")
        if username and not is_placeholder_credential(username, password):
            old_accounts.append({
                "index": slot - 1,
                "name": f"account{slot}",
                "username": username,
                "password": password,
            })
    return old_accounts


def has_legacy_accounts(config: configparser.ConfigParser) -> bool:
    """配置里是否还有旧格式账号（有则说明需要迁移）。"""
    return any(config.get(LEGACY_SECTION, key, fallback="") for key in LEGACY_KEYS
               if key.endswith("_username"))


def write_accounts_config(
    config: configparser.ConfigParser,
    accounts: list[dict],
    active_index: int,
) -> str:
    """把账号列表写回配置文件，返回配置路径。

    写入时会清掉旧格式的账号键，统一成 ``[account_N]`` 新格式。
    """
    path = config_path()
    paths.ensure(paths.user_dir())

    if config.has_section(LEGACY_SECTION):
        for key in list(config.options(LEGACY_SECTION)):
            if key in LEGACY_KEYS:
                config.remove_option(LEGACY_SECTION, key)

    if not config.has_section("settings"):
        config.add_section("settings")
    config.set("settings", "active_index", str(active_index))

    for section in list(config.sections()):
        if section.startswith("account_"):
            config.remove_section(section)

    for acc in sorted(accounts, key=lambda a: a["index"]):
        section = f"account_{acc['index']}"
        config.add_section(section)
        config.set(section, "name", acc.get("name", ""))
        config.set(section, "username", acc.get("username", ""))
        config.set(section, "password", acc.get("password", ""))

    with open(path, "w", encoding="utf-8") as f:
        config.write(f)
    restrict_permissions(path)
    return path


def write_config(config: configparser.ConfigParser) -> str:
    """把整份配置写回 ``~/.jqcli/config.ini``，返回配置路径。

    与 :func:`write_accounts_config` 的分工：后者负责账号段的增删与
    ``active_index``，本函数只落盘，供 ``jqcli config set/unset`` 等
    单键修改复用，不触碰账号结构。
    """
    path = config_path()
    paths.ensure(paths.user_dir())
    with open(path, "w", encoding="utf-8") as f:
        config.write(f)
    restrict_permissions(path)
    return path


def find_next_available_index(accounts: list[dict]) -> int:
    """返回最小的空闲账号索引。"""
    used = {a["index"] for a in accounts}
    i = 0
    while i in used:
        i += 1
    return i


def find_account(accounts: list[dict], *, index=None, username=None) -> dict | None:
    """按索引或手机号查账号。"""
    for acc in accounts:
        if index is not None and acc.get("index") == index:
            return acc
        if username is not None and acc.get("username") == username:
            return acc
    return None


def upsert_account(
    accounts: list[dict],
    *,
    name: str,
    username: str,
    password: str,
    force: bool = False,
) -> tuple[list[dict], int, str, str]:
    """新增或更新账号。

    账号身份按手机号判定：同手机号视为同一账号，此时 name/password 是否
    需要覆盖由 ``force`` 决定。

    Returns:
        ``(new_accounts, index, status, message)``，
        ``status`` 取 ``created`` / ``updated`` / ``unchanged`` / ``conflict``。
    """
    new_accounts = [dict(a) for a in accounts]
    existing = find_account(new_accounts, username=username)

    if existing is None:
        index = find_next_available_index(new_accounts)
        new_accounts.append({
            "index": index,
            "name": name or f"account{index}",
            "username": username,
            "password": password,
        })
        return new_accounts, index, "created", ""

    index = existing["index"]
    if not force:
        same = existing.get("password", "") == password and existing.get("name", "") == name
        if same:
            return new_accounts, index, "unchanged", ""
        return (
            new_accounts,
            index,
            "conflict",
            f"账号 {mask_username(username)} 已存在（索引 {index}，名称 {existing.get('name', '')}）；"
            f"如需覆盖请加 --force",
        )

    existing["name"] = name or existing.get("name", "") or f"account{index}"
    existing["password"] = password
    return new_accounts, index, "updated", ""


def mask_username(username: str) -> str:
    """手机号脱敏：``15512342599`` → ``155****2599``。

    非手机号（自定义用户名）只保留首尾各一个字符。
    """
    if not username:
        return ""
    text = str(username)
    if len(text) >= 11 and text[:1].isdigit():
        return text[:3] + "****" + text[-4:]
    if len(text) <= 3:
        return "*" * len(text)
    return text[0] + "***" + text[-1]
