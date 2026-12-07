"""research - 研究环境 HTTP 传输层。

封装对聚宽研究环境（Jupyter 服务）的 HTTP 调用。所有方法都先 navigate /research
触发 JupyterHub spawn 用户 server，再 retry 直到端点响应。整个过程纯 HTTP
不 fallback 浏览器（用户 2026-07-20 要求"不必每次先 research list"——
每个 method 独立可用）。

- _navigate_to_user_research: navigate /research 触发 spawn
- _retry_until_dict / _retry_call: 通用 retry-until-ok 包装
- list_research_files: 列出文件/目录（contents API）
- create_research_file: 创建文件/文件夹（POST 创 untitled + PATCH rename）
- rename_research_file: 重命名
- trash_research_files: 移入回收站（批量）
- delete_research_file: 永久删除
- download_research_file: 下载文件内容
- upload_research_file: 上传文件内容
- normalize_file_info: 把 Jupyter item dict 转为统一 FileInfo dict
"""

import re
import time
from typing import Any

from transport.client import ApiClient
from transport.errors import (
    ApiError,
    NetworkError,
    NotAuthenticatedError,
    NotFoundError,
    ServiceNotReadyError,
    UsageError,
)

_USER_ID_RE = re.compile(r"/user/(\d+)/")

# 研究环境冷启动等待表：1 次原始请求 + 3 次重试，间隔递增，累计 30 秒。
# 依据使用经验：首次 research list 会触发 spawn 并失败，第二次在 20 秒内
# 就能成功。所以不需要长窗口，5/10/15 足够覆盖，且失败得快、用户可立即重跑。
# 为什么不是「固定 2 秒 × 30 次」：每次失败都要先判别登录态，盲目重试
# 30 次会反复走诊断/OAuth 链，日志噪音大且耗时不可控。
_RETRY_WAITS: tuple[float, ...] = (5.0, 10.0, 15.0)

# 浏览器 HAR 实测：Jupyter API 请求的 Referer 指向 tree 页面，不是主站列表页
_JUPYTER_ACCEPT = "application/json, text/javascript, */*; q=0.01"


def _jupyter_headers(client: ApiClient, uid: str) -> dict[str, str]:
    """浏览器 HAR 实测：Jupyter API 请求携带的 headers。

    与主站 AJAX 请求的区别：
    - Accept: jQuery AJAX 风格（非 */*）
    - Referer: /user/{uid}/tree?（非 /algorithm/index/list）
    - X-XSRFToken: 从 JupyterHub 的 _xsrf cookie 中读取
    """
    headers: dict[str, str] = {
        "Accept": _JUPYTER_ACCEPT,
        "Referer": f"{client.api_base}/user/{uid}/tree?",
    }
    for c in client._client.cookies.jar:
        if c.name == "_xsrf" and "joinquant" in (c.domain or ""):
            headers["X-XSRFToken"] = c.value
            break
    return headers


def _navigate_to_user_research(client: ApiClient, uid: str, path: str) -> None:
    """Navigate /research 触发 JupyterHub spawn 用户 server（best-effort，失败由 caller 自己 retry）。"""
    spawn_path = f"/research?target=research&url=/user/{uid}/tree/{path}"
    client._send("GET", spawn_path, follow_redirects=True, _accept_kind="html", timeout=15)


def _resolve_waits(
    max_attempts: int | None,
    retry_interval: float | None,
    waits: tuple[float, ...] | None,
) -> tuple[float, ...]:
    """决定重试等待表。

    - 显式 waits：直接用；
    - 显式 max_attempts / retry_interval：保留旧语义（固定间隔，总尝试次数）；
    - 都不传：默认 _RETRY_WAITS = 5/10/15 秒。
    """
    if waits is not None:
        return tuple(waits)
    if max_attempts is not None or retry_interval is not None:
        attempts = max(1, int(max_attempts if max_attempts is not None else 30))
        return (float(retry_interval if retry_interval is not None else 2.0),) * (attempts - 1)
    return _RETRY_WAITS


def _should_retry(exc: Exception, idempotent: bool) -> bool:
    """判断异常是否值得重试。

    - 确定性结果（404 / 用法错误 / 重登后仍未认证）立即失败；
    - ServiceNotReadyError 说明请求没到业务层，无论幂等与否都可重试；
    - 非幂等写操作（POST 创建、批量 trash）遇到其它异常不重试，
      避免「请求其实已成功、重试又创建一份」。
    """
    if isinstance(exc, (NotFoundError, UsageError, NotAuthenticatedError)):
        return False
    if isinstance(exc, ServiceNotReadyError):
        return True
    if not idempotent:
        return False
    if isinstance(exc, (ApiError, NetworkError)):
        return True
    # 兼容旧行为：幂等读操作遇到未知异常也重试
    return True


