import threading

import pytest
from sqlalchemy import func, select

import src.repositories.signoffs as signoffs
from src.domain.fixtures import SAMPLE
from src.domain.inputs import Payload
from src.models import inputs, signoff_receipts, signoff_reports, users
from src.repositories.signoffs import SubmissionConflict


VALID_REPORT = {
    "clock_skew_ms": {
        "W1": {"min_ms": 0, "max_ms": 0},
        "W2": {"min_ms": 0, "max_ms": 0},
        "W3": {"min_ms": 0, "max_ms": 0},
    },
    "entries": [
        {"sequence_number": 101, "workstation": "W1", "start_ms": 0, "submit_ms": 55},
        {"sequence_number": 102, "workstation": "W2", "start_ms": 0, "submit_ms": 10},
        {"sequence_number": 103, "workstation": "W3", "start_ms": 0, "submit_ms": 30},
        {"sequence_number": 104, "workstation": "W1", "start_ms": 55, "submit_ms": 95},
        {"sequence_number": 105, "workstation": "W2", "start_ms": 55, "submit_ms": 80},
        {"sequence_number": 106, "workstation": "W1", "start_ms": 95, "submit_ms": 100},
    ],
}
MISSING_REASON = [{"kind": "missing_report", "message": "missing", "sequences": [106]}]


@pytest.fixture()
def repo(db_engine, monkeypatch):
    monkeypatch.setattr(signoffs, "engine", db_engine)
    with db_engine.begin() as connection:
        connection.execute(users.insert().values(
            email="operator@demo.local", role="operator", password_hash="x",
        ))
        connection.execute(inputs.insert().values(
            id="batch-1", label="交班验证", owner="operator@demo.local", checksum="c",
            payload=Payload.model_validate(SAMPLE).model_dump(mode="json"),
            is_demo=False, created_at_ms=1,
        ))
    return signoffs


def submit(repo, order="ORDER-1", report_no="REPLICA-1", input_id="batch-1", reasons=()):
    return repo.submit_report(
        order, report_no, input_id, "operator@demo.local", VALID_REPORT, list(reasons),
    )


def counts(db_engine):
    with db_engine.connect() as connection:
        reports = connection.scalar(select(func.count()).select_from(signoff_reports))
        receipts = connection.scalar(select(func.count()).select_from(signoff_receipts))
    return reports, receipts


def test_sign_and_idempotent_replay(repo, db_engine):
    outcome, created = submit(repo)
    assert created and outcome["signed"] and outcome["receipt_no"]
    again, created = submit(repo)
    assert not created
    assert again == outcome
    assert counts(db_engine) == (1, 1)


def test_conflicting_replay_rejected(repo):
    submit(repo)
    changed = {**VALID_REPORT, "entries": VALID_REPORT["entries"][:-1]}
    with pytest.raises(SubmissionConflict):
        repo.submit_report("ORDER-1", "REPLICA-1", "batch-1", "operator@demo.local", changed, [])


def test_second_valid_report_stays_unsigned(repo, db_engine):
    submit(repo)
    outcome, created = submit(repo, report_no="REPLICA-2")
    assert created and not outcome["signed"] and outcome["receipt_no"] is None
    assert outcome["reasons"][0]["kind"] == "already_signed"
    assert outcome["reasons"][0]["report_no"] == "REPLICA-1"
    assert counts(db_engine) == (2, 1)


def test_unsigned_report_keeps_reasons(repo, db_engine):
    outcome, created = submit(repo, reasons=MISSING_REASON)
    assert created and not outcome["signed"]
    assert outcome["reasons"] == MISSING_REASON
    assert counts(db_engine) == (1, 0)


def test_order_binds_to_one_input(repo):
    submit(repo)
    with pytest.raises(SubmissionConflict):
        submit(repo, report_no="REPLICA-2", input_id="batch-2")


def test_read_order_returns_signed_and_unsigned_reasons(repo):
    submit(repo)
    submit(repo, report_no="REPLICA-2")
    submit(repo, order="ORDER-2", reasons=MISSING_REASON)
    order = repo.read_order("ORDER-1")
    assert order["order_no"] == "ORDER-1"
    assert order["signed"]["report_no"] == "REPLICA-1"
    assert order["signed"]["receipt_no"]
    assert order["signed"]["report"] == VALID_REPORT
    assert [row["report_no"] for row in order["unsigned"]] == ["REPLICA-2"]
    assert order["unsigned"][0]["reasons"][0]["kind"] == "already_signed"
    other = repo.read_order("ORDER-2")
    assert other["signed"] is None
    assert other["unsigned"][0]["reasons"] == MISSING_REASON
    assert repo.read_order("ORDER-9") is None


def test_concurrent_reports_sign_exactly_once(repo, db_engine):
    barrier = threading.Barrier(2)
    outcomes = []

    def work(report_no):
        barrier.wait()
        outcomes.append(submit(repo, order="ORDER-C", report_no=report_no)[0])

    threads = [threading.Thread(target=work, args=(f"REPLICA-{index}",)) for index in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(1 for outcome in outcomes if outcome["signed"]) == 1
    order = repo.read_order("ORDER-C")
    assert order["signed"] is not None
    assert len(order["unsigned"]) == 1
    assert order["unsigned"][0]["reasons"][0]["kind"] == "already_signed"
    assert counts(db_engine) == (2, 1)
