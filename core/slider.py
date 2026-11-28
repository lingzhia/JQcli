"""聚宽滑块验证码求解（纯 HTTP + OpenCV，无需浏览器）

聚宽 `POST /common/verifyCode/captchar` 返回的结构：

- ``bgImg``   打散的背景图，``point`` 给出每块对应的 background-position
- ``hqImg``   56×56 的拼图块，有效内容位于 ``[6:50, 6:50]``
- ``axisY``   缺口纵向位置（前端用来定位滑动块的初始 top）
- ``blockW``/``blockH``  打散网格单元尺寸

验证走 ``POST /common/verifyCode/validate``，**只提交 axisX 一个字段**，
服务端返回 ``{"result": true, "token": "<valideCode>"}``；该 token 用于
``doLoginByText`` 的 ``valideCode`` 或 ``receiveCredits`` 的 ``valideCode``。

关键点：聚宽背景图并未把缺口挖空，而是**保留了原图内容**，
因此把 hqImg 的有效区当作模板做归一化互相关匹配即可精确定位
（实测 score 0.98+）。``axisX`` = 匹配到的左边缘 - ``PIECE_INSET``，
因为滑块块的 left 是 hqImg 整张图的左边缘，内容从第 6 像素开始。
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

CAPTCHAR_PATH = "/common/verifyCode/captchar"
VALIDATE_PATH = "/common/verifyCode/validate"

# hqImg 中有效拼图内容的左上偏移与边长（其余像素是透明/描边）
PIECE_INSET = 6
PIECE_SIZE = 44

# 归一化互相关低于该值时认为定位不可信（例如换了验证码类型）
MIN_MATCH_SCORE = 0.55


class SliderUnavailable(RuntimeError):
    """缺少 numpy / opencv-python / Pillow 等求解依赖"""


@dataclass
class SliderChallenge:
    """一次验证码挑战（已还原成完整背景 + 拼图块）"""

    background: Any  # np.ndarray (H, W, 3) uint8
    piece: Any  # np.ndarray (44, 44, 3) uint8
    axis_y: int = 0
    width: int = 0
    height: int = 0


@dataclass
class SolveResult:
    """求解结果"""

    ok: bool
    token: str = ""
    axis_x: int = 0
    score: float = 0.0
    message: str = ""
    attempts: int = 0


def _deps() -> tuple[Any, Any, Any]:
    """延迟导入重依赖，缺失时给出明确错误"""
    try:
        import cv2
        import numpy as np
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 依赖缺失属环境问题
        raise SliderUnavailable(
            f"滑块求解需要 numpy / opencv-python / Pillow: {exc}"
        ) from exc
    return np, cv2, Image


def _decode_image(raw: Any) -> Any:
    """把 data URI / base64 字符串解成 RGB 的 PIL.Image"""
    _, _, Image = _deps()
    if not isinstance(raw, str) or not raw:
        return None
    payload = raw.split(",", 1)[1] if raw.startswith("data:") else raw
    try:
        blob = base64.b64decode(payload)
    except (binascii.Error, ValueError):
        return None
    try:
        return Image.open(io.BytesIO(blob)).convert("RGB")
    except Exception:  # 损坏的图片不应让整个流程崩掉
        return None


def build_challenge(payload: dict) -> SliderChallenge | None:
    """按 ``point`` 把打散的背景图还原成完整图，并裁出拼图块"""
    np, _, _ = _deps()
    if not isinstance(payload, dict):
        return None

    bg_image = _decode_image(payload.get("bgImg"))
    piece_image = _decode_image(payload.get("hqImg"))
    if bg_image is None or piece_image is None:
        return None

    try:
        width = int(payload.get("bgImgW") or bg_image.width)
        height = int(payload.get("bgImgH") or bg_image.height)
        block_w = int(payload.get("blockW") or 0)
        block_h = int(payload.get("blockH") or 0)
        axis_y = int(payload.get("axisY") or 0)
    except (TypeError, ValueError):
        return None

    if width <= 0 or height <= 0 or block_w <= 0 or block_h <= 0:
        return None

    src = np.asarray(bg_image, dtype=np.uint8)
    src_h, src_w = int(src.shape[0]), int(src.shape[1])
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    cols = max(1, width // block_w)

    points = payload.get("point") or []
    for index, point in enumerate(points):
        try:
            pos_x, pos_y = int(point[0]), int(point[1])
        except (TypeError, ValueError, IndexError):
            continue
        # background-position 是负偏移，取反得到该块在原图中的左上角
        src_x, src_y = -pos_x, -pos_y
        src_x2, src_y2 = src_x + block_w, src_y + block_h
        if src_x < 0 or src_y < 0 or src_x2 > src_w or src_y2 > src_h:
            continue
        row, col = divmod(index, cols)
        dst_x, dst_y = col * block_w, row * block_h
        if dst_y + block_h > height or dst_x + block_w > width:
            continue
        canvas[dst_y:dst_y + block_h, dst_x:dst_x + block_w] = src[src_y:src_y2, src_x:src_x2]

    piece_arr = np.asarray(piece_image, dtype=np.uint8)
    piece = piece_arr[
        PIECE_INSET:PIECE_INSET + PIECE_SIZE,
        PIECE_INSET:PIECE_INSET + PIECE_SIZE,
        :,
    ]
    if piece.shape[0] != PIECE_SIZE or piece.shape[1] != PIECE_SIZE:
        return None

    return SliderChallenge(
        background=canvas,
        piece=piece,
        axis_y=axis_y,
        width=width,
        height=height,
    )


def locate_axis_x(challenge: SliderChallenge) -> tuple[int, float]:
    """用归一化互相关定位拼图块在背景中的位置，返回 (axisX, 匹配分数)"""
    np, cv2, _ = _deps()
    background = np.ascontiguousarray(challenge.background, dtype=np.uint8)
    piece = np.ascontiguousarray(challenge.piece, dtype=np.uint8)

    bg_gray = cv2.cvtColor(background, cv2.COLOR_RGB2GRAY)
    piece_gray = cv2.cvtColor(piece, cv2.COLOR_RGB2GRAY)
    if bg_gray.shape[0] < piece_gray.shape[0] or bg_gray.shape[1] < piece_gray.shape[1]:
        return 0, 0.0

    result = cv2.matchTemplate(bg_gray, piece_gray, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(result)

    # hqImg 的 left 是整张 56×56 的左边缘，实际内容从 PIECE_INSET 开始
    axis_x = int(max_loc[0]) - PIECE_INSET
    upper = max(0, challenge.width - PIECE_SIZE)
    axis_x = max(0, min(axis_x, upper))
    return axis_x, float(max_val)


def _post(client: Any, path: str, data: dict, *, referer: str = "") -> dict:
    """统一的 AJAX POST（axios 前端风格的头由 ApiClient 负责）"""
    headers: dict[str, str] = {}
    if referer:
        headers["Referer"] = referer
    try:
        resp = client.post(path, data=data, headers=headers, _accept_kind="axios")
    except TypeError:
        # 兼容不接受 _accept_kind 的测试替身
        resp = client.post(path, data=data, headers=headers)
    return resp if isinstance(resp, dict) else {}


def fetch_challenge(client: Any, *, referer: str = "") -> tuple[SliderChallenge | None, dict]:
    """取一张验证码，成功时返回 (challenge, 原始响应)"""
    resp = _post(client, CAPTCHAR_PATH, {}, referer=referer)
    payload = resp.get("data") or {}
    if not isinstance(payload, dict) or not payload.get("bgImg"):
        return None, resp
    return build_challenge(payload), resp


def submit_axis(client: Any, axis_x: int, *, referer: str = "") -> dict:
    """提交滑动终点，返回 validate 的原始响应"""
    return _post(client, VALIDATE_PATH, {"axisX": int(axis_x)}, referer=referer)


def solve(
    client: Any,
    *,
    referer: str = "",
    attempts: int = 3,
    interval: float = 0.8,
) -> SolveResult:
    """完整求解流程：取图 → 还原 → 定位 → 提交，返回 valideCode

    聚宽对同一张图约 3 次失败后返回 ``action="renew"`` 并暂时拒绝发图，
    因此这里默认只用 3 次预算，且每次失败后换新图重试。
    """
    last_message = "未获取到验证码"
    attempts = max(1, int(attempts))

    for attempt in range(1, attempts + 1):
        challenge, resp = fetch_challenge(client, referer=referer)
        if challenge is None:
            last_message = resp.get("msg") or "验证码获取失败"
            time.sleep(interval * 2)
            continue

        axis_x, score = locate_axis_x(challenge)
        if score < MIN_MATCH_SCORE:
            last_message = f"缺口匹配失败（score={score:.3f}）"
            logger.info("[slider] %s (attempt=%s)", last_message, attempt)
            time.sleep(interval)
            continue

        result = submit_axis(client, axis_x, referer=referer)
        data = result.get("data") or {}
        if isinstance(data, dict) and data.get("result") is True and data.get("token"):
            logger.info(
                "[slider] 验证通过 axisX=%s score=%.3f attempt=%s", axis_x, score, attempt
            )
            return SolveResult(
                ok=True,
                token=str(data["token"]),
                axis_x=axis_x,
                score=score,
                message="验证通过",
                attempts=attempt,
            )

        last_message = (
            (data.get("message") if isinstance(data, dict) else "")
            or result.get("msg")
            or "验证未通过"
        )
        logger.info(
            "[slider] 验证失败 axisX=%s score=%.3f msg=%s (attempt=%s)",
            axis_x, score, last_message, attempt,
        )
        if isinstance(data, dict) and data.get("action") == "renew":
            # 服务端判定失误过多，换图前多等一会儿
            time.sleep(max(interval * 3, 2.0))
        else:
            time.sleep(interval)

    return SolveResult(ok=False, message=last_message, attempts=attempts)


def check_dependencies() -> str:
    """返回空串表示依赖齐全，否则返回缺失说明"""
    try:
        _deps()
    except SliderUnavailable as exc:
        return str(exc)
    return ""
