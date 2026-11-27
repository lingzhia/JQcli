"""research delete 支持子目录路径单元测试。

背景：transport/research.py 的 delete_research_file URL 拼接只支持文件名，
跟同模块的 download_research_file / list_research_files 不一致——
它们都能接收 "logs/<file>" 这样的子目录路径。
结果：HTTP DELETE 拼成 /user/{uid}/api/contents/<file>，对 logs/ 下文件返回 0 删除。

测试覆盖：
1. delete_research_file 接收 "logs/foo.log" 时 URL 拼成 /user/{uid}/api/contents/logs/foo.log
2. delete_research_file 接收纯文件名 "foo.log" 时 URL 拼成 /user/{uid}/api/contents/foo.log（兼容旧行为）
3. delete_research_file 接收多级路径 "logs/sub/foo.log" 时也透传
"""
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.research import delete_research_file


def make_mock_client():
    """构造最小 mock client，提供 delete_research_file 需要的属性。"""
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    # _jupyter_headers 会读 client._client.cookies.jar
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []  # 空 cookie jar，跳过 _xsrf 处理
    client._client = jar_holder
    client.delete = MagicMock(return_value=None)  # 204 No Content
    return client


def test_delete_subdirectory_path_uses_full_path_in_url():
    """子目录路径应原样拼到 URL，不能被丢弃。"""
    client = make_mock_client()
    delete_research_file(client=client, uid="12345", name="logs/old.log")

    client.delete.assert_called_once()
    called_url = client.delete.call_args[0][0]
    assert called_url == "/user/12345/api/contents/logs/old.log", (
        f"期望 URL 含子目录路径，实际: {called_url}"
    )


def test_delete_root_filename_still_works():
    """纯文件名（不带 /）应继续走根目录 URL，兼容旧行为。"""
    client = make_mock_client()
    delete_research_file(client=client, uid="12345", name="old.log")

    called_url = client.delete.call_args[0][0]
    assert called_url == "/user/12345/api/contents/old.log", (
        f"纯文件名应拼成 /user/.../contents/old.log，实际: {called_url}"
    )


def test_delete_nested_subdirectory_path():
    """多级子目录路径也应透传。"""
    client = make_mock_client()
    delete_research_file(client=client, uid="12345", name="logs/sub/old.log")

    called_url = client.delete.call_args[0][0]
    assert called_url == "/user/12345/api/contents/logs/sub/old.log", (
        f"多级路径透传失败: {called_url}"
    )


if __name__ == "__main__":
    test_delete_subdirectory_path_uses_full_path_in_url()
    test_delete_root_filename_still_works()
    test_delete_nested_subdirectory_path()
    print("All tests passed")