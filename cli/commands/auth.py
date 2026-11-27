"""cli.commands.auth - auth 子命令(认证管理)"""

import os
from pathlib import Path

from api.client import JQClient
from api.result import ApiResult
from cli._output import output_handler
from core import config as _config


# ===== config helpers（实现已下沉到 core.config，这里保留旧名字兼容）=====

def _get_config_path():
    _config.paths.ensure(_config.paths.user_dir())
    return Path(_config.config_path())


def _read_accounts_config():
    return _config.read_accounts_config()


def _parse_accounts_from_config(config):
    return _config.parse_accounts_from_config(config)


def _write_accounts_config(config, accounts, active_index):
    return _config.write_accounts_config(config, accounts, active_index)


def _find_next_available_index(accounts):
    return _config.find_next_available_index(accounts)


# ===== human_func helpers（必须在 @output_handler 之前定义）=====

def _print_auth_status(args, result):
    data = result.data
    if data.get("authenticated"):
        print(f"\n已认证 (模式: {data.get('mode', '')})")
        if "phone" in data:
            print(f"  手机号: {data['phone']}")
            print(f"  账号匹配: {'是' if data.get('phone_match') else '否'}")
        if "has_cookie" in data:
            print(f"  Cookie: {'有' if data['has_cookie'] else '无'}")
        if "has_token" in data:
            print(f"  Token: {'有' if data['has_token'] else '无'}")
        if "page_url" in data:
            print(f"  页面: {data['page_url'][:60]}")
        if "strategy_count" in data:
            print(f"  策略数: {data['strategy_count']}")
        if "cache_valid" in data:
            print(f"  缓存: {'有效' if data['cache_valid'] else '无效'} ({data.get('cache_age_seconds', 0)}秒前)")
    else:
        reason = data.get("reason", "")
        mode = data.get("mode", "")
        if mode == "http" and reason and any(
            kw in reason for kw in ("系统异常", "请稍后重试", "Cookie 已过期", "Cookie 不可用", "Cookie 已失效")
        ):
            print(f"\n未认证: Cookie 已失效")
            print(f"  (聚宽返回: {reason})")
            print(f"  建议: 运行 'jqcli auth update' 重新登录")
        else:
            print(f"\n未认证: {reason}")


def _print_auth_update(args, result):
    data = result.data
    print(f"\n认证状态已更新 (模式: {data.get('mode', '')})")
    print(f"  已登录: {data.get('authenticated', False)}")
    print(f"  手机号: {data.get('phone', '?')}")
    if data.get("phone_match"):
        print(f"  账号匹配: 是")
    if data.get("cookies_updated"):
        print(f"  Cookies: 已更新")


def _print_auth_login(args, result):
    data = result.data
    print(f"\n登录成功")
    print(f"  账号: {data.get('username', '?')}")
    print(f"  状态: {'已登录' if data.get('logged_in') else '未知'}")


# ===== run_xxx commands =====

@output_handler(_print_auth_status)
def run_auth_status(args, client):
    """检查认证状态"""
    return client.check_auth_status()


@output_handler(_print_auth_update)
def run_auth_update(args, client):
    """检查登录状态和手机号，更新登录态缓存；失效时自动登录"""
    return client.update_auth()


@output_handler(_print_auth_login)
def run_auth_login(args, client):
    """强制重新登录，更新 cookie 和登录状态"""
    return client.login()


# logout 不走装饰器,因为它直接操作文件不走 JQClient
def run_auth_logout(args):
    """清除登录态缓存(logout)"""
    state_file = JQClient.STATE_FILE

    if os.path.exists(state_file):
        try:
            os.remove(state_file)
            print(f"已清除登录态缓存: {state_file}")
        except OSError as e:
            print(f"清除登录态缓存失败: {e}")
            return ApiResult.err(str(e))
    else:
        print("登录态缓存不存在")

    if args.cookies:
        cookie_files = [
            Path.home() / ".jqcli" / "joinquant_cookies_account0.json",
            Path.home() / ".jqcli" / "joinquant_cookies_account1.json",
        ]
        for cookie_path in cookie_files:
            if cookie_path.exists():
                try:
                    os.remove(cookie_path)
                    print(f"已清除 cookies: {cookie_path}")
                except OSError as e:
                    print(f"清除 cookies 失败 {cookie_path}: {e}")
    else:
        print("提示: 使用 --cookies 参数可同时清除 cookies 文件")

    return ApiResult.ok(None)


# ===== list / add / switch / delete / rename(本地操作,不走装饰器) =====

def run_auth_list(args):
    """列出所有账号"""
    _, accounts, active_index = _read_accounts_config()
    if args.json:
        import json as _json
        print(_json.dumps({
            "active_index": active_index,
            "accounts": accounts,
        }, ensure_ascii=False, indent=2))
        return ApiResult.ok(None)

    print(f"\n账号列表 (当前激活: {active_index}):")
    print("-" * 70)
    print(f"{'索引':<6} {'名称':<20} {'用户名':<30}")
    print("-" * 70)
    for acc in accounts:
        marker = " ←" if acc["index"] == active_index else ""
        print(f"{acc['index']:<6} {acc.get('name', ''):<20} {acc.get('username', ''):<30}{marker}")
    return ApiResult.ok(None)


def run_auth_add(args):
    """添加账号"""
    config, accounts, active_index = _read_accounts_config()
    new_index = _find_next_available_index(accounts)
    accounts.append({
        "index": new_index,
        "name": args.name or f"account{new_index}",
        "username": args.username,
        "password": args.password,
    })
    _write_accounts_config(config, accounts, active_index)
    print(f"\n账号添加成功: 索引 {new_index} ({args.username})")
    return ApiResult.ok(None)


def run_auth_switch(args):
    """切换账号"""
    config, accounts, active_index = _read_accounts_config()
    target = args.index
    if not any(a["index"] == target for a in accounts):
        print(f"\n错误: 索引 {target} 不存在")
        return ApiResult.err("索引不存在")
    _write_accounts_config(config, accounts, target)
    print(f"\n已切换到账号 {target}")
    return ApiResult.ok(None)


def run_auth_delete(args):
    """删除账号"""
    config, accounts, active_index = _read_accounts_config()
    target = args.index
    new_accounts = [a for a in accounts if a["index"] != target]
    if len(new_accounts) == len(accounts):
        print(f"\n错误: 索引 {target} 不存在")
        return ApiResult.err("索引不存在")
    if not new_accounts:
        print(f"\n错误: 至少保留一个账号")
        return ApiResult.err("至少保留一个账号")
    new_active = active_index if any(a["index"] == active_index for a in new_accounts) else new_accounts[0]["index"]
    _write_accounts_config(config, new_accounts, new_active)
    print(f"\n账号 {target} 已删除")
    return ApiResult.ok(None)


def run_auth_rename(args):
    """重命名账号"""
    config, accounts, active_index = _read_accounts_config()
    target = args.index
    for acc in accounts:
        if acc["index"] == target:
            acc["name"] = args.name
            _write_accounts_config(config, accounts, active_index)
            print(f"账号 {target} 已重命名为: {args.name}")
            return ApiResult.ok(None)
    print(f"错误: 索引 {target} 不存在")
    return ApiResult.err("索引不存在")