def _log_info(client: ApiClient, message: str) -> None:
    """重试主线日志：写 JQBot（终端可见 + 文件），日志失败绝不影响业务。

    走 JQBot 而不是 client._log：后者是 jqcli.http，只写文件不刷终端，
    冷启动时用户需要看到「第几次重试、还要等多久」。
    每一次 HTTP 请求的细节仍在 jqcli.http（文件里）。
    """
    try:
        from core.logger import logger as _jq_logger
        _jq_logger.main.info(message)
    except Exception:
        pass


def _run_navigate(client: ApiClient, navigate) -> None:
    """执行 navigate（触发 spawn 的导航请求），失败不打断重试。

    冷启动时 navigate 本身就会 302 到登录页并抛 ServiceNotReadyError——
    它只是「踢一脚触发 spawn」的手段，真正的就绪判据是后续业务请求。
    如果让 navigate 的异常冒泡，重试循环一次都进不去（2026-12-07 实测）。
    """
    if navigate is None:
        return
    started = time.monotonic()
    _log_info(client, "[research] navigate 触发研究环境 spawn（仅首次尝试执行）")
    try:
        navigate()
    except ServiceNotReadyError as e:
        _log_info(
            client,
            f"[research] navigate 未成功（{time.monotonic() - started:.2f}s）：{e}"
            "——已忽略，继续用业务请求探测是否就绪",
        )
    except Exception as e:
        _log_info(
            client,
            f"[research] navigate 异常（{time.monotonic() - started:.2f}s）："
            f"{type(e).__name__}: {e}——已忽略，继续重试",
        )
    else:
        _log_info(client, f"[research] navigate 完成（{time.monotonic() - started:.2f}s）")


def _handle_not_ready(client: ApiClient, state: dict[str, bool]) -> str | None:
    """研究环境未就绪时判别原因：登录问题才重登，冷启动只等待。

    Returns:
        实际执行的动作名（"login" / "jupyter"），未做动作时返回 None。
    """
    try:
        diagnosis = client.diagnose_research_failure()
    except Exception as e:  # 诊断本身失败不影响重试，按冷启动处理
        _log_info(client, f"[research] 诊断研究环境失败原因时异常（按冷启动处理）: {e}")
        return None

    if diagnosis == "login":
        if state["login_refreshed"]:
            _log_info(client, "[research] 本次会话已重登过一次，不再重复登录")
            return None
        state["login_refreshed"] = True
        _log_info(client, "[research] 判定为登录问题 → 重新登录一次（保留 Jupyter 凭证）")
        client.refresh_auth()
        return "login"

    if diagnosis == "jupyter":
        if state["jupyter_refreshed"]:
            _log_info(client, "[research] 本次会话已刷过 Jupyter 凭证，不再重复刷新")
            return None
        state["jupyter_refreshed"] = True
        _log_info(client, "[research] 判定为 Jupyter 凭证缺失 → 走一次 OAuth 链刷新")
        client.refresh_jupyter_auth()
        return "jupyter"

    _log_info(client, "[research] 判定为冷启动 → 只等待，不重登、不刷新 cookie")
    return None


