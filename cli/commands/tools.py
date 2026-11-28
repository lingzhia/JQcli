"""cli.commands.tools - 自定义库（jqtools）的检查、配置补充与上传。

覆盖自定义库的完整生命周期：

- ``tools check``：只读体检，看功能开关、配置是否齐全、库文件是否就位
- ``tools show``：预览注入结果，看每个目标文件会被写入哪些常量
- ``tools config``：按功能开关补充配置（交互，或 --set 直接写）
- ``tools upload``：注入配置并上传到聚宽研究环境（需登录）

设计见 designs/10-tools-command.md。
"""

import json
import sys

from api.result import ApiResult
from cli._output import output_handler
from core import config as config_mod
from core import config_spec
from core import jqtools


def _json_dump(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _show_secrets(args) -> bool:
    """默认明文；--mask 才隐藏（与 jqcli config 一致）。"""
    return not bool(getattr(args, "mask", False))


def _gap_count(status: dict, plan: list[dict]) -> int:
    """数一下体检结果里的缺口数量（开启功能缺配置 + 库文件缺失）。"""
    gaps = 0
    for feature in status["features"]:
        if feature["enabled"] and feature["missing"]:
            gaps += len(feature["missing"])
    if status.get("vendor") and status["vendor"]["missing"]:
        gaps += len(status["vendor"]["missing"])
    if not status["library_dir_exists"]:
        gaps += 1
    else:
        gaps += sum(1 for item in plan if not item["exists"])
    return gaps


# ===== check =====

def run_tools_check(args) -> int:
    status = jqtools.describe_status()
    plan = jqtools.plan_uploads()

    if args.json:
        gaps = _gap_count(status, plan)
        _json_dump({**status, "gaps": gaps, "plan": plan})
        return 0 if gaps == 0 else 1

    print(f"库目录: {status['library_dir']}"
          + ("" if status["library_dir_exists"] else "（不存在）"))

    vendor = status.get("vendor")
    print("\n功能:")
    for feature in status["features"]:
        mark = "✔" if feature["enabled"] else "○"
        line = f"  {mark} {feature['label']:<8} {'已开启' if feature['enabled'] else '关闭'}"
        if feature["enabled"] and vendor and feature["id"] == "trade_bridge":
            line += f"（{vendor['label']}）"
        elif feature["missing"]:
            line += f"    缺: {', '.join(feature['missing'])}"
        print(line)

    if vendor:
        line = f"    源文件: {vendor['filename']}"
        if vendor["missing"]:
            line += f"    缺: {', '.join(vendor['missing'])}"
        print(line)

    print("\n库文件:")
    for name, exists in (status.get("library_files") or {}).items():
        if name == jqtools.BASE_LIBRARY:
            print(f"  {'✔' if exists else '✗'} {name}")
    for vendor_item in jqtools.VENDORS:
        exists = status["library_files"].get(vendor_item.filename)
        if exists:
            print(f"  ✔ {vendor_item.filename}")
    active = status.get("vendor")
    if active and not status["library_files"].get(active["filename"]):
        print(f"  ✗ {active['filename']}（当前交易桥的源文件缺失）")

    if plan:
        print("\n将上传:")
        for item in plan:
            mark = "✔" if item["exists"] else "✗"
            print(f"  {mark} {item['target']} ← {item['source']}")
    else:
        print("\n将上传: 无（没有开启需要上传的功能）")

    gaps = _gap_count(status, plan)
    if gaps:
        print(f"\n发现 {gaps} 处缺口：")
        if not status["library_dir_exists"]:
            print("  · 库目录不存在，用 JQCLI_JQTOOLS_DIR 指向 jqtools 目录")
        missing = [f"{f['label']}: {', '.join(f['missing'])}"
                   for f in status["features"] if f["enabled"] and f["missing"]]
        if vendor and vendor["missing"]:
            missing.append(f"{vendor['label']}: {', '.join(vendor['missing'])}")
        for line in missing:
            print(f"  · 配置不完整 — {line}")
        broken = [item["target"] for item in plan if not item["exists"]]
        if broken:
            print(f"  · 源文件缺失 — {', '.join(broken)}")
        print("\n补配置: jqcli tools config    重传: jqcli tools upload")
        return 1

    print("\n就绪：配置完整，库文件齐全")
    return 0


# ===== show =====

def run_tools_show(args) -> int:
    values = jqtools.read_values()
    plan = jqtools.plan_uploads(values)
    show_secrets = _show_secrets(args)

    if args.json:
        payload = []
        for item in plan:
            constants = {
                name: (value if show_secrets else jqtools.mask_constant(name, value))
                for name, value in item["constants"].items()
            }
            payload.append({
                "target": item["target"],
                "source": item["source"],
                "exists": item["exists"],
                "constants": constants,
            })
        _json_dump({"library_dir": jqtools.resolve_library_dir(),
                    "secret_shown": show_secrets, "plan": payload})
        return 0

    libdir = jqtools.resolve_library_dir()
    print(f"库目录: {libdir}")
    if not plan:
        print("\n当前没有开启需要上传的功能，不会上传任何库。")
        print("开启功能: jqcli tools config")
        return 0

    for item in plan:
        mark = "✔" if item["exists"] else "✗"
        print(f"\n{mark} {item['target']} ← {item['source']}")
        if not item["constants"]:
            print("  （不注入任何常量，按原样上传）")
            continue
        for name, value in item["constants"].items():
            shown = value if show_secrets else jqtools.mask_constant(name, value)
            print(f"  {name} = {shown!r}")
    if not show_secrets:
        print("\n敏感常量已打码，去掉 --mask 即显示明文")
    return 0


# ===== config =====

def _apply_sets(pairs: list[str]) -> int:
    """--set KEY=VALUE 非交互写入，返回退出码。"""
    _, accounts, _ = config_mod.read_accounts_config()
    failures = 0
    for pair in pairs:
        if "=" not in pair:
            print(f"格式错误: {pair}（应为 KEY=VALUE）")
            failures += 1
            continue
        raw_key, value = pair.split("=", 1)
        key = raw_key.strip()
        if "." not in key:
            key = f"{jqtools.SECTION}.{key}"
        setting = config_spec.find_setting(key, accounts)
        if setting is None:
            print(f"未知配置项: {key}")
            failures += 1
            continue
        normalized, error = config_spec.validate(setting, value)
        if error:
            print(f"设置失败 {key}: {error}")
            failures += 1
            continue
        try:
            path = config_spec.apply_value(setting, normalized)
        except ValueError as exc:
            print(f"设置失败 {key}: {exc}")
            failures += 1
            continue
        print(f"已设置 {setting.full_key} = {normalized}")
        print(f"写入 {path}")
    return 0 if failures == 0 else 1


def run_tools_config(args) -> int:
    if args.set_values:
        return _apply_sets(args.set_values)

    if not sys.stdin.isatty():
        print("当前不是交互终端：请用 --set KEY=VALUE 指定要改的配置，或用 jqcli config set")
        return 1

    values = jqtools.read_values()

    def ask(text: str) -> str:
        try:
            return input(text).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""

    def ask_secret(text: str) -> str:
        import getpass
        try:
            return getpass.getpass(text).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""

    print("自定义库配置：先问是否启用功能，启用的才需要填配置。回车保留当前值。\n")
    values = jqtools.interact(values, ask=ask, ask_secret=ask_secret)
    path = jqtools.save_values(values)
    print(f"\n已写入 {path}")

    missing = []
    for feature in jqtools.FEATURES:
        for item in jqtools.missing_items(feature.id, values):
            missing.append(f"{feature.label}: {item.key}")
    if missing:
        print("仍有缺失: " + ", ".join(missing))
        return 1
    print("配置完整，可以上传: jqcli tools upload")
    return 0


# ===== upload =====

def _human_upload(args, result) -> None:
    data = result.data or {}
    for name in data.get("uploaded", []):
        print(f"已上传 {name}")
    for name, reason in data.get("skipped", []):
        print(f"跳过 {name}: {reason}")


@output_handler(_human_upload)
def _do_upload(args, client):
    result = jqtools.upload_libraries(client)
    if result["failed"]:
        detail = "；".join(f"{name}: {message}" for name, message in result["failed"])
        return ApiResult.err(f"上传失败: {detail}", **result)
    if not result["uploaded"]:
        detail = "；".join(f"{name}: {message}" for name, message in result["skipped"])
        return ApiResult.err(detail or "没有需要上传的库", **result)
    return ApiResult.ok(result)


def run_tools_upload(args) -> int:
    if args.dry_run:
        plan = jqtools.plan_uploads()
        if args.json:
            _json_dump({"dry_run": True, "plan": plan})
            return 0 if plan and all(i["exists"] for i in plan) else 1
        print(f"库目录: {jqtools.resolve_library_dir()}")
        if not plan:
            print("\n没有开启需要上传的功能，不会上传任何库。")
            return 1
        print("\n将上传（--dry-run，不联网）:")
        for item in plan:
            mark = "✔" if item["exists"] else "✗"
            print(f"  {mark} {item['target']} ← {item['source']}")
        return 0 if all(item["exists"] for item in plan) else 1

    return _do_upload(args)
