"""Windows 入口脚本与文档说明的守护测试。

背景：仓库原有 scripts/jq_* 全是 bash 脚本，Windows 用户没有等价入口，
文档也没写清楚。这里锁住三件事：
1. Windows 入口脚本存在且能落到 `python -m cli`；
2. 批处理文件用 CRLF（cmd 对纯 LF 容错差）；
3. 三份使用文档都提到了 Windows 用法，避免以后改文档时漏掉。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO_ROOT, "scripts")


def _read(name: str) -> str:
    with open(os.path.join(SCRIPTS, name), "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def _read_doc(rel: str) -> str:
    with open(os.path.join(REPO_ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def test_jq_cmd_exists_and_forwards_to_cli():
    text = _read("jq.cmd")
    assert "python -m cli" in text
    assert "jqcli %*" in text
    # 空参数时打印帮助，与 POSIX 无参行为一致
    assert "-h" in text


def test_jq_install_cmd_installs_editable():
    text = _read("jq_install.cmd")
    assert "pip install -e ." in text
    assert "playwright install chromium" in text


def test_batch_files_use_crlf():
    for name in ("jq.cmd", "jq_install.cmd"):
        raw = open(os.path.join(SCRIPTS, name), "rb").read()
        assert b"\r\n" in raw, f"{name} 应使用 CRLF 换行"
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{name} 含裸 LF 换行"


def test_docs_mention_windows_entry():
    for rel in ("README.md", "SKILL.md", "docs/USAGE.md"):
        text = _read_doc(rel)
        assert "Windows" in text, f"{rel} 未提到 Windows"
    for rel in ("README.md", "docs/USAGE.md"):
        assert "jq.cmd" in _read_doc(rel), f"{rel} 未给出 Windows 脚本入口"
    assert "jq.cmd" in _read_doc("SKILL.md")
    assert "python -m playwright install chromium" in _read_doc("README.md")


def test_docs_do_not_leak_repo_url():
    """文档面向外部使用者，不应出现仓库地址。"""
    for rel in ("README.md", "SKILL.md", "docs/USAGE.md"):
        assert "github.com" not in _read_doc(rel), f"{rel} 不应包含仓库地址"


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\n{len(tests)} passed")


if __name__ == "__main__":
    main()