def _retry_until_dict(
    client: ApiClient,
    method_name: str,
    fetch_fn,
    max_attempts: int | None = None,
    retry_interval: float | None = None,
    *,
    waits: tuple[float, ...] | None = None,
    idempotent: bool = True,
    navigate=None,
) -> dict[str, Any]:
    """retry fetch_fn(client) 直到返回 dict。

    研究环境冷启动时 fetch 会抛 ServiceNotReadyError；此时先判别是登录问题
    还是 server 没起来，只有登录问题才重登，冷启动只等待。默认等待 5/10/15 秒。
    """
    schedule = _resolve_waits(max_attempts, retry_interval, waits)
    total = len(schedule) + 1
    state = {"login_refreshed": False, "jupyter_refreshed": False}
    last_err: Exception | None = None
    started = time.monotonic()
    retries = 0
    logins = 0
    jupyter_refreshes = 0

    _log_info(
        client,
        f"[research] ── {method_name} 开始 | 预算 {total} 次尝试"
        f"（重试间隔 {', '.join(f'{w:.0f}' for w in schedule) or '无'} 秒）"
        f" | idempotent={idempotent} | jar={getattr(client, '_jar_names', lambda: [])()}"
    )

    for attempt in range(1, total + 1):
        attempt_started = time.monotonic()
        # navigate 只在首次触发 spawn：冷启动时它自己就会走完整 OAuth 链
        # （多步 302，单次 5~15 秒），每次重试都重走一遍纯属浪费
        if attempt == 1:
            _run_navigate(client, navigate)
        try:
            result = fetch_fn(client)
            if isinstance(result, dict):
                _log_info(
                    client,
                    f"[research] 尝试 {attempt}/{total} 成功 | "
                    f"{time.monotonic() - attempt_started:.2f}s"
                )
                _log_info(
                    client,
                    f"[research] ── {method_name} 成功 | 总耗时 {time.monotonic() - started:.2f}s"
                    f"，尝试 {attempt} 次，重试 {retries} 次，重新登录 {logins} 次"
                    f"，Jupyter 刷新 {jupyter_refreshes} 次"
                )
                return result
            last_err = ApiError(f"{method_name} 返回非 dict")
            _log_info(
                client,
                f"[research] 尝试 {attempt}/{total} 返回非 dict"
                f"（{type(result).__name__}）| {time.monotonic() - attempt_started:.2f}s"
            )
        except Exception as e:
            last_err = e
            _log_info(
                client,
                f"[research] 尝试 {attempt}/{total} 失败：{type(e).__name__} | "
                f"{time.monotonic() - attempt_started:.2f}s | {e}"
            )
            if not _should_retry(e, idempotent):
                _log_info(
                    client,
                    f"[research] ── {method_name} 放弃（{type(e).__name__} 属确定性错误，不重试）"
                    f" | 总耗时 {time.monotonic() - started:.2f}s"
                )
                raise
            if isinstance(e, ServiceNotReadyError):
                action = _handle_not_ready(client, state)
                if action == "login":
                    logins += 1
                elif action == "jupyter":
                    jupyter_refreshes += 1

        if attempt >= total:
            break
        wait = schedule[attempt - 1]
        retries += 1
        _log_info(
            client,
            f"[research] 等待 {wait:.0f} 秒后重试（第 {attempt}/{len(schedule)} 次）"
            f" | 已累计等待 {sum(schedule[:attempt]):.0f} 秒"
        )
        time.sleep(wait)

    total_elapsed = time.monotonic() - started
    _log_info(
        client,
        f"[research] ── {method_name} 失败 | 总耗时 {total_elapsed:.2f}s，尝试 {total} 次"
        f"，重试 {retries} 次，重新登录 {logins} 次，Jupyter 刷新 {jupyter_refreshes} 次"
        f" | 最后错误={type(last_err).__name__ if last_err else 'None'}"
    )
    if isinstance(last_err, ServiceNotReadyError):
        raise ServiceNotReadyError(
            f"{method_name} 等研究环境就绪超时（已重试 {len(schedule)} 次，"
            f"累计等待 {sum(schedule):.0f} 秒）: {last_err}"
        )
    raise ApiError(
        f"{method_name} 等 JupyterHub 服务可用超时（重试 {len(schedule)} 次，"
        f"累计等待 {sum(schedule):.0f} 秒）: {last_err}"
    )


