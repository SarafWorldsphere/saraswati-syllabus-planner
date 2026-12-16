"""Corrections to Daily Marking after the day is over.

A period is editable on the day it is marked (school time, IST). Once that
day has passed, a period that was saved is locked. A period that was never
saved can still be marked late, once — forgetting is not a mistake to undo.

To change a locked period the teacher raises a request with a reason. The
headmaster approves or rejects it. An approval opens that one period for
UNLOCK_HOURS; saving it stamps used_at. Every step stays on the row.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import Caller
from app.models.marking_correction import MarkingCorrection
from app.models.teaching_log import TeachingLog

SCHOOL_TZ = ZoneInfo("Asia/Kolkata")
UNLOCK_HOURS = 24
DECISIONS = {"approved", "rejected"}


def school_today() -> date:
    return datetime.now(SCHOOL_TZ).date()


def now_utc() -> datetime:
    return datetime.now(ZoneInfo("UTC"))


class MarkingCorrectionService:
    def __init__(self, db: Session, caller: Caller):
        self.db = db
        self.caller = caller

    # ── Lock ────────────────────────────────────────────────────────────────

    def active_unlock(self, class_id: int, log_date: date, period_no: int) -> MarkingCorrection | None:
        return (
            self.db.query(MarkingCorrection)
            .filter(
                MarkingCorrection.tenant_id == self.caller.tenant_id,
                MarkingCorrection.teacher_id == self.caller.user_id,
                MarkingCorrection.class_id == class_id,
                MarkingCorrection.log_date == log_date,
                MarkingCorrection.period_no == period_no,
                MarkingCorrection.status == "approved",
                MarkingCorrection.unlocked_until > now_utc(),
            )
            .order_by(MarkingCorrection.decided_at.desc())
            .first()
        )

    def check_can_save(self, existing: TeachingLog | None, class_id: int, log_date: date, period_no: int) -> None:
        """Raise 423 when a saved period from an earlier day is changed without an approval."""
        if existing is None or log_date >= school_today():
            return
        unlock = self.active_unlock(class_id, log_date, period_no)
        if unlock is None:
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="This period was marked on an earlier day and is locked. Request a correction from the headmaster.",
            )
        unlock.used_at = now_utc()

    def slot_states(self, log_date: date, items: list[dict]) -> None:
        """Add locked, correction_id, correction_status and unlocked_until to each item, in place."""
        past = log_date < school_today()
        rows = (
            self.db.query(MarkingCorrection)
            .filter(
                MarkingCorrection.tenant_id == self.caller.tenant_id,
                MarkingCorrection.teacher_id == self.caller.user_id,
                MarkingCorrection.log_date == log_date,
            )
            .order_by(MarkingCorrection.requested_at)
            .all()
        )
        latest = {(r.class_id, r.period_no): r for r in rows}
        now = now_utc()
        for item in items:
            row = latest.get((item.get("class_id"), item.get("period_no")))
            unlocked = bool(row and row.status == "approved" and row.unlocked_until and row.unlocked_until > now)
            item["locked"] = bool(past and item.get("log_id") and not unlocked)
            item["correction_id"] = row.correction_id if row else None
            item["correction_status"] = row.status if row else None
            item["unlocked_until"] = row.unlocked_until if unlocked else None

    # ── Teacher ─────────────────────────────────────────────────────────────

    def request(self, class_id: int, log_date: date, period_no: int, reason: str) -> dict:
        reason = (reason or "").strip()
        if len(reason) < 5:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Please give a reason (at least 5 characters).")
        if log_date >= school_today():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Today's marking can be changed directly. No request is needed.")
        log = (
            self.db.query(TeachingLog)
            .filter(
                TeachingLog.tenant_id == self.caller.tenant_id,
                TeachingLog.class_id == class_id,
                TeachingLog.log_date == log_date,
                TeachingLog.period_no == period_no,
                TeachingLog.teacher_id == self.caller.user_id,
            )
            .first()
        )
        if log is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="You have not marked this period, so there is nothing to correct.")
        open_row = (
            self.db.query(MarkingCorrection)
            .filter(
                MarkingCorrection.tenant_id == self.caller.tenant_id,
                MarkingCorrection.teacher_id == self.caller.user_id,
                MarkingCorrection.class_id == class_id,
                MarkingCorrection.log_date == log_date,
                MarkingCorrection.period_no == period_no,
                MarkingCorrection.status == "pending",
            )
            .first()
        )
        if open_row:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A request for this period is already waiting for the headmaster.")
        if self.active_unlock(class_id, log_date, period_no):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This period is already open for correction.")
        row = MarkingCorrection(
            tenant_id=self.caller.tenant_id,
            teacher_id=self.caller.user_id,
            class_id=class_id,
            subject_id=log.subject_id,
            log_date=log_date,
            period_no=period_no,
            reason=reason[:500],
            status="pending",
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return self._out([row])[0]

    def mine(self) -> list[dict]:
        rows = (
            self.db.query(MarkingCorrection)
            .filter(
                MarkingCorrection.tenant_id == self.caller.tenant_id,
                MarkingCorrection.teacher_id == self.caller.user_id,
            )
            .order_by(MarkingCorrection.requested_at.desc())
            .limit(50)
            .all()
        )
        return self._out(rows)

    # ── Headmaster ──────────────────────────────────────────────────────────

    def list_for_school(self, status_filter: str | None) -> list[dict]:
        query = self.db.query(MarkingCorrection).filter(MarkingCorrection.tenant_id == self.caller.tenant_id)
        if status_filter:
            query = query.filter(MarkingCorrection.status == status_filter)
        rows = query.order_by(MarkingCorrection.requested_at.desc()).limit(200).all()
        return self._out(rows)

    def decide(self, correction_id: int, decision: str, note: str | None) -> dict:
        if decision not in DECISIONS:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="status must be approved or rejected")
        row = self.db.get(MarkingCorrection, correction_id)
        if row is None or row.tenant_id != self.caller.tenant_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
        if row.status != "pending":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"This request is already {row.status}.")
        now = now_utc()
        row.status = decision
        row.decided_by = self.caller.user_id
        row.decided_at = now
        row.decision_note = (note or "").strip()[:300] or None
        if decision == "approved":
            row.unlocked_until = now + timedelta(hours=UNLOCK_HOURS)
        self.db.commit()
        self.db.refresh(row)
        return self._out([row])[0]

    # ── Output ──────────────────────────────────────────────────────────────

    def _out(self, rows: list[MarkingCorrection]) -> list[dict]:
        names = self._names(rows)
        logs = self._current_marks(rows)
        now = now_utc()
        out = []
        for r in rows:
            out.append({
                "correction_id": r.correction_id,
                "teacher_id": r.teacher_id,
                "teacher_name": names["teacher"].get(r.teacher_id),
                "class_id": r.class_id,
                "class_name": names["class"].get(r.class_id),
                "subject_id": r.subject_id,
                "subject_name": names["subject"].get(r.subject_id),
                "log_date": r.log_date,
                "period_no": r.period_no,
                "current_status": logs.get((r.class_id, r.log_date, r.period_no)),
                "reason": r.reason,
                "status": r.status,
                "requested_at": r.requested_at,
                "decided_by": r.decided_by,
                "decided_at": r.decided_at,
                "decision_note": r.decision_note,
                "unlocked_until": r.unlocked_until,
                "is_open": bool(r.status == "approved" and r.unlocked_until and r.unlocked_until > now),
                "used_at": r.used_at,
            })
        return out

    def _current_marks(self, rows: list[MarkingCorrection]) -> dict:
        if not rows:
            return {}
        logs = (
            self.db.query(TeachingLog)
            .filter(
                TeachingLog.tenant_id == self.caller.tenant_id,
                TeachingLog.log_date.in_({r.log_date for r in rows}),
                TeachingLog.class_id.in_({r.class_id for r in rows}),
            )
            .all()
        )
        return {(l.class_id, l.log_date, l.period_no): l.status for l in logs}

    def _names(self, rows: list[MarkingCorrection]) -> dict:
        """Teacher, class and subject names. Each master is optional; a missing one only loses the label."""
        names: dict = {"teacher": {}, "class": {}, "subject": {}}
        if not rows:
            return names
        lookups = (
            ("teacher", "teacher_master", "teacher_id::text", "full_name", {r.teacher_id for r in rows}),
            ("class", "class_master", "class_id", "class_name", {r.class_id for r in rows}),
            ("subject", "subject_master", "subject_id", "subject_name", {r.subject_id for r in rows if r.subject_id}),
        )
        for key, table, id_col, name_col, ids in lookups:
            if not ids:
                continue
            try:
                with self.db.begin_nested():
                    result = self.db.execute(
                        text(f"SELECT {id_col}, {name_col} FROM {table} WHERE {id_col} = ANY(:ids)"),
                        {"ids": list(ids)},
                    ).fetchall()
                names[key] = {row[0]: row[1] for row in result}
            except Exception:
                continue
        return names
