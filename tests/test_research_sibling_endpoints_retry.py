"""research 兄弟 endpoint（create/rename/trash/delete/download/upload）必须 navigate spawn + retry。

背景（2026-07-20）：用户原话"不必每次先 research list"，意思是单跑某个 endpoint
也要能 work。所以每个 method 都要先 navigate /research 触发 JupyterHub spawn，
再 retry 直到成功，不依赖前置 list_research_files。

测试覆盖 6 个兄弟 endpoint：每个 verify
- _send(navigate) 至少被调 1 次（navigate 触发）
- 实际端点（post/patch/put/delete/get）被 retry 调用（失败→成功）
"""

import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_mock_client(*, get_returns=None, post_returns=None, patch_returns=None,
                     delete_returns=None, put_returns=None):
    client = MagicMock()
    client.api_base = "https://www.joinquant.com"
    jar_holder = MagicMock()
    jar_holder.cookies.jar = []
    client._client = jar_holder
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    client._send = MagicMock(return_value=fake_resp)
    client.get = MagicMock(side_effect=get_returns if get_returns is not None else [{"path":"x","content":""}])
    client.post = MagicMock(side_effect=post_returns if post_returns is not None else [{"status":200}])
    client.patch = MagicMock(side_effect=patch_returns if patch_returns is not None else [{"path":"x","name":"x"}])
    client.delete = MagicMock(side_effect=delete_returns if delete_returns is not None else [None])
    client.put = MagicMock(side_effect=put_returns if put_returns is not None else [{"path":"x","name":"x"}])
    return client


def test_create_research_file_retries_until_success():
    """create 文件时 POST 和 PATCH 各自 retry：未就绪 → 成功。

    注意：POST 创建是非幂等操作，只有 ServiceNotReadyError（请求确定没到
    业务层）才重试；HTTP 503 / 网络异常重试可能重复建文件（见下一个用例）。
    """
    from transport.errors import ServiceNotReadyError
    client = make_mock_client(post_returns=[
        ServiceNotReadyError("研究环境尚未就绪"),  # POST 第 1 次：server 没起来
        {"name": "untitled1", "path": "untitled1"},  # POST 第 2 次成功
    ])
    # create_research_file 内部通过 rename_research_file 调用 patch，需要独立 side_effect
    client.patch = MagicMock(side_effect=[
        Exception("HTTP 503"),                  # PATCH 第 1 次失败
        {"name": "myname", "path": "myname"},  # PATCH 第 2 次成功
    ])
    from transport.research import create_research_file
    with patch("time.sleep"):
        result = create_research_file(client=client, uid="12345", name="myname", file_type="notebook")
    assert client._send.call_count >= 1, f"navigate 必须被调, 实际 _send={client._send.call_count}"
    assert client.post.call_count == 2, f"POST retry 期望 2 次, 实际 {client.post.call_count}"
    assert client.patch.call_count == 2, f"PATCH retry 期望 2 次, 实际 {client.patch.call_count}"


def test_rename_research_file_retries_on_failure():
    client = make_mock_client(patch_returns=[
        Exception("HTTP 503"),
        {"path": "old.log", "name": "new.log"},
    ])
    from transport.research import rename_research_file
    with patch("time.sleep"):
        rename_research_file(client=client, uid="12345", old_name="old.log", new_name="new.log")
    assert client._send.call_count >= 1
    assert client.patch.call_count == 2


def test_trash_research_files_retries_on_failure():
    from transport.errors import ServiceNotReadyError
    client = make_mock_client(post_returns=[
        ServiceNotReadyError("研究环境尚未就绪"),
        {"status": 200, "message": "ok"},
    ])
    from transport.research import trash_research_files
    with patch("time.sleep"):
        trash_research_files(client=client, uid="12345", names=["foo.log"])
    assert client._send.call_count >= 1
    assert client.post.call_count == 2


def test_delete_research_file_retries_on_failure():
    client = make_mock_client(delete_returns=[
        Exception("HTTP 503"),
        None,
    ])
    from transport.research import delete_research_file
    with patch("time.sleep"):
        delete_research_file(client=client, uid="12345", name="foo.log")
    assert client._send.call_count >= 1
    assert client.delete.call_count == 2


def test_download_research_file_retries_on_failure():
    client = make_mock_client(get_returns=[
        Exception("HTTP 503"),
        {"path": "foo.log", "name": "foo.log", "type": "file", "content": "hello"},
    ])
    from transport.research import download_research_file
    with patch("time.sleep"):
        result = download_research_file(client=client, uid="12345", name="foo.log")
    assert client._send.call_count >= 1
    assert client.get.call_count == 2
    assert result["content"] == "hello"


def test_upload_research_file_retries_on_failure():
    client = make_mock_client(put_returns=[
        Exception("HTTP 503"),
        {"name": "foo.log", "path": "foo.log"},
    ])
    from transport.research import upload_research_file
    with patch("time.sleep"):
        upload_research_file(client=client, uid="12345", name="foo.log", content="data")
    assert client._send.call_count >= 1
    assert client.put.call_count == 2


def test_create_research_file_does_not_retry_on_503():
    """POST 创建遇到 503 不重试：请求可能已到业务层，重试会多建一份文件。"""
    from transport.research import create_research_file

    client = make_mock_client(post_returns=[
        Exception("HTTP 503"),
        {"name": "untitled1", "path": "untitled1"},
    ])
    with patch("time.sleep"):
        try:
            create_research_file(client=client, uid="12345", name="myname", file_type="notebook")
            raise AssertionError("应抛异常")
        except Exception:
            pass
    assert client.post.call_count == 1, f"非幂等 POST 不得重试，实际 {client.post.call_count} 次"


def test_trash_research_files_does_not_retry_on_503():
    from transport.research import trash_research_files

    client = make_mock_client(post_returns=[
        Exception("HTTP 503"),
        {"status": 200, "message": "ok"},
    ])
    with patch("time.sleep"):
        try:
            trash_research_files(client=client, uid="12345", names=["foo.log"])
            raise AssertionError("应抛异常")
        except Exception:
            pass
    assert client.post.call_count == 1, f"非幂等 POST 不得重试，实际 {client.post.call_count} 次"
