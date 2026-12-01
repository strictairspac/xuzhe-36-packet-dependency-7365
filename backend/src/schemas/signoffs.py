from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.domain.inputs import Code
from src.domain.signoff import ReplicaReport


class SignoffSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_no: Code
    report_no: Code
    input_id: UUID
    report: ReplicaReport
