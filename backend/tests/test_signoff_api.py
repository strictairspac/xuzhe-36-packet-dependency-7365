import pytest
from fastapi.testclient import TestClient

import src.main as main
import src.repositories.audit as audit_repo
import src.repositories.batches as batches_repo
import src.repositories.signoffs as signoffs_repo
import src.repositories.users as users_repo
from src.domain.fixtures import SAMPLE
from src.models import users
from src.security.tokens import issue


ENTRIES = [
    (101, "W1", 0, 55), (102, "W2", 0, 10), (103, "W3", 0, 30),
    (104, "W1", 55, 95), (105, "W2", 55, 80), (106, "W1", 95, 100),
]
SKEWS = {"W1": (0, 0), "W2": (0, 0), "W3": (0, 0)}


def signoff_body(order_no, report_no, input_id, entries=ENTRIES, skews=SKEWS):
    return {
        "order_no": order_no,
        "report_no": report_no,
        "input_id": input_id,
        "report": {
            "clock_skew_ms": {
                workstation: {"min_ms": low, "max_ms": high}
                for workstation, (low, high) in skews.items()
            },
            "entries": [
                {"sequence_number": sequence, "workstation": workstation,
                 "start_ms": start, "submit_ms": submit}
                for sequence, workstation, start, submit in entries
            ],
        },
    }


def auth(role):
    return {"Authorization": f"Bearer {issue(f'{role}@demo.local')}"}


@pytest.fixture()
def client(db_engine, monkeypatch):
    for module in (main, batches_repo, users_repo, signoffs_repo, audit_repo):
        monkeypatch.setattr(module, "engine", db_engine)
    with db_engine.begin() as connection:
        for role in ("viewer", "operator", "admin"):
            connection.execute(users.insert().values(
                email=f"{role}@demo.local", role=role, password_hash="x",
            ))
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture()
def batch_id(client):
    reply = client.post(
        "/api/batches", json={"label": "交班验证", "data": SAMPLE}, headers=auth("operator"),
    )
    assert reply.status_code == 201
    return reply.json()["id"]


def test_signoff_flow(client, batch_id):
    body = signoff_body("SHIFT-1", "REPLICA-1", batch_id)
    reply = client.post("/api/signoffs", json=body, headers=auth("operator"))
    assert reply.status_code == 201
    outcome = reply.json()
    assert outcome["signed"] and outcome["receipt_no"]
    assert outcome["reasons"] == []

    replay = client.post("/api/signoffs", json=body, headers=auth("operator"))
    assert replay.status_code == 200
    assert replay.json() == outcome

    conflict = client.post(
        "/api/signoffs",
        json=signoff_body("SHIFT-1", "REPLICA-1", batch_id, entries=ENTRIES[:-1]),
        headers=auth("operator"),
    )
    assert conflict.status_code == 409

    second = client.post(
        "/api/signoffs", json=signoff_body("SHIFT-1", "REPLICA-2", batch_id),
        headers=auth("operator"),
    )
    assert second.status_code == 201
    assert not second.json()["signed"]
    assert second.json()["reasons"][0]["kind"] == "already_signed"

    order = client.get("/api/signoffs/SHIFT-1", headers=auth("viewer")).json()
    assert order["signed"]["report_no"] == "REPLICA-1"
    assert order["signed"]["receipt_no"] == outcome["receipt_no"]
    assert order["signed"]["report"] == body["report"]
    assert [row["report_no"] for row in order["unsigned"]] == ["REPLICA-2"]
    assert order["unsigned"][0]["reasons"][0]["kind"] == "already_signed"


def test_unsigned_report_reasons_read_back(client, batch_id):
    body = signoff_body("SHIFT-2", "REPLICA-1", batch_id, entries=ENTRIES[:-1])
    reply = client.post("/api/signoffs", json=body, headers=auth("operator"))
    assert reply.status_code == 201
    outcome = reply.json()
    assert not outcome["signed"]
    assert [reason["kind"] for reason in outcome["reasons"]] == ["missing_report"]

    order = client.get("/api/signoffs/SHIFT-2", headers=auth("viewer")).json()
    assert order["signed"] is None
    assert order["unsigned"][0]["reasons"] == outcome["reasons"]


def test_skew_breaks_signing(client, batch_id):
    skews = {"W1": (-3, 3), "W2": (-2, 4), "W3": (0, 5)}
    reply = client.post(
        "/api/signoffs", json=signoff_body("SHIFT-3", "REPLICA-1", batch_id, skews=skews),
        headers=auth("operator"),
    )
    assert [reason["kind"] for reason in reply.json()["reasons"]] == ["dependency"]


def test_unknown_order_and_input(client, batch_id):
    assert client.get("/api/signoffs/SHIFT-9", headers=auth("viewer")).status_code == 404
    body = signoff_body("SHIFT-4", "REPLICA-1", "00000000-0000-0000-0000-000000000000")
    assert client.post("/api/signoffs", json=body, headers=auth("operator")).status_code == 404


def test_access_rules(client, batch_id):
    body = signoff_body("SHIFT-5", "REPLICA-1", batch_id)
    assert client.post("/api/signoffs", json=body).status_code == 401
    assert client.post("/api/signoffs", json=body, headers=auth("viewer")).status_code == 403
    assert client.get("/api/signoffs/SHIFT-5").status_code == 401


def test_skew_must_match_entry_workstations(client, batch_id):
    body = signoff_body("SHIFT-6", "REPLICA-1", batch_id, skews={"W1": (0, 0)})
    assert client.post("/api/signoffs", json=body, headers=auth("operator")).status_code == 422
