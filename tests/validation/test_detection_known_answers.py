"""Known-answer checks for detection scoring (detection.score_detection).

A hand-built SPCRunResult with a hand-counted alarm pattern, so the expected
event_detected / detection_delay / pre_fault_false_alarms / post_fault_alarms
are fixed numbers, independent of the simulator (data dictionary section 7, ADR 0002).
"""

from datetime import datetime, timedelta

import pandas as pd
import pytest

from fabtwin.analysis import SPCRunResult
from fabtwin.config import FaultEvent
from fabtwin.detection import score_detection
from fabtwin.spc.phase import ChartPoint, FrozenLimits

BASE = datetime(2026, 1, 1)


def _result(flags: list[bool]) -> SPCRunResult:
    # Phase I: hours -3..-1 (all before onset); Phase II: hours 0..9
    ts = [BASE + timedelta(hours=i) for i in range(len(flags))]
    return SPCRunResult(
        method="TEST",
        limits=FrozenLimits(0.0, 1.0, -1.0, "TEST", {}),
        phase_i=pd.DataFrame({"timestamp": [BASE - timedelta(hours=h) for h in (3, 2, 1)]}),
        phase_ii=pd.DataFrame({"lot_id": [f"L{i}" for i in range(len(flags))], "timestamp": ts}),
        points=[ChartPoint(i, 0.0, f) for i, f in enumerate(flags)],
        tool_id="TOOL-01",
        chamber_id="CH-A",
        metrics=("etch_depth",),
    )


def _fault(onset_h: int, duration_h: float | None) -> FaultEvent:
    return FaultEvent(
        event_id="E1",
        fault_type="step_mean_shift",
        onset=BASE + timedelta(hours=onset_h),
        duration_s=None if duration_h is None else duration_h * 3600,
        tool_id="TOOL-01",
        chamber_id="CH-A",
        metric="etch_depth",
        magnitude=1.0,
    )


def test_known_alarm_pattern_scores():
    # alarms at hours 1 and 2 (before onset=4), 5 and 6 (active), 9 (after fault ends at hour 7)
    flags = [False, True, True, False, False, True, True, False, False, True]
    score = score_detection(_result(flags), _fault(onset_h=4, duration_h=3))
    assert score.event_detected is True
    assert score.missed_event is False
    assert score.first_alarm_timestamp == BASE + timedelta(hours=5)
    assert score.detection_delay == timedelta(hours=1)
    assert score.pre_fault_false_alarms == 2
    assert score.post_fault_alarms == 1


def test_known_missed_event():
    flags = [False, True, False, False, False, False, False, False, True, False]
    score = score_detection(_result(flags), _fault(onset_h=4, duration_h=3))
    assert score.event_detected is False
    assert score.missed_event is True
    assert score.detection_delay is None
    assert score.pre_fault_false_alarms == 1
    assert score.post_fault_alarms == 1  # hour 8 is after the fault ended


def test_alarm_exactly_at_onset_has_zero_delay():
    flags = [False] * 4 + [True] + [False] * 5
    score = score_detection(_result(flags), _fault(onset_h=4, duration_h=None))
    assert score.detection_delay == timedelta(0)
    assert score.pre_fault_false_alarms == 0
    assert score.post_fault_alarms == 0


def test_fault_active_in_phase_i_is_refused():
    with pytest.raises(ValueError, match="Phase I"):
        score_detection(_result([False] * 10), _fault(onset_h=-5, duration_h=None))
