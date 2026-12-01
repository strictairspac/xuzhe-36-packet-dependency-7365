from fastapi import APIRouter, Depends, HTTPException, Response

from src.domain.inputs import Payload
from src.domain.signoff import verify
from src.repositories.batches import read_batch
from src.repositories.signoffs import SubmissionConflict, read_order, submit_report
from src.schemas.signoffs import SignoffSubmit
from src.security.access import Actor, actor, can_write


router = APIRouter(prefix="/api/signoffs", tags=["signoffs"])


@router.post("")
def submit(body: SignoffSubmit, response: Response, current: Actor = Depends(can_write)):
    input_id = str(body.input_id)
    batch = read_batch(input_id)
    if batch is None:
        raise HTTPException(404, "Input batch not found")
    schedule = Payload.model_validate(batch["payload"])
    reasons = verify(schedule, body.report)
    try:
        outcome, created = submit_report(
            body.order_no, body.report_no, input_id, current.email,
            body.report.model_dump(mode="json"), reasons,
        )
    except SubmissionConflict as error:
        raise HTTPException(409, str(error)) from error
    response.status_code = 201 if created else 200
    return outcome


@router.get("/{order_no}", dependencies=[Depends(actor)])
def detail(order_no: str):
    order = read_order(order_no)
    if order is None:
        raise HTTPException(404, "Signoff order not found")
    return order