def _retry_call(
    client: ApiClient,
    method_name: str,
    call_fn,
    max_attempts: int | None = None,
    retry_interval: float | None = None,
    *,
    waits: tuple[float, ...] | None = None,
    idempotent: bool = True,
    navigate=None,
) -> Any:
    """retry call_fn() 直到不抛异常（用于 DELETE 之类期望 None / 抛错即失败）。"""
    schedule = _resolve_waits(max_attempts, retry_interval, waits)
    total = len(schedule) + 1
    state = {"login_refreshed": False, "jupyter_refreshed": False}
    last_err: Exception | None = None
    started = time.monotonic()
    retries = 0
    logins = 0
    jupyter_refreshes = 0

    _log_info(
        client,
        f"[research] ── {method_name} 开始 | 预算 {total} 次尝试"
        f"（重试间隔 {', '.join(f'{w:.0f}' for w in schedule) or '无'} 秒）"
        f" | idempotent={idempotent}"
    )

    for attempt in range(1, total + 1):
        attempt_started = time.monotonic()
        if attempt == 1:
            _run_navigate(client, navigate)
        try:
            result = call_fn()
            _log_info(
                client,
                f"[research] 尝试 {attempt}/{total} 成功 | "
                f"{time.monotonic() - attempt_started:.2f}s"
            )
            _log_info(
                client,
                f"[research] ── {method_name} 成功 | 总耗时 {time.monotonic() - started:.2f}s"
                f"，尝试 {attempt} 次，重试 {retries} 次，重新登录 {logins} 次"
                f"，Jupyter 刷新 {jupyter_refreshes} 次"
            )
            return result
        except Exception as e:
            last_err = e
            _log_info(
                client,
                f"[research] 尝试 {attempt}/{total} 失败：{type(e).__name__} | "
                f"{time.monotonic() - attempt_started:.2f}s | {e}"
            )
            if not _should_retry(e, idempotent):
                _log_info(
                    client,
                    f"[research] ── {method_name} 放弃（{type(e).__name__} 属确定性错误，不重试）"
                    f" | 总耗时 {time.monotonic() - started:.2f}s"
                )
                raise
            if isinstance(e, ServiceNotReadyError):
                action = _handle_not_ready(client, state)
                if action == "login":
                    logins += 1
                elif action == "jupyter":
                    jupyter_refreshes += 1

        if attempt >= total:
            break
        wait = schedule[attempt - 1]
        retries += 1
        _log_info(
            client,
            f"[research] 等待 {wait:.0f} 秒后重试（第 {attempt}/{len(schedule)} 次）"
            f" | 已累计等待 {sum(schedule[:attempt]):.0f} 秒"
        )
        time.sleep(wait)

    _log_info(
        client,
        f"[research] ── {method_name} 失败 | 总耗时 {time.monotonic() - started:.2f}s"
        f"，尝试 {total} 次，重试 {retries} 次，重新登录 {logins} 次"
        f"，Jupyter 刷新 {jupyter_refreshes} 次"
        f" | 最后错误={type(last_err).__name__ if last_err else 'None'}"
    )
    if isinstance(last_err, ServiceNotReadyError):
        raise ServiceNotReadyError(
            f"{method_name} 等研究环境就绪超时（已重试 {len(schedule)} 次，"
            f"累计等待 {sum(schedule):.0f} 秒）: {last_err}"
        )
    raise ApiError(
        f"{method_name} 等 JupyterHub 服务可用超时（重试 {len(schedule)} 次，"
        f"累计等待 {sum(schedule):.0f} 秒）: {last_err}"
    )


def discover_user_id(client: ApiClient) -> str:
    """从 /default/index/researchList 的 path 字段提取 user_id。

    仅在 uid 缓存缺失或失效时调用，正常情况下由 HttpTransport 维护缓存。
    """
    payload = client.get("/default/index/researchList", follow_redirects=True)
    items = payload.get("data", []) if isinstance(payload, dict) else []
    for item in items:
        m = _USER_ID_RE.search(str(item.get("path", "")))
        if m:
            return m.group(1)
    raise ApiError("无法从 researchList 提取 user_id")


def list_research_files(
    client: ApiClient,
    *,
    uid: str,
    path: str = "",
    max_attempts: int | None = None,
    retry_interval: float | None = None,
) -> dict[str, Any]:
    """调 Jupyter contents API 列出研究环境文件/子目录。"""
    def _step(c: ApiClient) -> Any:
        url = f"/user/{uid}/api/contents/{path}".rstrip("/")
        url = f"{url}?type=directory&_={int(time.time() * 1000)}"
        return c.get(url, follow_redirects=True, headers=_jupyter_headers(c, uid),
                     _inject_token=False, timeout=15)

    payload = _retry_until_dict(
        client,
        "list_research_files",
        _step,
        max_attempts,
        retry_interval,
        idempotent=True,
        navigate=lambda: _navigate_to_user_research(client, uid, path),
    )
    return {
        "path": payload.get("path", ""),
        "last_modified": payload.get("last_modified", ""),
        "items": payload.get("content", []) or [],
    }


# Jupyter content type 与聚宽 file_type 的映射
_NOTEBOOK_CONTENT: dict[str, Any] = {
    "cells": [],
    "metadata": {},
    "nbformat": 4,
    "nbformat_minor": 5,
}


