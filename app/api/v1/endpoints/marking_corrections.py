"""Corrections to Daily Marking after the day is over.

The teacher asks with a reason; the headmaster (or school admin) approves or
rejects. An approval opens that one period for 24 hours.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import Caller, get_session, require_faculty, require_plan_writer
from app.schemas.common import ItemList
from app.schemas.school import CorrectionDecision, CorrectionOut, CorrectionRequest
from app.services.marking_correction_service import MarkingCorrectionService

router = APIRouter(prefix="/marking-corrections", tags=["marking corrections"])


@router.post("", response_model=CorrectionOut, status_code=201, summary="Ask to change a locked period")
def request_correction(
    body: CorrectionRequest,
    db: Session = Depends(get_session),
    caller: Caller = Depends(require_faculty),
):
    return MarkingCorrectionService(db, caller).request(body.class_id, body.log_date, body.period_no, body.reason)


@router.get("/mine", response_model=ItemList[CorrectionOut], summary="My correction requests")
def my_corrections(db: Session = Depends(get_session), caller: Caller = Depends(require_faculty)):
    items = MarkingCorrectionService(db, caller).mine()
    return ItemList(items=items, total=len(items))


@router.get("", response_model=ItemList[CorrectionOut], summary="Correction requests for the school")
def list_corrections(
    status: str | None = None,
    db: Session = Depends(get_session),
    caller: Caller = Depends(require_plan_writer),
):
    """status is pending, approved or rejected. Leave it out for all."""
    items = MarkingCorrectionService(db, caller).list_for_school(status)
    return ItemList(items=items, total=len(items))


@router.patch("/{correction_id}", response_model=CorrectionOut, summary="Approve or reject a request")
def decide_correction(
    correction_id: int,
    body: CorrectionDecision,
    db: Session = Depends(get_session),
    caller: Caller = Depends(require_plan_writer),
):
    """decided_by and decided_at come from the token. Approval opens the period for 24 hours."""
    return MarkingCorrectionService(db, caller).decide(correction_id, body.status, body.note)
