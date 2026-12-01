import pytest

from src.domain.fixtures import SAMPLE
from src.domain.inputs import Payload
from src.domain.signoff import ReplicaReport, verify


SCHEDULE = Payload.model_validate(SAMPLE)

PLANNED = [
    (101, "W1", 0, 55), (102, "W2", 0, 10), (103, "W3", 0, 30),
    (104, "W1", 55, 95), (105, "W2", 55, 80), (106, "W1", 95, 100),
]
ZERO = {"W1": (0, 0), "W2": (0, 0), "W3": (0, 0)}


def make_report(entries, skews):
    return ReplicaReport.model_validate({
        "clock_skew_ms": {
            workstation: {"min_ms": low, "max_ms": high}
            for workstation, (low, high) in skews.items()
        },
        "entries": [
            {"sequence_number": sequence, "workstation": workstation,
             "start_ms": start, "submit_ms": submit}
            for sequence, workstation, start, submit in entries
        ],
    })


def kinds(reasons):
    return [reason["kind"] for reason in reasons]


def adjust(entries, sequence, start=None, submit=None, workstation=None):
    return [
        (s, workstation if s == sequence and workstation else w,
         start if s == sequence and start is not None else a,
         submit if s == sequence and submit is not None else b)
        for s, w, a, b in entries
    ]


def test_planned_report_signs():
    assert verify(SCHEDULE, make_report(PLANNED, ZERO)) == []


def test_report_signs_under_shared_deviations():
    entries = adjust(PLANNED, 105, start=62, submit=87)
    entries = adjust(entries, 106, start=101, submit=106)
    skews = {"W1": (-3, 3), "W2": (-2, 4), "W3": (0, 5)}
    assert verify(SCHEDULE, make_report(entries, skews)) == []


def test_deviation_corner_breaks_dependency():
    skews = {"W1": (-3, 3), "W2": (-2, 4), "W3": (0, 5)}
    reasons = verify(SCHEDULE, make_report(PLANNED, skews))
    assert kinds(reasons) == ["dependency"]
    assert reasons[0]["predecessor"] == 101
    assert reasons[0]["successor"] == 105


def test_missing_report_blocks_signing():
    entries = [row for row in PLANNED if row[0] != 106]
    reasons = verify(SCHEDULE, make_report(entries, ZERO))
    assert kinds(reasons) == ["missing_report"]
    assert reasons[0]["sequences"] == [106]


def test_duplicate_report_is_crossed_order():
    reasons = verify(SCHEDULE, make_report([*PLANNED, (101, "W1", 200, 250)], ZERO))
    assert kinds(reasons) == ["crossed_order"]
    assert reasons[0]["sequences"] == [101]


def test_stray_sequence_is_crossed_order():
    entries = [row for row in PLANNED if row[0] != 106]
    reasons = verify(SCHEDULE, make_report([*entries, (107, "W1", 95, 100)], ZERO))
    assert kinds(reasons) == ["missing_report", "crossed_order"]
    assert reasons[0]["sequences"] == [106]
    assert reasons[1]["sequences"] == [107]


def test_prefix_dependency_violation():
    reasons = verify(SCHEDULE, make_report(adjust(PLANNED, 105, start=50, submit=75), ZERO))
    assert kinds(reasons) == ["dependency"]
    assert reasons[0]["predecessor"] == 101
    assert reasons[0]["successor"] == 105


def test_extra_wait_dependency_violation():
    entries = adjust(PLANNED, 104, start=5, submit=45, workstation="W4")
    reasons = verify(SCHEDULE, make_report(entries, {**ZERO, "W4": (0, 0)}))
    assert kinds(reasons) == ["dependency"]
    assert reasons[0]["predecessor"] == 102
    assert reasons[0]["successor"] == 104
    assert reasons[0]["account"] == "KILN-7"


def test_occupancy_overlap():
    reasons = verify(SCHEDULE, make_report(adjust(PLANNED, 104, start=50, submit=90), ZERO))
    assert kinds(reasons) == ["occupancy"]
    assert reasons[0]["workstation"] == "W1"
    assert reasons[0]["sequences"] == [101, 104]


def test_inverted_interval_is_occupancy_violation():
    reasons = verify(SCHEDULE, make_report(adjust(PLANNED, 101, start=60), ZERO))
    assert "occupancy" in kinds(reasons)
    assert any(
        reason["sequences"] == [101] for reason in reasons if reason["kind"] == "occupancy"
    )


def test_deadline_violation():
    reasons = verify(SCHEDULE, make_report(adjust(PLANNED, 106, submit=115), ZERO))
    assert kinds(reasons) == ["deadline"]
    assert reasons[0]["sequence"] == 106
    assert reasons[0]["worst_submit_ms"] == 115
    assert reasons[0]["window_ms"] == SCHEDULE.window_ms


def test_shared_deviation_cancels_on_same_workstation():
    schedule = Payload.model_validate({
        "replay_ticket": "T-1", "baseline_sequence": 0, "workers": 1,
        "preserve_commit_order": False, "window_ms": 1000,
        "transactions": [
            {"sequence_number": 1, "last_committed": 0, "apply_ms": 100, "kiln_accounts": ["KILN-1"]},
            {"sequence_number": 2, "last_committed": 1, "apply_ms": 100, "kiln_accounts": ["KILN-2"]},
        ],
    })
    same_line = make_report([(1, "W1", 0, 100), (2, "W1", 100, 200)], {"W1": (-500, 500)})
    assert verify(schedule, same_line) == []
    split_line = make_report(
        [(1, "W1", 0, 100), (2, "W2", 100, 200)], {"W1": (-500, 500), "W2": (0, 0)},
    )
    assert kinds(verify(schedule, split_line)) == ["dependency"]


def test_skew_must_cover_used_workstations():
    with pytest.raises(ValueError):
        make_report(PLANNED, {"W1": (0, 0)})


def test_skew_window_must_be_ordered():
    with pytest.raises(ValueError):
        make_report(PLANNED, {"W1": (5, -5), "W2": (0, 0), "W3": (0, 0)})