def _type_to_jquery(file_type: str) -> str:
    """聚宽 file_type → Jupyter URL ?type= 查询参数。"""
    if file_type == "folder":
        return "directory"
    if file_type in ("notebook", "terminal"):
        return file_type
    return "file"


def _build_create_payload(file_type: str) -> dict[str, Any]:
    """根据聚宽 file_type 构造 Jupyter POST body。"""
    if file_type == "folder":
        return {"type": "directory"}
    if file_type == "notebook":
        return {"type": "notebook", "content": _NOTEBOOK_CONTENT}
    if file_type == "terminal":
        return {"type": "terminal", "terminals": 1}
    return {"type": "file", "content": "", "format": "text"}


def create_research_file(
    client: ApiClient, *, uid: str, name: str, file_type: str = "notebook"
) -> dict[str, Any]:
    """通过聚宽 Jupyter API 创建研究环境文件/文件夹。"""
    body = _build_create_payload(file_type)
    type_param = _type_to_jquery(file_type)
    url = f"/user/{uid}/api/contents?type={type_param}"

    payload = _retry_until_dict(
        client,
        "create_research_file (POST)",
        lambda c: c.post(url, json=body, headers=_jupyter_headers(c, uid)),
        # 非幂等：请求若已到业务层并创建成功，重试会多建一份文件
        idempotent=False,
        navigate=lambda: _navigate_to_user_research(client, uid, ""),
    )

    created_name = payload.get("name", "")
    if not created_name:
        raise ApiError("Jupyter create 接口未返回文件名")
    if created_name == name:
        return payload

    return rename_research_file(
        client=client, uid=uid, old_name=created_name, new_name=name
    )


def rename_research_file(
    client: ApiClient, *, uid: str, old_name: str, new_name: str
) -> dict[str, Any]:
    """通过 Jupyter PATCH 重命名研究环境文件。"""
    if "/" in old_name:
        parent = old_name.rsplit("/", 1)[0]
        target_path = f"{parent}/{new_name}"
    else:
        target_path = new_name

    url = f"/user/{uid}/api/contents/{old_name}"
    body = {"path": target_path}
    return _retry_until_dict(
        client,
        "rename_research_file",
        lambda c: c.patch(url, json=body, headers=_jupyter_headers(c, uid)),
        navigate=lambda: _navigate_to_user_research(client, uid, ""),
    )


def trash_research_files(
    client: ApiClient, *, uid: str, names: list[str]
) -> dict[str, Any]:
    """通过聚宽 trash 接口将文件移入回收站（支持批量，单次请求）。"""
    url = f"/user/{uid}/trash/"
    return _retry_until_dict(
        client,
        "trash_research_files",
        lambda c: c.post(url, json=names, headers=_jupyter_headers(c, uid)),
        # 非幂等：批量移入回收站重试可能重复处理
        idempotent=False,
        navigate=lambda: _navigate_to_user_research(client, uid, ""),
    )


def delete_research_file(
    client: ApiClient, *, uid: str, name: str
) -> None:
    """通过 Jupyter DELETE 永久删除研究环境文件（不可恢复）。"""
    url = f"/user/{uid}/api/contents/{name}"
    _retry_call(
        client,
        "delete_research_file",
        lambda: client.delete(url, headers=_jupyter_headers(client, uid)),
        navigate=lambda: _navigate_to_user_research(client, uid, ""),
    )


def download_research_file(
    client: ApiClient, *, uid: str, name: str
) -> dict[str, Any]:
    """通过 Jupyter GET 下载研究环境文件内容。"""
    cleaned = name.rstrip("/")
    url = f"/user/{uid}/api/contents/{cleaned}"
    payload = _retry_until_dict(
        client,
        "download_research_file",
        lambda c: c.get(url, follow_redirects=True, headers=_jupyter_headers(c, uid),
                        _inject_token=False, timeout=15),
        navigate=lambda: _navigate_to_user_research(client, uid, cleaned),
    )
    if payload.get("type") == "directory":
        raise ApiError(f"'{name}' 是目录，请用 research list 查看目录内容")
    return {
        "name": payload.get("name", ""),
        "path": payload.get("path", ""),
        "type": payload.get("type", ""),
        "content": payload.get("content"),
        "format": payload.get("format"),
        "mimetype": payload.get("mimetype"),
    }


