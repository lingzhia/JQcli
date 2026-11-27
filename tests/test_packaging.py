#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
打包配置回归测试（issue: 非 editable 安装丢子包）

背景：pyproject.toml 曾手写 `packages = ["api", "api.transport", "cli", "core",
"modules", "transport"]`，漏掉 modules.algorithm / modules.score /
modules.research / modules.history / modules.parse / cli.commands 六个子包。
`pip install .`（非 editable）装出来的包 import 直接失败，只有走 editable 安装
的开发者察觉不到。

现在改为 `[tool.setuptools.packages.find]` 自动发现，本文件守住三件事：
1. include 模式覆盖仓库里所有真实子包（新增子包不会被漏掉）
2. 配置模板随 core 包分发（装完首次运行能生成 ~/.jqcli/config.ini）
3. console script 入口指向真实可 import 的函数
"""

import fnmatch
import os
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PYPROJECT = os.path.join(ROOT, "pyproject.toml")

# 不作为发行包发布的目录
_EXCLUDE_DIRS = {"tests", "build", "dist", "scripts", "designs", "docs", "skills"}


def _load_pyproject() -> dict:
    with open(PYPROJECT, "rb") as f:
        return tomllib.load(f)


def _discover_source_packages() -> list[str]:
    """扫描仓库里所有带 __init__.py 的包，返回点分包名。"""
    packages = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [
            d for d in dirnames
            if d not in _EXCLUDE_DIRS
            and not d.startswith(".")
            and d != "__pycache__"
            and not d.endswith(".egg-info")
        ]
        if "__init__.py" not in filenames:
            continue
        rel = os.path.relpath(dirpath, ROOT)
        if rel == ".":
            continue
        packages.append(rel.replace(os.sep, "."))
    return sorted(packages)


def _include_patterns() -> list[str]:
    cfg = _load_pyproject()
    find_cfg = cfg.get("tool", {}).get("setuptools", {}).get("packages", {}).get("find", {})
    include = find_cfg.get("include")
    if include is None:
        # 老式手写 packages 列表
        explicit = cfg.get("tool", {}).get("setuptools", {}).get("packages")
        return list(explicit) if explicit else []
    return list(include)


def test_all_source_packages_matched_by_include_patterns():
    """每个真实子包都必须被 pyproject 的 include 模式覆盖，否则 wheel 会丢它。"""
    patterns = _include_patterns()
    assert patterns, "pyproject 既没有 packages.find.include 也没有 packages 列表"

    packages = _discover_source_packages()
    assert packages, "没扫到任何子包，测试自身有问题"

    missing = [
        pkg for pkg in packages
        if not any(fnmatch.fnmatchcase(pkg, pat) for pat in patterns)
    ]
    assert not missing, f"这些子包不会被安装：{missing}；pyproject include={patterns}"


def test_nested_subpackages_are_included():
    """子包（带点的名字）也要被覆盖——历史 bug 正是漏在子包这一层。"""
    packages = _discover_source_packages()
    nested = [p for p in packages if "." in p]
    assert nested, "没扫到嵌套子包"

    patterns = _include_patterns()
    missing = [
        p for p in nested
        if not any(fnmatch.fnmatchcase(p, pat) for pat in patterns)
    ]
    assert not missing, f"嵌套子包漏装：{missing}"


def test_config_template_ships_with_core_package():
    """配置模板必须在 core 包内，且声明为 package-data。"""
    template = os.path.join(ROOT, "core", "config.ini.example")
    assert os.path.exists(template), "core/config.ini.example 不存在"

    cfg = _load_pyproject()
    package_data = cfg.get("tool", {}).get("setuptools", {}).get("package-data", {})
    core_data = package_data.get("core", [])
    assert any("config.ini.example" in item for item in core_data), (
        f"core 的 package-data 未声明 config.ini.example，实际：{core_data}"
    )


def test_console_script_entry_point_is_importable():
    """pyproject 声明的 jqcli 入口必须指向真实函数。"""
    cfg = _load_pyproject()
    scripts = cfg.get("project", {}).get("scripts", {})
    assert "jqcli" in scripts, "pyproject 未声明 jqcli console script"

    target = scripts["jqcli"]
    module_path, _, func_name = target.partition(":")
    assert module_path and func_name, f"入口格式异常：{target}"

    module = __import__(module_path, fromlist=["__name__"])
    assert callable(getattr(module, func_name, None)), f"{target} 不是可调用对象"


def test_readme_exists_and_declared_as_long_description():
    """README 是 PyPI/仓库首页，且被 pyproject 引用。"""
    cfg = _load_pyproject()
    assert os.path.exists(os.path.join(ROOT, "README.md"))
    assert cfg.get("project", {}).get("readme") == "README.md"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"OK {name}")
