"""jqtools - ``jqtools/`` 自定义库的功能开关配置与注入上传。

设计见 ``designs/08-jqtools-config.md``。核心原则：**配置按功能开关收集**——
先问是否开启某功能，只有开启的功能才追问它对应的配置；上传研究环境时也只
注入已开启功能的配置。

本模块只负责「配置怎么存、库怎么注入、怎么上传」，交互提问归
``core/setup_flow.py``（它已有 prompt 注入与阶段性编排）。

所有函数都不抛异常：配置缺失通过返回值表达，上传结果由调用方转成 report 步骤。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass

from core import config as config_mod

#: 配置在 ``config.ini`` 里的 section 名
SECTION = "jqtools"

#: 本地库目录名（相对项目根）
LIBRARY_DIRNAME = "jqtools"

#: 基础库文件名
BASE_LIBRARY = "jqtool.py"

#: 交易桥上传后的固定名（策略侧固定 import 这个名字）
TRADE_LIBRARY = "jqtrade.py"

#: 可用环境变量把库目录指到别处（jqtools 已迁出主仓库时用）
LIBRARY_DIR_ENV = "JQCLI_JQTOOLS_DIR"


@dataclass(frozen=True)
class ConfigItem:
    """一个配置项：存储键、交互提示、默认值、是否敏感。"""

    key: str
    label: str
    default: str = ""
    secret: bool = False
    #: 源码里的常量名；缺省为 key.upper()（少数库键名与常量名不一致）
    constant: str = ""

    @property
    def constant_name(self) -> str:
        return self.constant or self.key.upper()


@dataclass(frozen=True)
class Feature:
    """一个功能：开关 + 开启后才追问的配置项。"""

    id: str
    label: str
    default_enabled: bool = False
    requires: tuple[str, ...] = ()
    items: tuple[ConfigItem, ...] = ()


@dataclass(frozen=True)
class Vendor:
    """一套交易桥：源文件、上传后改名、配置项。"""

    id: str
    label: str
    filename: str
    items: tuple[ConfigItem, ...]


FEISHU_ITEMS = (
    ConfigItem("feishu_app_id", "飞书应用 ID (cli_xxx)"),
    ConfigItem("feishu_app_secret", "飞书应用 Secret", secret=True),
    ConfigItem("feishu_receive_id", "飞书接收方 ID (oc_xxx / ou_xxx)"),
    ConfigItem("feishu_receive_id_type", "接收方类型 (chat_id / open_id)", default="chat_id"),
)

#: 功能清单。顺序即交互提问顺序。
FEATURES = (
    Feature("log_sync", "日志同步", default_enabled=True),
    Feature("feishu", "飞书告警", items=FEISHU_ITEMS),
    Feature("trade_bridge", "交易桥"),
)

#: 交易桥四选一。键名与库顶部常量一一对应（``qmt_server`` → ``QMT_SERVER``）。
VENDORS = (
    Vendor("qmt", "QMT 大", "jqtrade_qmt.py", (
        ConfigItem("qmt_server", "QMT 服务端地址"),
        ConfigItem("qmt_api_key", "QMT API Key", secret=True, constant="API_KEY"),
        ConfigItem("qmt_account", "QMT 账户号"),
    )),
    Vendor("mini", "QMT mini", "jqtrade_mini.py", (
        ConfigItem("qmt_server", "QMT 服务端地址"),
        ConfigItem("qmt_api_key", "QMT API Key", secret=True, constant="API_KEY"),
    )),
    Vendor("ths", "同花顺跟单器", "jqtrade_ths.py", (
        ConfigItem("ths_server", "同花顺跟单器地址"),
        ConfigItem("ths_token", "同花顺跟单器 Token", secret=True),
    )),
    Vendor("zx", "中信跟单器", "jqtrade_zx.py", (
        ConfigItem("zx_server", "中信跟单器地址"),
        ConfigItem("zx_token", "中信跟单器 Token", secret=True),
    )),
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "y", "on", "是"})
_FALSE_VALUES = frozenset({"0", "false", "no", "n", "off", "否"})


# ===== 查询 helpers =====

def get_feature(feature_id: str) -> Feature | None:
    for feature in FEATURES:
        if feature.id == feature_id:
            return feature
    return None


def find_vendor(vendor_id: str) -> Vendor | None:
    for vendor in VENDORS:
        if vendor.id == vendor_id:
            return vendor
    return None


def parse_bool(raw: str) -> bool:
    """宽松布尔解析：无法识别按 False（功能开关宁可不启用）。"""
    text = (raw or "").strip().lower()
    if text in _TRUE_VALUES:
        return True
    return False


def feature_enabled(feature_id: str, values: dict[str, str] | None = None) -> bool:
    """功能是否开启：配置里有值按配置，没值按默认。"""
    values = read_values() if values is None else values
    feature = get_feature(feature_id)
    if feature is None:
        return False
    raw = values.get(feature_id, "")
    if raw == "":
        return feature.default_enabled
    return parse_bool(raw)


def active_vendor(values: dict[str, str] | None = None) -> Vendor | None:
    """当前生效的交易桥：交易桥关闭或 vendor 未选时返回 None。"""
    values = read_values() if values is None else values
    if not feature_enabled("trade_bridge", values):
        return None
    return find_vendor(values.get("trade_bridge_vendor", ""))


def missing_items(feature_id: str, values: dict[str, str] | None = None) -> list[ConfigItem]:
    """功能开启但配置项为空（只看无默认值的项）。"""
    values = read_values() if values is None else values
    feature = get_feature(feature_id)
    if feature is None or not feature_enabled(feature_id, values):
        return []
    missing = []
    for item in feature.items:
        if not item.default and not values.get(item.key, ""):
            missing.append(item)
    if feature_id == "trade_bridge":
        vendor = active_vendor(values)
        if vendor is None:
            return missing
        for item in vendor.items:
            if not item.default and not values.get(item.key, ""):
                missing.append(item)
    return missing


def vendor_missing_items(vendor: Vendor, values: dict[str, str]) -> list[ConfigItem]:
    return [
        item for item in vendor.items
        if not item.default and not values.get(item.key, "")
    ]


# ===== 配置读写 =====

def read_values() -> dict[str, str]:
    """读 ``[jqtools]`` 为 dict；文件/段不存在时返回空 dict。"""
    cfg, _, _ = config_mod.read_accounts_config()
    if not cfg.has_section(SECTION):
        return {}
    return {
        key: cfg.get(SECTION, key, fallback="")
        for key in cfg.options(SECTION)
    }


def save_values(values: dict[str, str]) -> str:
    """把配置写回 ``config.ini`` 的 ``[jqtools]``，保留其它 section。"""
    path = config_mod.config_path()
    config_mod.ensure_config_file()
    cfg, _, _ = config_mod.read_accounts_config()
    # 先删再建，保证该段总在文件末尾：账号段每次写入会被移到末尾，
    # 固定顺序才能让重复执行 setup 得到同一份文件（幂等）。
    if cfg.has_section(SECTION):
        cfg.remove_section(SECTION)
    cfg.add_section(SECTION)
    for key, value in values.items():
        cfg.set(SECTION, key, "" if value is None else str(value))

    with open(path, "w", encoding="utf-8") as f:
        cfg.write(f)
    config_mod.restrict_permissions(path)
    return path


def merge_values(existing: dict[str, str], overrides: dict[str, str]) -> dict[str, str]:
    """已有配置为底，参数覆盖在上。"""
    merged = dict(existing)
    for key, value in overrides.items():
        if value is not None:
            merged[key] = str(value)
    return merged


# ===== 注入 =====

def _format_value(value: str) -> str:
    """常量右侧的 Python 字面量：布尔/数字原样，字符串 JSON 转义。"""
    text = "" if value is None else str(value)
    lowered = text.strip().lower()
    if lowered in ("true", "false"):
        return "True" if lowered == "true" else "False"
    if re.fullmatch(r"-?\d+(\.\d+)?", text.strip()):
        return text.strip()
    return json.dumps(text, ensure_ascii=False)


def inject_constants(source: str, values: dict[str, str]) -> str:
    """把模块顶层 ``KEY = ...`` 常量行替换成配置值（只替换第一处）。"""
    for key, value in values.items():
        pattern = re.compile(rf"^{re.escape(key)}\s*=\s*.*$", re.MULTILINE)
        source = pattern.sub(
            lambda _m, k=key, v=value: f"{k} = {_format_value(v)}",
            source,
            count=1,
        )
    return source


def build_injections(values: dict[str, str]) -> dict[str, dict[str, str]]:
    """按开关组装注入内容：``{"jqtool": {...}}`` / ``{"jqtrade": {...}}``。"""
    injections: dict[str, dict[str, str]] = {}

    if feature_enabled("feishu", values):
        base = {
            item.constant_name: values.get(item.key, "") or item.default
            for item in FEISHU_ITEMS
        }
        injections["jqtool"] = base

    vendor = active_vendor(values)
    if vendor is not None:
        injections["jqtrade"] = {
            item.constant_name: values.get(item.key, "") or item.default
            for item in vendor.items
        }

    return injections


# ===== 库目录与上传 =====

def resolve_library_dir() -> str:
    """定位本地 ``jqtools/`` 目录：环境变量 → 仓库根 → 当前目录。"""
    env = os.environ.get(LIBRARY_DIR_ENV)
    if env:
        return os.path.abspath(os.path.expanduser(env))
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(here)
    for base in (repo_root, os.getcwd()):
        candidate = os.path.join(base, LIBRARY_DIRNAME)
        if os.path.isdir(candidate):
            return candidate
    return os.path.join(repo_root, LIBRARY_DIRNAME)


def plan_uploads(
    values: dict[str, str] | None = None,
    *,
    library_dir: str = "",
) -> list[dict]:
    """算出待上传计划（纯本地、不联网）。

    Returns:
        每项 ``{"source": 本地路径, "target": 研究环境文件名,
        "constants": {常量名: 值}, "exists": 源文件是否存在}``。
        返回空列表表示当前没有开启任何需要上传的功能。
    """
    values = read_values() if values is None else values
    libdir = library_dir or resolve_library_dir()
    plan: list[dict] = []
    if not any(feature_enabled(feature.id, values) for feature in FEATURES):
        return plan

    injections = build_injections(values)
    # 只要有功能开启就传基础库（策略侧 from jqtool import * 依赖它）；飞书关闭时传原样。
    plan.append({
        "source": os.path.join(libdir, BASE_LIBRARY),
        "target": BASE_LIBRARY,
        "constants": injections.get("jqtool", {}),
    })
    vendor = active_vendor(values)
    if vendor is not None:
        plan.append({
            "source": os.path.join(libdir, vendor.filename),
            "target": TRADE_LIBRARY,
            "constants": injections.get("jqtrade", {}),
        })
    for item in plan:
        item["exists"] = os.path.exists(item["source"])
    return plan


def upload_libraries(
    client,
    values: dict[str, str] | None = None,
    *,
    library_dir: str = "",
) -> dict:
    """按功能开关注入并上传库到研究环境。

    Returns:
        ``{"uploaded": [target...], "skipped": [(target, 原因)...],
        "failed": [(target, 错误)...]}``
    """
    values = read_values() if values is None else values
    libdir = library_dir or resolve_library_dir()
    result: dict = {"uploaded": [], "skipped": [], "failed": []}

    uploader = getattr(client, "upload_file", None)
    if not callable(uploader):
        result["skipped"].append(("jqtools", "客户端不支持文件上传"))
        return result

    if not os.path.isdir(libdir):
        result["skipped"].append(("jqtools", f"库目录不存在: {libdir}"))
        return result

    plan = plan_uploads(values, library_dir=libdir)
    if not plan:
        result["skipped"].append(("jqtools", "没有开启需要上传的功能"))
        return result

    jobs = [(item["source"], item["target"], item["constants"]) for item in plan]

    tmpdir = tempfile.mkdtemp(prefix="jqtools-upload-")
    try:
        for source_path, target_name, inject_values in jobs:
            if not os.path.exists(source_path):
                result["skipped"].append((target_name, f"源文件不存在: {source_path}"))
                continue
            try:
                with open(source_path, "r", encoding="utf-8") as f:
                    content = f.read()
            except OSError as exc:
                result["failed"].append((target_name, f"读取失败: {exc}"))
                continue

            content = inject_constants(content, inject_values)
            tmp_path = os.path.join(tmpdir, target_name)
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(content)

            api_result = uploader(tmp_path)
            if getattr(api_result, "success", False):
                result["uploaded"].append(target_name)
            else:
                error = getattr(api_result, "error", "") or "上传失败"
                result["failed"].append((target_name, error))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return result


def ask_vendor(values: dict[str, str], ask) -> Vendor | None:
    """问交易桥类型；回车沿用当前，答案不识别时返回 None。"""
    current = find_vendor(values.get("trade_bridge_vendor", ""))
    options = " / ".join(vendor.id for vendor in VENDORS)
    text = f"  选择交易桥 [{options}]"
    if current is not None:
        text += f"（当前 {current.id}，回车保留）"
    text += ": "
    answer = ask(text)
    if not answer:
        return current
    return find_vendor(answer)


def interact(values: dict[str, str], *, ask, ask_secret) -> dict:
    """逐功能询问开关，开启的功能再追问配置，返回更新后的 values。

    供 ``setup`` 与 ``jqcli tools config`` 共用：两处都需要「先问是否开启，
    开启了才问配置」，把流程放一处，避免文案和行为漂移。

    Args:
        values: 已有的 ``[jqtools]`` 键值。
        ask: 普通输入函数，``ask(提示文本) -> 用户输入``。
        ask_secret: 敏感输入函数（setup 里会关回显）。
    """
    for feature in FEATURES:
        current = feature_enabled(feature.id, values)
        hint = "Y/n" if current else "y/N"
        answer = ask(f"是否启用「{feature.label}」功能？[{hint}]: ")
        enabled = parse_bool(answer) if answer else current
        values[feature.id] = "true" if enabled else "false"
        if not enabled:
            continue

        if feature.id == "trade_bridge":
            vendor = ask_vendor(values, ask)
            if vendor is None:
                values["trade_bridge"] = "false"
                continue
            values["trade_bridge_vendor"] = vendor.id
            items = vendor.items
        else:
            items = feature.items

        for item in items:
            current_value = values.get(item.key, "") or item.default
            text = f"  {item.label}"
            if current_value:
                text += f"（当前 {mask_value(item.key, current_value)}，回车保留）"
            text += ": "
            answer = (ask_secret if item.secret else ask)(text)
            if answer:
                values[item.key] = answer
            elif current_value:
                values[item.key] = current_value
    return values


def describe_status(values: dict[str, str] | None = None) -> dict:
    """只读体检：各功能开关、配置完整性、库目录存在性（供 setup --check 用）。"""
    values = read_values() if values is None else values
    libdir = resolve_library_dir()
    features = []
    for feature in FEATURES:
        enabled = feature_enabled(feature.id, values)
        missing = [item.key for item in missing_items(feature.id, values)] if enabled else []
        features.append({
            "id": feature.id,
            "label": feature.label,
            "enabled": enabled,
            "missing": missing,
        })

    vendor = active_vendor(values)
    vendor_info = None
    if vendor is not None:
        vendor_info = {
            "id": vendor.id,
            "label": vendor.label,
            "filename": vendor.filename,
            "missing": [item.key for item in vendor_missing_items(vendor, values)],
        }

    library_files = {}
    if os.path.isdir(libdir):
        for name in (BASE_LIBRARY,):
            library_files[name] = os.path.exists(os.path.join(libdir, name))
        for candidate in VENDORS:
            library_files[candidate.filename] = os.path.exists(
                os.path.join(libdir, candidate.filename)
            )

    return {
        "library_dir": libdir,
        "library_dir_exists": os.path.isdir(libdir),
        "library_files": library_files,
        "features": features,
        "vendor": vendor_info,
    }


def mask_value(key: str, value: str) -> str:
    """敏感项脱敏：保留前 4 位，其余打码；短值全打码。"""
    if not value:
        return ""
    if key in _SECRET_KEYS:
        text = str(value)
        if len(text) <= 8:
            return "*" * len(text)
        return text[:4] + "*" * (len(text) - 4)
    return value


def _secret_keys() -> frozenset:
    keys = set()
    for item in FEISHU_ITEMS:
        if item.secret:
            keys.add(item.key)
    for vendor in VENDORS:
        for item in vendor.items:
            if item.secret:
                keys.add(item.key)
    return frozenset(keys)


_SECRET_KEYS = _secret_keys()


def _constant_to_key() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in FEISHU_ITEMS:
        mapping[item.constant_name] = item.key
    for vendor in VENDORS:
        for item in vendor.items:
            mapping[item.constant_name] = item.key
    return mapping


def mask_constant(constant: str, value: str) -> str:
    """按源码常量名脱敏（tools show --mask 用）。"""
    key = _CONSTANT_TO_KEY.get(constant, "")
    return mask_value(key, value) if key else value


_CONSTANT_TO_KEY = _constant_to_key()
