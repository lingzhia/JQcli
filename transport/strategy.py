from __future__ import annotations

import base64
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlparse

from transport.client import ApiClient


_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class _StrategyListParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, Any]] = []
        self._in_row = False
        self._row_depth = 0
        self._row_html: list[str] = []
        self._cell_depth = 0
        self._cell_text: list[str] = []
        self._cells: list[str] = []
        self._links: list[str] = []
        self._internal_id: str | None = None
        self._folder_id: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        if tag == "tr" and self._has_class(attrs_dict, "algorithm_list"):
            self._in_row = True
            self._row_depth = 1
            self._row_html = [self.get_starttag_text() or ""]
            self._cells = []
            self._links = []
            self._internal_id = attrs_dict.get("_algorithmid") or attrs_dict.get("_algorithmId")
            self._folder_id = attrs_dict.get("_fid") or attrs_dict.get("_fId")
            return
        if not self._in_row:
            return
        self._row_html.append(self.get_starttag_text() or "")
        if self._internal_id is None:
            self._internal_id = attrs_dict.get("_algorithmid") or attrs_dict.get("_algorithmId")
        if self._folder_id is None:
            self._folder_id = attrs_dict.get("_fid") or attrs_dict.get("_fId")
        if tag in _VOID_TAGS:
            return
        self._row_depth += 1
        if tag in {"td", "th"}:
            self._cell_depth = 1
            self._cell_text = []
        elif self._cell_depth:
            self._cell_depth += 1
        if tag == "a" and attrs_dict.get("href"):
            self._links.append(str(attrs_dict["href"]))

    def handle_endtag(self, tag: str) -> None:
        if not self._in_row:
            return
        self._row_html.append(f"</{tag}>")
        if self._cell_depth:
            self._cell_depth -= 1
            if self._cell_depth == 0 and tag in {"td", "th"}:
                self._cells.append(_normalize_text(" ".join(self._cell_text)))
        self._row_depth -= 1
        if self._row_depth == 0:
            self.rows.append(
                {
                    "html": "".join(self._row_html),
                    "cells": self._cells,
                    "links": self._links,
                    "internal_id": self._internal_id,
                    "folder_id": self._folder_id,
                }
            )
            self._in_row = False

    def handle_data(self, data: str) -> None:
        if not self._in_row:
            return
        self._row_html.append(data)
        if self._cell_depth:
            self._cell_text.append(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.handle_data(unescape(f"&#{name};"))

    @staticmethod
    def _has_class(attrs: dict[str, str | None], class_name: str) -> bool:
        return class_name in str(attrs.get("class", "")).split()


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self._textarea_name: str | None = None
        self._textarea_id: str | None = None
        self._textarea_data: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key: value or "" for key, value in attrs}
        if tag == "input":
            value = attrs_dict.get("value", "")
            name = attrs_dict.get("name")
            id_ = attrs_dict.get("id")
            if name:
                self.fields[name] = value
            if id_:
                self.ids[id_] = value
        elif tag == "textarea":
            self._textarea_name = attrs_dict.get("name") or None
            self._textarea_id = attrs_dict.get("id") or None
            self._textarea_data = []

    def handle_endtag(self, tag: str) -> None:
        if tag != "textarea" or (self._textarea_name is None and self._textarea_id is None):
            return
        value = "".join(self._textarea_data)
        if self._textarea_name:
            self.fields[self._textarea_name] = value
        if self._textarea_id:
            self.ids[self._textarea_id] = value
        self._textarea_name = None
        self._textarea_id = None
        self._textarea_data = []

    def handle_data(self, data: str) -> None:
        if self._textarea_name is not None or self._textarea_id is not None:
            self._textarea_data.append(data)


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _strategy_id_from_links(links: list[str]) -> str | None:
    for link in links:
        query = parse_qs(urlparse(link).query)
        values = query.get("algorithmId")
        if values and values[0]:
            return values[0]
    return None


def _folder_id_from_row(row: dict[str, Any]) -> str | None:
    if row.get("folder_id"):
        return str(row["folder_id"])
    for link in row["links"]:
        query = parse_qs(urlparse(link).query)
        values = query.get("fId")
        if values and values[0]:
            return values[0]
    return None