def upload_research_file(
    client: ApiClient, *, uid: str, name: str, content: Any, file_type: str = "file"
) -> dict[str, Any]:
    """通过 Jupyter PUT 上传文件内容到研究环境（创建 / 覆盖）。"""
    url = f"/user/{uid}/api/contents/{name}"
    if file_type == "notebook":
        body = {"type": "notebook", "content": content}
    else:
        body = {"type": "file", "format": "text", "content": content}
    return _retry_until_dict(
        client,
        "upload_research_file",
        lambda c: c.put(url, json=body, headers=_jupyter_headers(c, uid)),
        navigate=lambda: _navigate_to_user_research(client, uid, name),
    )


# .log 文件名格式(mode + runtime 由 jqtool._generate_log_name 生成):
#   6段(回测类:backtest/test):  {mode}_{YYYYMMDD}_{HHMM}_{start}_{end}_{cash}.log
#   2段(模拟类:sim/simreal):    {mode}_{YYYYMMDD}_{HHMM}.log
# 例: backtest_20260712_1511_2026-07-09_2026-07-10_100000.log
# 例: sim_20260714_1707.log
# 旧版带策略名段的日志命名(2026-07-18 格式改版前) 不参与精确匹配,只走兜底分支。
#
# 2026-07-18 重构:前缀是分类标签(backtest/test/sim/simreal),匹配器只按
# runtime + start/end/cash 识别,前缀仅作 _LOG_NAME_PATTERN 合法性判定的
# 最小字符 [a-z]+(兼容未来扩展),不写死白名单。mode group 仍保留供调用方参考。
_LOG_NAME_PATTERN = re.compile(
    r"^(?P<mode>[a-z]+)_"
    r"(?P<run_date>\d{8})_(?P<run_time>\d{4})"
    r"(?:_(?P<start_date>\d{4}-\d{2}-\d{2})_(?P<end_date>\d{4}-\d{2}-\d{2})_(?P<cash>\d+))?"
    r"\.log$"
)

TOLERANCE_MINUTES = 10  # 容差上限（分钟），超过则视为情况 3


def _runtime_minutes_diff(candidate_runtime: str, target_runtime: str):
    """两个 YYYYMMDD_HHMM runtime 的分钟差绝对值；格式不匹配或日期不同返回 None。"""
    if len(candidate_runtime) != 13 or len(target_runtime) != 13:
        return None
    if candidate_runtime[:8] != target_runtime[:8]:
        return None
    try:
        h1, m1 = int(candidate_runtime[9:11]), int(candidate_runtime[11:13])
        h2, m2 = int(target_runtime[9:11]), int(target_runtime[11:13])
    except ValueError:
        return None
    return abs((h1 * 60 + m1) - (h2 * 60 + m2))


def _recent_candidates(log_files, limit=3):
    """返回最近 N 条候选文件名（按 last_modified 倒序）。"""
    if not log_files:
        return []
    return [
        f.get("name", "")
        for f in sorted(
            log_files,
            key=lambda x: x.get("last_modified", "") or "",
            reverse=True,
        )
        if f.get("name", "") and _LOG_NAME_PATTERN.match(f.get("name", "")) is not None
    ][:limit]


