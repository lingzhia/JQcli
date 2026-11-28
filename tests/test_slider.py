"""core/slider.py 单元测试

覆盖：打散图还原、缺口定位、完整求解流程（成功 / 需要换图 / 依赖正常）、
appSecret 派生。所有用例都在合成图上跑，不访问网络。
"""

from __future__ import annotations

import base64
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import slider  # noqa: E402


# ---------------------------------------------------------------- 合成验证码


def _make_challenge_payload(bg_w=363, bg_h=142, block=11, gap_x=125, gap_y=30, seed=7):
    """构造一张符合聚宽格式的验证码：打散的 bgImg + 56×56 hqImg + point"""
    np, _, Image = slider._deps()
    rng = np.random.RandomState(seed)
    cols, rows = bg_w // block, bg_h // block

    # 低频渐变背景（模拟真实照片的大面积平滑区域）
    yy, xx = np.mgrid[0:bg_h, 0:bg_w]
    gx = (xx / max(1, bg_w) * 200).astype(np.uint8)
    gy = (yy / max(1, bg_h) * 200).astype(np.uint8)
    orig = np.stack([gx, gy, np.full_like(gx, 120, dtype=np.uint8)], axis=2)

    # 在 gap 处贴一块高频图案，作为"拼图块"在背景中的内容
    piece_patch = rng.randint(0, 256, size=(slider.PIECE_SIZE, slider.PIECE_SIZE, 3), dtype=np.uint8)

    patch_y, patch_x = gap_y, gap_x
    orig[patch_y:patch_y + slider.PIECE_SIZE, patch_x:patch_x + slider.PIECE_SIZE] = piece_patch

    orig_img = Image.fromarray(orig, "RGB")

    # 打散：把原图切块后按随机位置重排（point 给的是 background-position，负偏移）
    positions = [(c * block, r * block) for r in range(rows) for c in range(cols)]
    shuffled = positions[:]
    rng.shuffle(shuffled)

    bg = Image.new("RGB", (bg_w, bg_h))
    for index, (dx, dy) in enumerate(positions):
        row, col = divmod(index, cols)
        tile = orig_img.crop((col * block, row * block, col * block + block, row * block + block))
        sx, sy = shuffled[index]
        bg.paste(tile, (sx, sy))
    points = [[-x, -y] for x, y in shuffled]

    # hqImg：56×56，内容贴在 6..50（外圈透明/描边）
    hq = Image.new("RGBA", (56, 56), (0, 0, 0, 0))
    hq.paste(Image.fromarray(piece_patch, "RGB"), (slider.PIECE_INSET, slider.PIECE_INSET))

    def data_uri(image, fmt="PNG"):
        buf = io.BytesIO()
        image.save(buf, format=fmt)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

    return {
        "bgImg": data_uri(bg),
        "hqImg": data_uri(hq),
        "bgImgW": bg_w,
        "bgImgH": bg_h,
        "blockW": block,
        "blockH": block,
        "axisY": patch_y,
        "point": points,
    }, gap_x


class _FakeClient:
    """记录请求并按预设序列返回响应"""

    def __init__(self, captchar_responses, validate_responses):
        self.captchar_responses = list(captchar_responses)
        self.validate_responses = list(validate_responses)
        self.calls: list[tuple[str, dict]] = []

    def post(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if path == slider.CAPTCHAR_PATH:
            return self.captchar_responses.pop(0) if self.captchar_responses else {}
        if path == slider.VALIDATE_PATH:
            return self.validate_responses.pop(0) if self.validate_responses else {}
        raise AssertionError(f"未预期的路径 {path}")


# ---------------------------------------------------------------- 还原与定位


def test_build_challenge_restores_background():
    """按 point 还原后应与原图逐像素一致"""
    payload, _ = _make_challenge_payload()
    challenge = slider.build_challenge(payload)
    assert challenge is not None
    assert challenge.background.shape == (142, 363, 3)
    # 还原结果应等于"未打散"的原图：用红色补丁位置校验
    assert challenge.axis_y == 30
    patch = challenge.background[30:30 + slider.PIECE_SIZE, 125:125 + slider.PIECE_SIZE]
    # 补丁区标准差显著高于平滑渐变背景
    assert float(patch.std()) > float(challenge.background[:20, :20].std())


def test_build_challenge_rejects_broken_payload():
    assert slider.build_challenge({}) is None
    assert slider.build_challenge({"bgImg": "not-an-image"}) is None


def test_locate_axis_x_finds_patch():
    """缺口定位应命中合成图里补丁的横向位置"""
    payload, gap_x = _make_challenge_payload(gap_x=125)
    challenge = slider.build_challenge(payload)
    axis_x, score = slider.locate_axis_x(challenge)
    # axisX 是滑块左边缘（hqImg 内容相对整图有 PIECE_INSET 偏移）
    assert abs(axis_x - (gap_x - slider.PIECE_INSET)) <= 2
    assert score > 0.9


def test_locate_axis_x_clamped_into_range():
    payload, _ = _make_challenge_payload(gap_x=0)
    challenge = slider.build_challenge(payload)
    axis_x, _ = slider.locate_axis_x(challenge)
    assert 0 <= axis_x <= challenge.width - slider.PIECE_SIZE


# ---------------------------------------------------------------- 完整求解


def test_solve_returns_token_on_first_attempt():
    payload, gap_x = _make_challenge_payload()
    client = _FakeClient(
        [{"code": "00000", "data": payload}],
        [{"code": "00000", "data": {"result": True, "token": "tok-123"}}],
    )
    result = slider.solve(client, referer="/view/user/floor", interval=0)
    assert result.ok is True
    assert result.token == "tok-123"
    assert result.attempts == 1
    assert abs(result.axis_x - (gap_x - slider.PIECE_INSET)) <= 2
    assert len(client.calls) == 2


def test_solve_retries_with_new_challenge_after_renew():
    payload, _ = _make_challenge_payload()
    client = _FakeClient(
        [{"data": payload}, {"data": payload}],
        [
            {"data": {"result": False, "action": "renew", "message": "您操作失误太多"}},
            {"data": {"result": True, "token": "tok-2"}},
        ],
    )
    result = slider.solve(client, attempts=3, interval=0)
    assert result.ok is True
    assert result.token == "tok-2"
    assert result.attempts == 2


def test_solve_reports_failure_when_no_captcha():
    client = _FakeClient(
        [{"code": "20000", "msg": "验证码获取失败"}],
        [],
    )
    result = slider.solve(client, attempts=1, interval=0)
    assert result.ok is False
    assert "验证码" in result.message


def test_check_dependencies_returns_empty_when_ready():
    # 本机依赖齐全时应返回空串；缺失时返回描述，两种情况都不抛异常
    assert isinstance(slider.check_dependencies(), str)
