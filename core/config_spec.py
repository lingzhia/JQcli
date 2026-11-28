"""config_spec - ``~/.jqcli/config.ini`` 可管理配置项的统一清单。

`jqcli config` 的 list / get / set / unset / edit 全部围绕这里。新增配置项
只要往本文件加一条 :class:`Setting`，四条命令自动覆盖，不用改 CLI 层。

分三部分拼出完整清单：

1. 静态项：``[settings]`` / ``[paths]`` / ``[transport]``；
2. ``[jqtools]``：从 :mod:`core.jqtools` 的 FEATURES/VENDORS 生成（label 与
   敏感标记不重复定义）；
3. 账号：按现有 ``[account_N]`` 段动态生成。

键寻址统一 ``section.option``，与 ini 结构一一对应。
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass

from core import config as config_mod
from core import jqtools

GROUP_LABELS = {
    "settings": "基础设置",
    "paths": "路径",
    "transport": "传输（预留）",
    "jqtools": "jqtools 库",
    "account": "账号",
}

BOOL_TRUE = frozenset({"true", "yes", "1", "on"})
BOOL_FALSE = frozenset({"false", "no", "0", "off"})


@dataclass(frozen=True)
class Setting:
    """一条配置项。"""

    section: str
    key: str
    label: str
    default: str = ""
    secret: bool = False
    kind: str = "str"  # str | int | bool | choice
    choices: tuple[str, ...] = ()
    hint: str = ""
    minimum: int | None = None

    @property
    def full_key(self) -> str:
        return f"{self.section}.{self.key}"

    @property
    def group(self) -> str:
        return "account" if self.section.startswith("account_") else self.section


_STATIC_SETTINGS: tuple[Setting, ...] = (
    Setting(
        "settings", "active_index", "默认账号索引",
        default="0", kind="int", minimum=0,
        hint="多账号时决定默认使用 [account_N] 中的哪个 N",
    ),
    Setting(
        "settings", "max_verification_attempts", "验证码最大尝试次数",
        default="5", kind="int", minimum=1,
    ),
    Setting(
        "paths", "hk_img_path", "滑块验证码图片路径",
        default="img/xy_img.png", hint="相对路径基于 ~/.jqcli 解析",
    ),
    Setting(
        "paths", "bg_img_path", "背景验证码图片路径",
        default="img/yzm.png", hint="相对路径基于 ~/.jqcli 解析",
    ),
    Setting(
        "transport", "http_cookie", "HTTP Cookie（预留）",
        secret=True, hint="预留项：当前版本从 cookies 文件读取，不读这里",
    ),
)

_JQTOOLS_SWITCHES: tuple[Setting, ...] = (
    Setting(
        "jqtools", "log_sync", "日志同步", default="true", kind="bool",
        hint="回测日志同步到本地（默认开启，无需额外配置）",
    ),
    Setting(
        "jqtools", "feishu", "飞书告警", default="false", kind="bool",
        hint="开启后需要飞书应用 4 项配置",
    ),
    Setting(
        "jqtools", "trade_bridge", "交易桥", default="false", kind="bool",
        hint="开启后需要选择桥类型并填写连接参数",
    ),
    Setting(
        "jqtools", "trade_bridge_vendor", "交易桥类型", kind="choice",
        choices=tuple(v.id for v in jqtools.VENDORS),
        hint="qmt / mini / ths / zx；上传时对应文件改名为 jqtrade.py",
    ),
)

_ACCOUNT_FIELDS: tuple[tuple[str, str, bool], ...] = (
    ("name", "账号名称", False),
    ("username", "登录手机号", False),
    ("password", "登录密码", True),
)


def _jqtools_settings() -> tuple[Setting, ...]:
    """由 jqtools 元数据生成配置项，复用 label / 默认值 / 敏感标记。"""
    generated: dict[str, Setting] = {}
    for feature in jqtools.FEATURES:
        for item in feature.items:
            generated.setdefault(
                item.key,
                Setting(
                    "jqtools", item.key, item.label,
                    default=item.default, secret=item.secret,
                    hint=f"功能：{feature.label}",
                ),
            )
    for vendor in jqtools.VENDORS:
        for item in vendor.items:
            generated.setdefault(
                item.key,
                Setting(
                    "jqtools", item.key, item.label,
                    default=item.default, secret=item.secret,
                    hint=f"交易桥：{vendor.label}",
                ),
            )
    return _JQTOOLS_SWITCHES + tuple(generated.values())


def item_owner(key: str) -> tuple[str, str] | None:
    """配置项归属：``("feature", 功能 id)`` 或 ``("vendor", 桥 id)``。

    供 ``config edit`` 判断「该功能没开就跳过它的配置项」。
    """
    for feature in jqtools.FEATURES:
        if any(item.key == key for item in feature.items):
            return ("feature", feature.id)
    for vendor in jqtools.VENDORS:
        if any(item.key == key for item in vendor.items):
            return ("vendor", vendor.id)
    return None


def account_settings(accounts: list[dict] | None) -> tuple[Setting, ...]:
    """按现有账号生成 ``account_N.<field>`` 配置项。"""
    out: list[Setting] = []
    for acc in sorted(accounts or [], key=lambda a: a.get("index", 0)):
        idx = acc.get("index", 0)
        display = acc.get("name") or f"account{idx}"
        for key, label, secret in _ACCOUNT_FIELDS:
            out.append(
                Setting(
                    f"account_{idx}", key, f"{display} · {label}",
                    secret=secret, kind="account",
                )
            )
    return tuple(out)


def all_settings(accounts: list[dict] | None = None) -> tuple[Setting, ...]:
    """完整清单：静态项 + jqtools 项 + 账号项。"""
    return _STATIC_SETTINGS + _jqtools_settings() + account_settings(accounts)


def find_setting(full_key: str, accounts: list[dict] | None = None) -> Setting | None:
    """按 ``section.option`` 查找配置项，未知键返回 None。"""
    target = (full_key or "").strip()
    for setting in all_settings(accounts):
        if setting.full_key == target:
            return setting
    return None


def known_keys(accounts: list[dict] | None = None) -> list[str]:
    """全部合法键，供报错时提示。"""
    return [s.full_key for s in all_settings(accounts)]


def read_value(
    config: configparser.ConfigParser, setting: Setting
) -> tuple[str, bool]:
    """读现值，返回 ``(值, 是否显式设置过)``。"""
    if not config.has_section(setting.section):
        return setting.default, False
    if not config.has_option(setting.section, setting.key):
        return setting.default, False
    return config.get(setting.section, setting.key, fallback=setting.default), True


def validate(setting: Setting, raw: str) -> tuple[str, str | None]:
    """校验并归一化输入值。

    Returns:
        ``(归一后的值, 错误信息)``；无错误时错误信息为 None。
    """
    value = "" if raw is None else str(raw).strip()
    if setting.kind == "account":
        if not value:
            return "", "账号字段不能设为空值（会导致该账号从配置里消失）"
        return value, None
    if setting.kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError):
            return "", f"{setting.label} 需要整数，收到 {value!r}"
        minimum = setting.minimum
        if minimum is not None and number < minimum:
            return "", f"{setting.label} 不能小于 {minimum}"
        return str(number), None
    if setting.kind == "bool":
        lowered = value.lower()
        if lowered in BOOL_TRUE:
            return "true", None
        if lowered in BOOL_FALSE:
            return "false", None
        return "", f"{setting.label} 需要布尔值（true/false）"
    if setting.kind == "choice":
        if not value:
            return "", None
        if value not in setting.choices:
            return "", f"{setting.label} 只能是 {', '.join(setting.choices)}"
        return value, None
    return value, None


def mask(setting: Setting, value: str, *, show_secrets: bool = False) -> str:
    """脱敏显示：敏感项默认只露前 4 位。"""
    if not value:
        return ""
    if not setting.secret or show_secrets:
        return value
    if len(value) <= 4:
        return "*" * len(value)
    return value[:4] + "****"


def apply_value(setting: Setting, value: str) -> str:
    """把值写进配置文件，返回配置路径。

    账号字段走 ``write_accounts_config``（整表重写）；其它项直接改对应
    option，保留 section 顺序。
    """
    config, accounts, active_index = config_mod.read_accounts_config()

    if setting.kind == "account":
        idx = int(setting.section.split("_", 1)[1])
        for acc in accounts:
            if acc.get("index") == idx:
                acc[setting.key] = value
                break
        else:
            raise ValueError(f"账号 {setting.section} 不存在")
        return config_mod.write_accounts_config(config, accounts, active_index)

    if not config.has_section(setting.section):
        config.add_section(setting.section)
    config.set(setting.section, setting.key, value)
    return config_mod.write_config(config)


def unset_value(setting: Setting) -> str:
    """删除一条配置项，返回配置路径；账号字段不允许删除。"""
    if setting.kind == "account":
        raise ValueError("账号字段不支持 unset；清空账号请用 jqcli auth delete")
    config, _, _ = config_mod.read_accounts_config()
    if config.has_section(setting.section) and config.has_option(setting.section, setting.key):
        config.remove_option(setting.section, setting.key)
    return config_mod.write_config(config)


def jqtools_values(config: configparser.ConfigParser) -> dict[str, str]:
    """读 ``[jqtools]`` 全部键的当前值，供 :mod:`core.jqtools` 的开关判断复用。"""
    return {
        setting.key: read_value(config, setting)[0]
        for setting in _jqtools_settings()
    }


def snapshot(accounts: list[dict] | None = None, *, show_secrets: bool = False) -> list[dict]:
    """读整份配置，返回给 CLI 展示的结构化清单。"""
    config, live_accounts, active_index = config_mod.read_accounts_config()
    if accounts is None:
        accounts = live_accounts
    rows = []
    for setting in all_settings(accounts):
        value, explicit = read_value(config, setting)
        rows.append({
            "key": setting.full_key,
            "section": setting.section,
            "group": setting.group,
            "label": setting.label,
            "value": mask(setting, value, show_secrets=show_secrets),
            "raw": value if (not setting.secret or show_secrets) else "",
            "secret": setting.secret,
            "is_set": explicit,
            "default": setting.default,
            "kind": setting.kind,
            "choices": list(setting.choices),
            "hint": setting.hint,
        })
    return rows