def parse_strategy_list_html(html: str) -> dict[str, Any]:
    parser = _StrategyListParser()
    parser.feed(html)
    items: list[dict[str, Any]] = []
    folders: list[dict[str, Any]] = []
    for row in parser.rows:
        cells = list(row["cells"])
        strategy_id = _strategy_id_from_links(row["links"])
        if not strategy_id:
            folder_id = _folder_id_from_row(row)
            if folder_id:
                folders.append({"id": folder_id, "name": cells[1] if len(cells) > 1 else ""})
            continue
        item: dict[str, Any] = {
            "id": strategy_id,
            "internal_id": row["internal_id"],
            "name": cells[1] if len(cells) > 1 else "",
            "type": cells[2] if len(cells) > 2 else "",
            "created_at": "",
            "updated_at": cells[3] if len(cells) > 3 else "",
        }
        if len(cells) > 4 and cells[4] != "":
            item["run_count"] = _parse_int(cells[4])
        if len(cells) > 5 and cells[5] != "":
            item["backtest_count"] = _parse_int(cells[5])
        items.append(item)
    payload: dict[str, Any] = {"items": items}
    if folders:
        payload["folders"] = folders
    return payload


def _parse_int(value: str) -> int | str:
    try:
        return int(value)
    except ValueError:
        return value


def _listing_max_page(html: str) -> int:
    pages = [1]
    for href in re.findall(r"""href=["']([^"']+)["']""", html):
        parsed = urlparse(unescape(href))
        if parsed.path != "/algorithm/index/list":
            continue
        values = parse_qs(parsed.query).get("page")
        if not values:
            continue
        try:
            pages.append(int(values[0]))
        except ValueError:
            continue
    return max(pages)