def find_backtest_log(
    log_files: list[dict[str, Any]],
    strategy_name: str,
    backtest_id: str,
    today_prefix: str = "",
    runtime: str = "",
    start_date: str = "",
    end_date: str = "",
    capital: int | None = None,
) -> tuple[str | None, str | None]:
    """在日志文件列表中按优先级查找回测日志。

    匹配优先级（从高到低）：
    1. runtime 精确匹配(mode + YYYYMMDD + HHMM),兼容 2 段和 6 段格式
    2. runtime 精确匹配失败 → 容差匹配(T2/M1 严格一致 + T1 差 ≤ 10 分钟)
    3. 按文件名精确匹配 start_date / end_date / capital(仅 6 段格式)
    4. 今天的日志中匹配策略名(兼容旧版带策略名的 .log)
    5. 所有日志中匹配策略名(按 last_modified 倒序)
    6. 兜底:任何 jqtool 命名的 log(backtest_/sim_)按 last_modified 倒序取最新

    Returns:
        (log_name, notes): log_name=None 时 notes 描述失败原因
    """
    # 优先级1：runtime 精确匹配
    if runtime:
        candidates = []
        for f in log_files:
            name = f.get("name", "")
            if "jq_server" in name:
                continue
            m = _LOG_NAME_PATTERN.match(name)
            if not m:
                continue
            actual_runtime = f"{m.group('run_date')}_{m.group('run_time')}"
            if actual_runtime != runtime:
                continue
            if m.group("start_date") is not None:
                if start_date and m.group("start_date") != start_date:
                    continue
                if end_date and m.group("end_date") != end_date:
                    continue
                if capital is not None and int(m.group("cash")) != capital:
                    continue
            candidates.append((name, f.get("last_modified", "") or ""))
        if candidates:
            candidates.sort(key=lambda x: x[1], reverse=True)
            return candidates[0][0], None
        # 优先级2：容差匹配
        tol_candidates = []
        for f in log_files:
            name = f.get("name", "")
            if "jq_server" in name:
                continue
            m = _LOG_NAME_PATTERN.match(name)
            if not m:
                continue
            if m.group("start_date") is None:
                continue
            if start_date and m.group("start_date") != start_date:
                continue
            if end_date and m.group("end_date") != end_date:
                continue
            if capital is not None and int(m.group("cash")) != capital:
                continue
            actual_runtime = f"{m.group('run_date')}_{m.group('run_time')}"
            diff = _runtime_minutes_diff(actual_runtime, runtime)
            if diff is None or diff > TOLERANCE_MINUTES:
                continue
            tol_candidates.append((diff, name))
        if tol_candidates:
            tol_candidates.sort(key=lambda x: (x[0], x[1]))
            chosen_diff, chosen_name = tol_candidates[0]
            return chosen_name, f"tolerance_match:diff={chosen_diff}min"
        recent = _recent_candidates(log_files, limit=3)
        if recent:
            return None, f"no_match:precise=0,tolerance=0,latest={';'.join(recent)}"
        return None, "no_match:precise=0,tolerance=0,latest=0"

    # 优先级3（旧路径，保持不变）
    if start_date or end_date or capital is not None:
        candidates = []
        for f in log_files:
            name = f.get("name", "")
            if "jq_server" in name:
                continue
            m = _LOG_NAME_PATTERN.match(name)
            if not m:
                continue
            if m.group("start_date") is None:
                continue
            if start_date and m.group("start_date") != start_date:
                continue
            if end_date and m.group("end_date") != end_date:
                continue
            if capital is not None and int(m.group("cash")) != capital:
                continue
            candidates.append((name, f.get("last_modified", "") or ""))
        if candidates:
            candidates.sort(key=lambda x: x[1], reverse=True)
            return candidates[0][0], None
        return None, "no_match:precise=0,start_end_cash=0"

    # 优先级4-6（旧路径，保持不变）
    _strategy_pattern = re.compile(re.escape(strategy_name) + r'_\d{8}_')
    if today_prefix:
        today_matches = [
            f for f in log_files
            if _strategy_pattern.search(f.get("name", ""))
            and today_prefix in f.get("name", "")
            and "jq_server" not in f.get("name", "")
        ]
        if today_matches:
            today_matches.sort(key=lambda x: x.get("name", ""), reverse=True)
            return today_matches[0]["name"], None

    name_matches = [
        f for f in log_files
        if _strategy_pattern.search(f.get("name", ""))
        and "jq_server" not in f.get("name", "")
    ]
    if name_matches:
        name_matches.sort(key=lambda x: x.get("last_modified", "") or "", reverse=True)
        return name_matches[0]["name"], None

    jqtool_files = [
        f for f in log_files
        if "jq_server" not in f.get("name", "")
        and _LOG_NAME_PATTERN.match(f.get("name", "")) is not None
    ]
    if jqtool_files:
        jqtool_files.sort(key=lambda x: x.get("last_modified", "") or "", reverse=True)
        return jqtool_files[0]["name"], None

    return None, None


def normalize_file_info(raw: dict[str, Any]) -> dict[str, Any]:
    """Jupyter item dict → 统一 FileInfo dict（供 dict_to_file_info 使用）。

    浏览器路径返回的字段有限（name/type/href），新字段在浏览器模式下为 None/空。
    """
    return {
        "name": raw.get("name", ""),
        "type": raw.get("type", ""),
        "path": raw.get("path", ""),
        "href": "",
        "writable": bool(raw.get("writable")) if raw.get("writable") is not None else None,
        "mimetype": raw.get("mimetype") or "",
        "created": raw.get("created", ""),
        "last_modified": raw.get("last_modified", ""),
        "size": raw.get("size"),
    }
