from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants import Action
from src.database import engine
from src.encoding import checksum, new_id, now_ms
from src.models import signoff_receipts, signoff_reports
from src.repositories.audit import record


class SubmissionConflict(Exception):
    """A report key was reused with different content, or the order is bound elsewhere."""


def _outcome(row: dict) -> dict:
    return {
        "order_no": row["order_no"], "report_no": row["report_no"], "input_id": row["input_id"],
        "signed": row["signed"], "receipt_no": row["receipt_no"], "reasons": row["reasons"],
        "created_at_ms": row["created_at_ms"],
    }


def find_report(order_no: str, report_no: str):
    query = select(signoff_reports).where(
        signoff_reports.c.order_no == order_no, signoff_reports.c.report_no == report_no,
    )
    with engine.connect() as connection:
        row = connection.execute(query).mappings().first()
        return dict(row) if row else None


def _signed_report_no(order_no: str):
    query = (
        select(signoff_reports.c.report_no)
        .select_from(signoff_receipts.join(
            signoff_reports, signoff_receipts.c.report_id == signoff_reports.c.id,
        ))
        .where(signoff_receipts.c.order_no == order_no)
    )
    with engine.connect() as connection:
        return connection.execute(query).scalar_one_or_none()


def _order_input(order_no: str):
    query = select(signoff_reports.c.input_id).where(signoff_reports.c.order_no == order_no).limit(1)
    with engine.connect() as connection:
        return connection.execute(query).scalar_one_or_none()


def _replay(stored: dict, fingerprint: str):
    if stored["checksum"] != fingerprint:
        raise SubmissionConflict("Report key already used with different content")
    return _outcome(stored), False


def _store_unsigned(row: dict, actor: str):
    try:
        with engine.begin() as connection:
            connection.execute(signoff_reports.insert().values(**row))
            record(connection, actor, Action.SIGNOFF, row["id"])
    except IntegrityError:
        stored = find_report(row["order_no"], row["report_no"])
        if stored is None:
            raise
        return _replay(stored, row["checksum"])
    return _outcome(row), True


def submit_report(order_no, report_no, input_id, actor, report, reasons):
    """Store a verified report, signing it when possible.

    Verification runs outside the database so two reports verify concurrently;
    the receipt table's primary key guarantees only one report signs per order.
    Retries of the same report key replay the stored outcome without adding
    receipts.
    """
    fingerprint = checksum({"input_id": input_id, "report": report})
    stored = find_report(order_no, report_no)
    if stored is not None:
        return _replay(stored, fingerprint)
    bound = _order_input(order_no)
    if bound is not None and bound != input_id:
        raise SubmissionConflict("Order is already bound to another input batch")
    row = {
        "id": new_id(), "order_no": order_no, "report_no": report_no, "input_id": input_id,
        "actor": actor, "checksum": fingerprint, "report": report,
        "signed": False, "receipt_no": None, "reasons": reasons, "created_at_ms": now_ms(),
    }
    if reasons:
        return _store_unsigned(row, actor)
    try:
        with engine.begin() as connection:
            connection.execute(signoff_reports.insert().values(**row))
            receipt = new_id()
            connection.execute(signoff_receipts.insert().values(
                order_no=order_no, report_id=row["id"], receipt_no=receipt,
                actor=actor, created_at_ms=now_ms(),
            ))
            connection.execute(signoff_reports.update().where(
                signoff_reports.c.id == row["id"],
            ).values(signed=True, receipt_no=receipt))
            record(connection, actor, Action.SIGNOFF, row["id"])
            row.update(signed=True, receipt_no=receipt)
        return _outcome(row), True
    except IntegrityError:
        stored = find_report(order_no, report_no)
        if stored is not None:
            return _replay(stored, fingerprint)
        # A concurrent report signed this order first; keep this one unsigned.
        row["reasons"] = [{
            "kind": "already_signed",
            "message": "Order already signed by a concurrent report; only one report signs per order",
            "report_no": _signed_report_no(order_no),
        }]
        return _store_unsigned(row, actor)


def read_order(order_no: str):
    query = (
        select(signoff_reports)
        .where(signoff_reports.c.order_no == order_no)
        .order_by(signoff_reports.c.created_at_ms, signoff_reports.c.id)
    )
    with engine.connect() as connection:
        rows = [dict(row) for row in connection.execute(query).mappings()]
    if not rows:
        return None
    signed = next((row for row in rows if row["signed"]), None)
    return {
        "order_no": order_no,
        "input_id": signed["input_id"] if signed else rows[0]["input_id"],
        "signed": {
            "report_no": signed["report_no"], "receipt_no": signed["receipt_no"],
            "actor": signed["actor"], "report": signed["report"],
            "created_at_ms": signed["created_at_ms"],
        } if signed else None,
        "unsigned": [
            {
                "report_no": row["report_no"], "input_id": row["input_id"], "actor": row["actor"],
                "reasons": row["reasons"], "created_at_ms": row["created_at_ms"],
            }
            for row in rows if not row["signed"]
        ],
    }
