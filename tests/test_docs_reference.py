"""文档一致性守护：skill 清单与 CLI 参考必须与代码同步。

背景：SKILL.md 与 skills/*.md 是给 Agent 加载的 skill，frontmatter 少了闭合 `---`
就不会被识别；docs/CLI-REFERENCE.md 是全部命令参数的唯一清单，代码加了参数而文档
没跟上，用户和 Agent 都会拿到过期信息。这里把两件事都钉死。

运行：python3 tests/test_docs_reference.py
"""

import os
import re
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO_ROOT)

TOP_COMMANDS = [
    "setup",
    "score",
    "query",
    "config",
    "tools",
    "probe",
    "auth",
    "strategies",
    "backtest",
    "community",
    "research",
]

# 这些全局选项在参考文档里统一列在「全局选项」一节，各命令小节允许不重复出现
GLOBAL_FLAGS = {
    "--help",
    "--account",
    "--http",
    "--cdp",
    "--browser",
    "--agent",
    "--trace-network",
    "--debug",
    "--json",
    "--cookies-file",
}


def _cli(*args):
    """跑 jqcli 的 -h，返回 stdout。用 -m cli 避免依赖是否装了 console script。"""
    proc = subprocess.run(
        [sys.executable, "-m", "cli", *args, "-h"],
        capture_output=True,
        text=True,
        cwd=_REPO_ROOT,
    )
    assert proc.returncode == 0, f"jqcli {' '.join(args)} -h 退出码 {proc.returncode}: {proc.stderr}"
    return proc.stdout


def _subcommands(help_text):
    """从帮助里抓二级子命令名（形如 ``    name   desc`` 的条目）。"""
    return [
        m.group(1)
        for m in re.finditer(r"^\s{4}([a-z][\w-]*)\s{2,}\S", help_text, re.M)
    ]


def _command_tree():
    """返回 {命令路径: 帮助文本}，含三级子命令。"""
    tree = {}
    for top in TOP_COMMANDS:
        top_help = _cli(top)
        tree[top] = top_help
        for sub in _subcommands(top_help):
            path = f"{top} {sub}"
            sub_help = _cli(top, sub)
            tree[path] = sub_help
            for sub3 in _subcommands(sub_help):
                tree[f"{path} {sub3}"] = _cli(top, sub, sub3)
    return tree


def test_every_skill_has_valid_frontmatter():
    """SKILL.md 与 skills/*.md 必须是合法 frontmatter（含闭合 ---）。"""
    paths = [os.path.join(_REPO_ROOT, "SKILL.md")]
    skills_dir = os.path.join(_REPO_ROOT, "skills")
    paths += [os.path.join(skills_dir, n) for n in sorted(os.listdir(skills_dir)) if n.endswith(".md")]

    for path in paths:
        text = open(path, encoding="utf-8").read()
        match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        assert match, f"{os.path.basename(path)} 缺少 frontmatter 或没有闭合的 ---"
        front = match.group(1)
        assert re.search(r"^name:\s*\S", front, re.M), f"{os.path.basename(path)} 缺 name"
        assert re.search(r"^description:", front, re.M), f"{os.path.basename(path)} 缺 description"
        assert re.search(r"^keywords:", front, re.M), f"{os.path.basename(path)} 缺 keywords"


def test_cli_reference_lists_every_command():
    """docs/CLI-REFERENCE.md 必须覆盖全部命令（顶层 + 子命令 + 三级）。"""
    path = os.path.join(_REPO_ROOT, "docs", "CLI-REFERENCE.md")
    doc = open(path, encoding="utf-8").read()
    tree = _command_tree()

    missing = []
    for command_path in tree:
        leaf = command_path.split()[-1]
        if not re.search(rf"^#+ `{re.escape(leaf)}`", doc, re.M):
            missing.append(command_path)
    assert not missing, f"CLI-REFERENCE.md 缺少这些命令的章节：{missing[:10]}"


def test_cli_reference_lists_every_flag():
    """每个命令的帮助里出现的选项，都要在参考文档里出现。"""
    path = os.path.join(_REPO_ROOT, "docs", "CLI-REFERENCE.md")
    doc = open(path, encoding="utf-8").read()
    tree = _command_tree()

    missing = []
    for command_path, help_text in tree.items():
        for flag in set(re.findall(r"(--[a-z][\w-]*)", help_text)):
            if flag in GLOBAL_FLAGS:
                continue
            if flag not in doc:
                missing.append((command_path, flag))
    assert not missing, f"CLI-REFERENCE.md 缺少这些参数说明：{missing[:10]}"


def test_readme_documents_skill_installation():
    """README 必须告诉读者 skill 怎么装到 Agent 里。"""
    readme = open(os.path.join(_REPO_ROOT, "README.md"), encoding="utf-8").read()
    assert "给 AI Agent 使用" in readme, "README 缺少 Agent 使用章节"
    assert "skills/jqcli-" in readme, "README 未列出分模块 skill"
    assert ".claude/skills" in readme or "skills 目录" in readme, "README 未说明安装位置"
    assert "CLI-REFERENCE.md" in readme, "README 未链接命令参考"


def test_usage_links_reference_doc():
    """USAGE 必须指向全量命令参考，避免用户以为第 4 章就是全部。"""
    usage = open(os.path.join(_REPO_ROOT, "docs", "USAGE.md"), encoding="utf-8").read()
    assert "CLI-REFERENCE.md" in usage, "USAGE 未链接 CLI-REFERENCE.md"
    assert "AI Agent 集成" in usage, "USAGE 缺少 Agent 集成章节"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\n{len(tests)} passed")
