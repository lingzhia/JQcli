"""ScoreTaskResult 数据模型单元测试

修复前：checkin_score / reading_score 字段在 browser_transport.run_score_task
里被硬编码为 0，从未被正确计算。

修复后：用一个 gain_score 字段表示"本次获得积分"（= total_after - total_before），
旧的 checkin_score / reading_score 字段被移除（它们永远是 0，没有信息量）。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.models import ScoreTaskResult, dict_to_score_task_result


def test_gain_score_field_default():
    """ScoreTaskResult 必须有 gain_score 字段，默认 0"""
    result = ScoreTaskResult()
    assert hasattr(result, "gain_score")
    assert result.gain_score == 0


def test_gain_score_accepts_positive_value():
    """gain_score 应能正确接收正数（本次获得积分）"""
    result = ScoreTaskResult(
        checkin_done=True,
        reading_done=True,
        gain_score=3,
        total_score=26,
    )
    assert result.gain_score == 3
    assert result.total_score == 26


def test_to_dict_contains_gain_score():
    """to_dict 必须包含 gain_score 字段"""
    result = ScoreTaskResult(gain_score=2, total_score=27)
    d = result.to_dict()
    assert "gain_score" in d
    assert d["gain_score"] == 2
    assert d["total_score"] == 27


def test_to_dict_drops_old_zero_fields():
    """修复后不再有 checkin_score / reading_score 字段（它们永远是 0）"""
    result = ScoreTaskResult(gain_score=1, total_score=27)
    d = result.to_dict()
    assert "checkin_score" not in d
    assert "reading_score" not in d


def test_dict_to_score_task_result_round_trip():
    """dict → ScoreTaskResult 往返一致：gain_score 必须被正确还原"""
    src = {"checkin_done": True, "reading_done": False, "gain_score": 5, "total_score": 30}
    result = dict_to_score_task_result(src)
    assert result.checkin_done is True
    assert result.reading_done is False
    assert result.gain_score == 5
    assert result.total_score == 30


def test_dict_to_score_task_result_handles_missing_gain_score():
    """旧调用方没传 gain_score 时应当默认 0，不能 KeyError"""
    src = {"checkin_done": True, "reading_done": True, "total_score": 10}
    result = dict_to_score_task_result(src)
    assert result.gain_score == 0
    assert result.total_score == 10
