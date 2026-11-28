"""cli.commands.setup - setup 子命令（初始化引导 + 功能自检）。

这一层只做三件事：把命令行参数变成 :class:`core.setup_flow.SetupOptions`、
决定交互与否、把结果渲染成人话或 JSON。真正干什么在 ``core/setup_flow``。

注意它**不走** ``@output_handler``：setup 要自己在写好配置之后才创建客户端
（否则客户端读到的还是旧配置），装饰器把「创建客户端」固定在调用前，不合适。
"""

import configparser
import json
import os
import sys

from api.result import ApiResult
from core import setup_flow

#: 密码来源的环境变量名
PASSWORD_ENV = "JQCLI_PASSWORD"

_STATUS_MARK = {
    "ok": "✓",
    "created": "+",
    "skipped": "○",
    "failed": "✗",
    "unverified": "!",
}


def _is_interactive(args) -> bool:
    """--yes 显式关闭；否则看 stdin 是不是终端。

    非 TTY 一律按非交互处理 —— Agent 通过管道调用时不能卡在 input()。
    """
    if getattr(args, "yes", False):
        return False
    try:
        return bool(sys.stdin.isatty())
    except Exception:  # noqa: BLE001
        return False


def _resolve_password(args) -> str:
    """按优先级取密码：--password-stdin > JQCLI_PASSWORD > --password。"""
    if getattr(args, "password_stdin", False):
        try:
            return (sys.stdin.readline() or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    env_password = os.environ.get(PASSWORD_ENV)
    if env_password:
        return env_password

    return getattr(args, "password", "") or ""


def load_accounts_file(path: str) -> tuple[list[dict], str, str]:
    """读取批量账号文件（JSON 或 INI，``-`` 表示 stdin）。

    Returns:
        ``(accounts, default_name, error)``；``error`` 非空表示这份文件读不了，
        调用方应当直接报 ``CONFIG_INVALID``，而不是把它当成「没提供账号」。
    """
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(os.path.expanduser(path), "r", encoding="utf-8") as f:
                text = f.read()
    except OSError as exc:
        return [], "", f"读取账号文件失败: {exc}"

    if not text.strip():
        return [], "", "账号文件是空的"

    try:
        payload = json.loads(text)
    except ValueError:
        payload = None

    if payload is not None:
        try:
            accounts, default_name = setup_flow.parse_accounts_payload(payload)
        except Exception as exc:  # noqa: BLE001
            return [], "", f"账号文件结构无法识别: {exc}"
        if not accounts:
            return [], "", "账号文件里没有任何账号"
        return accounts, default_name, ""

    # INI 形态：任意 section 名，键为 name/username/password
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read_string(text)
    except configparser.Error as exc:
        return [], "", f"账号文件既不是 JSON 也不是合法 INI: {exc}"

    accounts = []
    for section in ini.sections():
        username = ini.get(section, "username", fallback="")
        if not username:
            continue
        accounts.append({
            "name": ini.get(section, "name", fallback="") or section,
            "username": username,
            "password": ini.get(section, "password", fallback=""),
        })
    if not accounts:
        return [], "", "账号文件里没有任何带 username 的账号"
    return accounts, "", ""


#: jqtools 配置项的独立参数 → ``[jqtools]`` 存储键
_JQTOOLS_VALUE_FLAGS = {
    "jqtools_feishu_app_id": "feishu_app_id",
    "jqtools_feishu_app_secret": "feishu_app_secret",
    "jqtools_feishu_receive_id": "feishu_receive_id",
    "jqtools_feishu_receive_id_type": "feishu_receive_id_type",
    "jqtools_qmt_server": "qmt_server",
    "jqtools_qmt_api_key": "qmt_api_key",
    "jqtools_qmt_account": "qmt_account",
    "jqtools_ths_server": "ths_server",
    "jqtools_ths_token": "ths_token",
    "jqtools_zx_server": "zx_server",
    "jqtools_zx_token": "zx_token",
}


def _jqtools_options(args) -> tuple[dict, dict, str]:
    """把 jqtools 相关参数拆成功能开关覆盖与配置项覆盖。

    Returns:
        ``(feature_overrides, value_overrides, error)``；只有 ``--jqtools-set``
        写法非法时才有 error。
    """
    feature_overrides: dict[str, bool] = {}
    feishu = getattr(args, "jqtools_feishu", None)
    if feishu is not None:
        feature_overrides["feishu"] = bool(feishu)
    bridge = getattr(args, "jqtools_trade_bridge", None)
    if bridge:
        feature_overrides["trade_bridge"] = bridge != "none"

    value_overrides: dict[str, str] = {}
    for attr, key in _JQTOOLS_VALUE_FLAGS.items():
        value = getattr(args, attr, None)
        if value:
            value_overrides[key] = str(value)
    for item in getattr(args, "jqtools_set", None) or []:
        key, sep, value = item.partition("=")
        key = key.strip()
        if not sep or not key:
            return {}, {}, f"--jqtools-set 需要 KEY=VALUE 形式，收到: {item}"
        value_overrides[key] = value
    return feature_overrides, value_overrides, ""


def _build_options(args) -> tuple[setup_flow.SetupOptions, str]:
    """把参数变成 SetupOptions；第二个返回值非空表示参数层面的错误。"""
    accounts, default_name = ([], "")
    error = ""
    if getattr(args, "accounts_file", None):
        accounts, default_name, error = load_accounts_file(args.accounts_file)

    feature_overrides, value_overrides, jqtools_error = _jqtools_options(args)
    if not error and jqtools_error:
        error = jqtools_error

    bridge = getattr(args, "jqtools_trade_bridge", None)

    return setup_flow.SetupOptions(
        interactive=_is_interactive(args),
        username=getattr(args, "username", "") or "",
        password=_resolve_password(args),
        account_name=getattr(args, "account_name", "") or default_name,
        accounts_from_file=accounts,
        set_default=bool(getattr(args, "set_default", True)),
        do_login=not getattr(args, "no_login", False),
        check_only=bool(getattr(args, "check", False)),
        full=bool(getattr(args, "full", False)),
        force=bool(getattr(args, "force", False)),
        timeout=float(getattr(args, "timeout", 10.0) or 10.0),
        jqtools=bool(getattr(args, "jqtools", True)),
        jqtools_upload=bool(getattr(args, "jqtools_upload", True)),
        jqtools_feature_overrides=feature_overrides,
        jqtools_value_overrides=value_overrides,
        jqtools_vendor="" if bridge in (None, "none") else bridge,
    ), error


def _print_human(report: setup_flow.SetupReport) -> None:
    print()
    labels = {
        "env": "环境",
        "config": "配置",
        "account": "账号",
        "jqtools": "库配置",
        "login": "登录",
        "jqtools_upload": "库上传",
        "check": "自检",
    }
    for step in report.steps:
        mark = _STATUS_MARK.get(step["status"], "·")
        label = labels.get(step["id"], step["id"])
        detail = f"  {step['detail']}" if step.get("detail") else ""
        print(f"  {mark} {label:<4}{detail}")

    if report.account:
        name = report.account.get("name") or "未命名"
        print(f"\n当前账号: {name} ({report.account.get('username', '')})")

    if report.checks:
        print("\n自检项:")
        for check in report.checks:
            mark = _STATUS_MARK.get(check["status"], "·")
            value = f"  {check['value']}" if check.get("value") else ""
            print(f"  {mark} {check['id']:<18}{check.get('detail', '')}{value}")

    if report.warnings:
        print("\n提示:")
        for warning in report.warnings:
            print(f"  ! {warning}")

    if report.ready and report.checks:
        print("\n初始化完成，可以开始使用。")
    elif report.ready:
        print("\n配置已完成（跳过登录，未做联网自检）。")
    else:
        print(f"\n尚未就绪（{report.code}）。")

    if report.next:
        print(f"下一步: {report.next}")


def run_setup_command(args):
    """setup 子命令入口，返回 ApiResult（main() 据此决定退出码）。"""
    from cli.__main__ import _create_client

    options, error = _build_options(args)
    if error:
        if getattr(args, "json", False):
            print(json.dumps({
                "ready": False,
                "code": setup_flow.CODE_CONFIG_INVALID,
                "interactive": options.interactive,
                "account": None,
                "steps": [{"id": "account", "status": "failed", "detail": error}],
                "checks": [],
                "warnings": [],
                "next": "修正 --accounts-file 后重试",
            }, ensure_ascii=False, indent=2))
        else:
            print(f"✗ 账号文件有问题: {error}", file=sys.stderr)
        return ApiResult.err(setup_flow.CODE_CONFIG_INVALID)

    report = setup_flow.run_setup(options, client_factory=lambda: _create_client(args))

    if getattr(args, "json", False):
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_human(report)

    if report.ready:
        return ApiResult.ok(report.to_dict())
    return ApiResult.err(report.code)