def _listing_params(*, folder_id: str | None = None, page: int | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if folder_id:
        params["fId"] = folder_id
    if page and page > 1:
        params["page"] = page
    return params


def _list_strategy_pages(client: ApiClient, *, folder_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    html = client.get_text("/algorithm/index/list", params=_listing_params(folder_id=folder_id))
    first_payload = parse_strategy_list_html(html)
    items = list(first_payload["items"])
    folders = list(first_payload.get("folders", []))
    for page in range(2, _listing_max_page(html) + 1):
        page_html = client.get_text("/algorithm/index/list", params=_listing_params(folder_id=folder_id, page=page))
        payload = parse_strategy_list_html(page_html)
        items.extend(payload["items"])
        folders.extend(payload.get("folders", []))
    return {"items": items, "folders": folders}


def list_strategies(client: ApiClient, *, sort: str = "updated", limit: int = 50, all_items: bool = False) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    folders: list[dict[str, Any]] = []
    seen_items: set[str] = set()
    seen_folders: set[str] = set()
    pending_folder_ids: list[str | None] = [None]
    while pending_folder_ids:
        folder_id = pending_folder_ids.pop(0)
        if folder_id is not None:
            if folder_id in seen_folders:
                continue
            seen_folders.add(folder_id)
        payload = _list_strategy_pages(client, folder_id=folder_id)
        for item in payload["items"]:
            item_id = str(item.get("id", ""))
            if item_id in seen_items:
                continue
            seen_items.add(item_id)
            if folder_id:
                item["folder_id"] = folder_id
            items.append(item)
        for folder in payload["folders"]:
            folder_id_value = str(folder.get("id", ""))
            if not folder_id_value or folder_id_value in seen_folders:
                continue
            folders.append(folder)
            pending_folder_ids.append(folder_id_value)
    if sort == "name":
        items.sort(key=lambda item: str(item.get("name", "")))
    elif sort == "updated":
        items.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
    if not all_items:
        items = items[:limit]
    return {"items": items}


def parse_strategy_edit_html(html: str, *, requested_id: str) -> dict[str, Any]:
    parser = _FormParser()
    parser.feed(html)
    save_id = parser.fields.get("algorithm[algorithmId]") or parser.ids.get("algorithmId") or requested_id
    return {
        "id": requested_id,
        "save_id": save_id,
        "backtest_id": parser.ids.get("backtestId", ""),
        "name": parser.fields.get("algorithm[name]", ""),
        "type": "Code",
        "created_at": "",
        "updated_at": "",
        "code": parser.fields.get("algorithm[code]", ""),
        "_form": parser.fields,
    }


def get_strategy(client: ApiClient, strategy_id: str, *, include_code: bool = False) -> dict[str, Any]:
    html = client.get_text("/algorithm/index/edit", params={"algorithmId": strategy_id})
    payload = parse_strategy_edit_html(html, requested_id=strategy_id)
    payload.pop("_form", None)
    if not include_code:
        payload.pop("code", None)
    return payload


def create_strategy(client: ApiClient, *, name: str, code: str | None, strategy_type: str) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if code is not None:
        payload["code"] = code
    data = client.post("/algorithm/index/new", data=payload, headers={"Referer": f"{client.api_base}/algorithm/index/list"})
    strategy_id = _extract_strategy_id(data)
    if not strategy_id:
        items = list_strategies(client, sort="updated", limit=10)["items"]
        strategy_id = str(items[0]["id"]) if items else ""
    if name and strategy_id:
        update_strategy(client, strategy_id, name=name, code=code)
    listed = _find_strategy_by_name(client, name) if name else None
    if listed:
        strategy_id = str(listed["id"])
    return {"id": strategy_id, "name": name, "type": strategy_type}


def update_strategy(client: ApiClient, strategy_id: str, *, name: str | None = None, code: str | None = None) -> dict[str, Any]:
    html = client.get_text("/algorithm/index/edit", params={"algorithmId": strategy_id})
    detail = parse_strategy_edit_html(html, requested_id=strategy_id)
    payload: dict[str, Any] = dict(detail["_form"])
    payload["algorithm[algorithmId]"] = str(detail["save_id"])
    if name is not None:
        payload["algorithm[name]"] = name
    if code is not None:
        payload["algorithm[code]"] = base64.b64encode(code.encode("utf-8")).decode("ascii")
        payload["encrType"] = "base64"
    data = client.post(
        "/algorithm/index/save",
        data=payload,
        headers={"Referer": f"{client.api_base}/algorithm/index/edit?algorithmId={strategy_id}"},
    )
    saved_id = _extract_strategy_id(data) or str(detail["save_id"])
    listed = _find_strategy_by_name(client, str(payload.get("algorithm[name]", "")))
    ok = isinstance(data, dict) and (data.get("status") in (0, "0") or data.get("code") in ("00000", 0))
    return {
        "success": ok,
        "id": str(listed["id"]) if listed else strategy_id,
        "save_id": saved_id,
        "name": payload.get("algorithm[name]", ""),
    }


# 列表页里的 CSRF token：window.tokenData = {name:"token", value:"<64 位 hex>"}
_CSRF_TOKEN_RE = re.compile(
    r"window\.tokenData\s*=\s*\{[^}]*?value\s*:\s*[\"']([0-9a-fA-F]+)[\"']"
)


def fetch_csrf_token(client: ApiClient) -> str:
    """从策略列表页提取写操作所需的 CSRF token（window.tokenData）。"""
    html = client.get_text("/algorithm/index/list")
    match = _CSRF_TOKEN_RE.search(html or "")
    return match.group(1) if match else ""


def _response_ok(data: Any) -> bool:
    """聚宽接口成功判定：status 为 0/"0" 或 code 为 00000/0。"""
    if not isinstance(data, dict):
        return False
    return str(data.get("status")) == "0" or str(data.get("code")) == "00000"


def delete_strategy(client: ApiClient, strategy_id: str) -> dict[str, Any]:
    """删除策略（支持逗号分隔的多个 ID）

    聚宽前端真实请求（2026-11 抓包）：
        POST /algorithm/index/del?ajax=1
        body: token=<window.tokenData.value>&algorithmId=<行上的 _algorithmId>&ajax=1
        headers: X-Requested-With: XMLHttpRequest, Accept: application/json...
    缺 token 时接口返回 {"status":"2","code":"20000","msg":"系统繁忙，请稍后重试"}，
    所以必须带上 token，并且把 ok 交给调用方判断，不能无条件报成功。

    Args:
        strategy_id: 单个 ID（行上的 _algorithmId）或逗号分隔的多个 ID
    """
    ids = [i.strip() for i in strategy_id.split(",") if i.strip()]
    token = fetch_csrf_token(client)
    if not token:
        return {
            "ok": False,
            "ids": ids,
            "response": {"msg": "未获取到列表页 CSRF token，删除请求会被拒绝"},
        }

    data = client.post(
        "/algorithm/index/del?ajax=1",
        data={"token": token, "algorithmId": strategy_id, "ajax": "1"},
        headers={
            "Referer": f"{client.api_base}/algorithm/index/list",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        },
    )
    return {"ok": _response_ok(data), "ids": ids, "response": data or {}}


def _extract_strategy_id(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    inner = data.get("data")
    if isinstance(inner, dict):
        for key in ("algorithmId", "id"):
            if inner.get(key):
                return str(inner[key])
    for key in ("algorithmId", "id"):
        if data.get(key):
            return str(data[key])
    return None


def _find_strategy_by_name(client: ApiClient, name: str) -> dict[str, Any] | None:
    if not name:
        return None
    items = list_strategies(client, sort="updated", all_items=True)["items"]
    for item in items:
        if item.get("name") == name:
            return item
    return None
