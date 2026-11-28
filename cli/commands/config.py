"""cli.commands.config - config 子命令（查看/编辑全部配置项）

不走 ``@output_handler``：本命令不创建 client、不发网络请求、不需要登录。
"""

from __future__ import annotations

import configparser
import json
import os
import stat

from core import config as config_mod
from core import config_spec
from core import jqtools


# ===== 内部工具 =====

def _load():
    return config_mod.read_accounts_config()


def _path_status() -> dict:
    path = config_mod.config_path()
    exists = os.path.exists(path)
    mode = ""
    if exists:
        try:
            mode = oct(stat.S_IMODE(os.stat(path).st_mode))
        except OSError:
            mode = ""
    return {"path": path, "exists": exists, "mode": mode}


def _print_grouped(rows, *, verbose: bool = False) -> None:
    last = None
    for row in rows:
        group = row["group"]
        if group != last:
            label = config_spec.GROUP_LABELS.get(group, group)
            print(f"\n[{label}]")
            last = group
        value = row["value"] or ("（默认）" + (row["default"] or "空"))
        line = f"  {row['key']:<38} = {value}"
        if verbose and row["hint"]:
            line += f"    # {row['hint']}"
        print(line)


def _json_dump(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _show_secrets(args) -> bool:
    """默认显示明文；只有显式 --mask 才隐藏敏感值。"""
    return not bool(getattr(args, "mask", False))


# ===== list =====

def run_config_list(args) -> int:
    show_secrets = _show_secrets(args)
    verbose = bool(getattr(args, "verbose", False))
    rows = config_spec.snapshot(show_secrets=show_secrets)
    if args.json:
        status = _path_status()
        _json_dump({
            "path": status["path"],
            "exists": status["exists"],
            "secret_shown": show_secrets,
            "items": rows,
        })
        return 0

    status = _path_status()
    print(f"配置文件: {status['path']}" + ("" if status["exists"] else "（尚未创建）"))
    _print_grouped(rows, verbose=verbose)
    if any(r["secret"] for r in rows) and show_secrets:
        print("\n敏感值按明文显示，加 --mask 可隐藏")
    print("\n用 jqcli config get <键> 查看单项，jqcli config set <键> <值> 修改")
    return 0


# ===== get =====

def run_config_get(args) -> int:
    _, accounts, _ = _load()
    setting = config_spec.find_setting(args.key, accounts)
    if setting is None:
        print(f"未知配置项: {args.key}")
        print(f"可用键见 jqcli config list（共 {len(config_spec.all_settings(accounts))} 项）")
        return 1

    config, _, _ = _load()
    value, explicit = config_spec.read_value(config, setting)
    shown = config_spec.mask(setting, value, show_secrets=_show_secrets(args))
    if args.json:
        _json_dump({
            "key": setting.full_key,
            "value": shown,
            "is_set": explicit,
            "default": setting.default,
            "secret": setting.secret,
            "kind": setting.kind,
            "choices": list(setting.choices),
            "hint": setting.hint,
        })
        return 0

    if shown:
        print(shown)
    if not explicit:
        print(f"(未设置，使用默认值: {setting.default or '空'})", flush=True)
    return 0


# ===== set =====

def run_config_set(args) -> int:
    _, accounts, _ = _load()
    setting = config_spec.find_setting(args.key, accounts)
    if setting is None:
        print(f"未知配置项: {args.key}")
        hint = "账号字段形如 account_0.username；其余形如 settings.active_index"
        print(f"提示: {hint}，完整清单见 jqcli config list")
        return 1

    normalized, error = config_spec.validate(setting, args.value)
    if error:
        print(f"设置失败: {error}")
        return 1

    try:
        path = config_spec.apply_value(setting, normalized)
    except ValueError as exc:
        print(f"设置失败: {exc}")
        return 1

    shown = config_spec.mask(setting, normalized, show_secrets=_show_secrets(args))
    print(f"已设置 {setting.full_key} = {shown}")
    print(f"写入 {path}")
    return 0


# ===== unset =====

def run_config_unset(args) -> int:
    _, accounts, _ = _load()
    setting = config_spec.find_setting(args.key, accounts)
    if setting is None:
        print(f"未知配置项: {args.key}")
        return 1

    try:
        path = config_spec.unset_value(setting)
    except ValueError as exc:
        print(f"移除失败: {exc}")
        return 1

    print(f"已移除 {setting.full_key}" + (f"（恢复默认值 {setting.default or '空'}）" if setting.default else ""))
    print(f"写入 {path}")
    return 0


# ===== edit =====

def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def _edit_one(config, setting, *, show_secrets: bool) -> str:
    """编辑单项。返回 ``changed`` / ``skip`` / ``quit``。"""
    current, explicit = config_spec.read_value(config, setting)
    shown = config_spec.mask(setting, current, show_secrets=show_secrets) or "（空）"
    source = "已设置" if explicit else "默认"

    if setting.kind == "bool":
        raw = _ask(f"{setting.full_key} [{shown}, {source}] 开启? (y/n/回车保留): ")
        if raw.lower() == "q":
            return "quit"
        if not raw:
            return "skip"
        lowered = raw.lower()
        if lowered in ("y", "yes"):
            raw = "true"
        elif lowered in ("n", "no"):
            raw = "false"
        else:
            print("  跳过：请输入 y 或 n")
            return "skip"
    elif setting.kind == "choice":
        raw = _ask(
            f"{setting.full_key} [{shown}, {source}] 可选 {','.join(setting.choices)}: "
        )
        if raw.lower() == "q":
            return "quit"
        if not raw:
            return "skip"
    else:
        raw = _ask(f"{setting.full_key} [{shown}, {source}]: ")
        if raw.lower() == "q":
            return "quit"
        if not raw:
            return "skip"

    normalized, error = config_spec.validate(setting, raw)
    if error:
        print(f"  跳过：{error}")
        return "skip"
    if not config.has_section(setting.section):
        config.add_section(setting.section)
    config.set(setting.section, setting.key, normalized)
    print(f"  → {config_spec.mask(setting, normalized, show_secrets=show_secrets)}")
    return "changed"


def run_config_edit(args) -> int:
    config, accounts, _ = _load()
    edit_all = bool(getattr(args, "all", False))
    show_secrets = _show_secrets(args)

    settings = [s for s in config_spec.all_settings(accounts)
                if not s.section.startswith("account_")]
    switches = {s.key for s in settings if s.section == "jqtools"
                and s.key in ("log_sync", "feishu", "trade_bridge", "trade_bridge_vendor")}
    first_pass = [s for s in settings if s.section != "jqtools" or s.key in switches]
    feature_items = [s for s in settings if s.section == "jqtools" and s.key not in switches]

    changed: list[str] = []
    quit_early = False

    print("交互编辑配置：回车保留当前值，q 退出（改动在退出时一次写入）")
    print("账号字段（account_N.*）请用 jqcli auth 或 jqcli config set 修改")
    print("未开启功能的配置项会自动跳过，加 --all 可强制全部编辑\n")

    def apply(setting):
        nonlocal quit_early
        action = _edit_one(config, setting, show_secrets=show_secrets)
        if action == "quit":
            quit_early = True
        elif action == "changed":
            value, _ = config_spec.read_value(config, setting)
            changed.append(
                f"{setting.full_key} = "
                f"{config_spec.mask(setting, value, show_secrets=show_secrets)}"
            )

    for setting in first_pass:
        if quit_early:
            break
        apply(setting)

    if not quit_early:
        values = config_spec.jqtools_values(config)
        vendor_obj = jqtools.active_vendor(values)
        vendor = vendor_obj.id if vendor_obj else ""
        skipped: dict[str, int] = {}
        for setting in feature_items:
            if quit_early:
                break
            owner = config_spec.item_owner(setting.key)
            if owner and not edit_all:
                kind, oid = owner
                if kind == "feature" and not jqtools.feature_enabled(oid, values):
                    skipped[oid] = skipped.get(oid, 0) + 1
                    continue
                if kind == "vendor":
                    if not jqtools.feature_enabled("trade_bridge", values):
                        skipped["trade_bridge"] = skipped.get("trade_bridge", 0) + 1
                        continue
                    if vendor != oid:
                        skipped[oid] = skipped.get(oid, 0) + 1
                        continue
            apply(setting)
            values = config_spec.jqtools_values(config)
            vendor_obj = jqtools.active_vendor(values)
            vendor = vendor_obj.id if vendor_obj else ""
        if skipped:
            labels = {f.id: f.label for f in jqtools.FEATURES}
            labels.update({v.id: v.label for v in jqtools.VENDORS})
            print("\n已跳过未开启功能的配置项：")
            for oid, count in skipped.items():
                print(f"  {labels.get(oid, oid)} × {count}")

    if not changed:
        print("\n没有改动")
        return 0

    path = config_mod.write_config(config)
    print(f"\n已写入 {len(changed)} 项到 {path}:")
    for line in changed:
        print(f"  {line}")
    return 0


# ===== path =====

def run_config_path(args) -> int:
    status = _path_status()
    if args.json:
        _json_dump(status)
        return 0
    print(status["path"])
    print(f"存在: {'是' if status['exists'] else '否'}" + (f"  权限: {status['mode']}" if status["mode"] else ""))
    return 0
