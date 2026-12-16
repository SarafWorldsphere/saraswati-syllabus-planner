"""What was actually taught.

The unique key is tenant, class, date, and period. Posting the same day
again updates the row, so a correction in the evening does not create a second log.
not_taken is an honest mark. It is not a missed day.
"""

from datetime import date

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import Caller
from app.models.school_holiday import SchoolHoliday
from app.models.syllabus_plan import SyllabusPlan
from app.models.teaching_log import TeachingLog
from app.schemas.school import TeachingDay, TeachingEntry
from app.services.marking_correction_service import MarkingCorrectionService
from app.services.school_year_service import SchoolYearService
from app.services.syllabus_plan_service import SyllabusPlanService

ALLOWED_STATUS = {"taught", "partly", "not_taken"}


class TeachingLogService:
    def __init__(self, db: Session, caller: Caller):
        self.db = db
        self.caller = caller
        self.years = SchoolYearService(db, caller)
        self.plans = SyllabusPlanService(db, caller)
        self.corrections = MarkingCorrectionService(db, caller)

    def today(self, log_date: date) -> dict:
        year = self.years.active()
        holiday = (
            self.db.query(SchoolHoliday)
            .filter(
                SchoolHoliday.school_year_id == year.school_year_id,
                SchoolHoliday.holiday_date == log_date,
            )
            .first()
        )
        # Monday is 0 in Python. Sunday is closed. Saturday stays open unless the school listed it.
        is_working = log_date.weekday() != 6 and holiday is None
        logs = (
            self.db.query(TeachingLog)
            .filter(
                TeachingLog.tenant_id == self.caller.tenant_id,
                TeachingLog.log_date == log_date,
                TeachingLog.teacher_id == self.caller.user_id,
            )
            .order_by(TeachingLog.period_no)
            .all()
        )
        items = [self._out(row) for row in logs]
        slots = self._timetable_slots(log_date)
        seen = {(item["class_id"], item["period_no"]) for item in items}
        for slot in slots:
            key = (slot["class_id"], slot["period_no"])
            if key not in seen:
                items.append(slot)
        items.sort(key=lambda item: item["period_no"])
        self._label(items)
        self._period_labels(items, year.academic_year)
        self.corrections.slot_states(log_date, items)
        return {"log_date": log_date, "is_working_day": is_working, "items": items, "total": len(items)}

    def _label(self, items: list[dict]) -> None:
        """
        Fill class_name and subject_name on every item, in place.

        These were never sent, so the faculty Syllabus Plan screen built its
        own labels out of the ids it had — `Class ${class_id}` and
        `Subject ${subject_id}` — and a teacher saw "Class 32" and
        "Subject 83". The ids are primary keys in the school's own tables;
        they mean nothing to anyone reading the screen.

        Done here rather than in _out and _timetable_slots separately: both
        paths feed this list, and resolving once means two queries for the
        whole day instead of two per period.

        class_master and subject_master belong to the school, not to this
        service, so they are read as plain SQL and guarded by _has_table — a
        syllabus database without them still answers, just without names.
        """
        if not items:
            return
        from sqlalchemy import text

        class_ids = {i["class_id"] for i in items if i.get("class_id")}
        subject_ids = {i["subject_id"] for i in items if i.get("subject_id")}

        class_names: dict[int, str] = {}
        if class_ids and self.plans._has_table("class_master"):
            class_names = {
                row[0]: row[1]
                for row in self.db.execute(
                    text("SELECT class_id, class_name FROM class_master "
                         "WHERE class_id = ANY(:ids)"),
                    {"ids": list(class_ids)},
                ).fetchall()
                if row[1]
            }

        subject_names: dict[int, str] = {}
        if subject_ids and self.plans._has_table("subject_master"):
            subject_names = {
                row[0]: row[1]
                for row in self.db.execute(
                    text("SELECT subject_id, subject_name FROM subject_master "
                         "WHERE subject_id = ANY(:ids)"),
                    {"ids": list(subject_ids)},
                ).fetchall()
                if row[1]
            }

        for item in items:
            item["class_name"] = class_names.get(item.get("class_id"))
            # A timetable slot carries the subject's name on the row itself,
            # and _timetable_slots keeps it — that is the one case where
            # subject_id could not be resolved (it falls back to 0) but the
            # name is still known.
            item["subject_name"] = (
                subject_names.get(item.get("subject_id"))
                or item.get("subject_name")
            )

    def save_day(self, body: TeachingDay) -> dict:
        if not body.entries:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="entries is required")
        year = self.years.active()
        for entry in body.entries:
            self._upsert(year.school_year_id, body.log_date, entry)
        self.db.commit()
        return self.today(body.log_date)

    def history(self, class_id: int | None, start: date | None, end: date | None) -> list[dict]:
        query = self.db.query(TeachingLog).filter(TeachingLog.tenant_id == self.caller.tenant_id)
        if class_id:
            query = query.filter(TeachingLog.class_id == class_id)
        if start:
            query = query.filter(TeachingLog.log_date >= start)
        if end:
            query = query.filter(TeachingLog.log_date <= end)
        return [self._out(row) for row in query.order_by(TeachingLog.log_date, TeachingLog.period_no).all()]

    def _upsert(self, school_year_id: int, log_date: date, entry: TeachingEntry) -> None:
        if entry.status not in ALLOWED_STATUS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="status must be taught, partly, or not_taken",
            )
        if entry.plan_id:
            plan = self.db.get(SyllabusPlan, entry.plan_id)
            if plan is None or plan.tenant_id != self.caller.tenant_id:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found for this period")
            # The topic must belong to this period's class and subject, or
            # coverage would be credited to another class.
            if plan.class_id != entry.class_id or plan.subject_id != entry.subject_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="That topic is not in this period's class and subject",
                )
        existing = (
            self.db.query(TeachingLog)
            .filter(
                TeachingLog.tenant_id == self.caller.tenant_id,
                TeachingLog.class_id == entry.class_id,
                TeachingLog.log_date == log_date,
                TeachingLog.period_no == entry.period_no,
            )
            .first()
        )
        # A period saved on an earlier day needs the headmaster's approval to change.
        self.corrections.check_can_save(existing, entry.class_id, log_date, entry.period_no)
        if existing:
            existing.subject_id = entry.subject_id
            existing.plan_id = entry.plan_id
            existing.status = entry.status
            existing.remarks = entry.remarks
            existing.teacher_id = self.caller.user_id
            existing.school_year_id = school_year_id
            return
        self.db.add(
            TeachingLog(
                tenant_id=self.caller.tenant_id,
                school_year_id=school_year_id,
                plan_id=entry.plan_id,
                class_id=entry.class_id,
                subject_id=entry.subject_id,
                teacher_id=self.caller.user_id,
                log_date=log_date,
                period_no=entry.period_no,
                status=entry.status,
                remarks=entry.remarks,
            )
        )

    def _out(self, row: TeachingLog) -> dict:
        topic = None
        if row.plan_id:
            plan = self.db.get(SyllabusPlan, row.plan_id)
            topic = plan.topic_name if plan else None
        return {
            "log_id": row.log_id,
            "log_date": row.log_date,
            "period_no": row.period_no,
            "class_id": row.class_id,
            "subject_id": row.subject_id,
            "plan_id": row.plan_id,
            "topic_name": topic,
            "status": row.status,
            "remarks": row.remarks,
            "teacher_id": row.teacher_id,
        }

    def _period_labels(self, items: list[dict], academic_year: str) -> None:
        """
        Fill period_label on every item, in place.

        period_no counts assembly and breaks, so at SSS the 7th teaching period
        is period_no 11 and the screen used to show "P11". period_master holds
        the school's own name for each slot. A school can have a full-day and a
        half-day schedule, and a row per year; the active year's full-day row
        wins, then any other row, so an older or half-day table still names
        the slot rather than leaving it blank.
        """
        if not items or not self.plans._has_table("period_master"):
            return
        from sqlalchemy import text

        period_nos = {i["period_no"] for i in items if i.get("period_no") is not None}
        if not period_nos:
            return
        rows = self.db.execute(
            text(
                "SELECT period_no, period_label FROM period_master "
                "WHERE period_no = ANY(:nos) AND period_label IS NOT NULL "
                "ORDER BY (academic_year = :year) DESC, (schedule_type = 'full') DESC"
            ),
            {"nos": list(period_nos), "year": academic_year},
        ).fetchall()
        labels: dict[int, str] = {}
        for period_no, label in rows:
            labels.setdefault(period_no, label)
        for item in items:
            item["period_label"] = labels.get(item.get("period_no"))

    def _timetable_slots(self, log_date: date) -> list[dict]:
        # Timetable is the school's existing table. A fresh syllabus database does not have it.
        if not self.plans._has_table("timetable"):
            return []
        # date.weekday() is Monday=0. The timetable stores Monday=1 through Saturday=6.
        day = log_date.weekday() + 1
        if day > 6:
            return []
        from sqlalchemy import text

        rows = self.db.execute(
            text(
                "SELECT class_id, period_no, subject_name FROM timetable "
                "WHERE day_of_week = :day AND teacher_id = :teacher AND class_id IS NOT NULL"
            ),
            {"day": day, "teacher": self.caller.user_id},
        ).fetchall()
        slots = []
        for class_id, period_no, subject_name in rows:
            slots.append(
                {
                    "log_id": None,
                    "log_date": log_date,
                    "period_no": period_no,
                    "class_id": class_id,
                    "subject_id": self._subject_id(class_id, subject_name),
                    # Kept, not discarded. The timetable row already names the
                    # subject, and _subject_id returns 0 when subject_master
                    # has no matching row — so this is the only label that
                    # survives for an activity slot like Games or Yoga, which
                    # live on the timetable and never in subject_master.
                    "subject_name": subject_name,
                    "plan_id": None,
                    "topic_name": None,
                    "status": None,
                    "remarks": None,
                    "teacher_id": self.caller.user_id,
                }
            )
        return slots

    def _subject_id(self, class_id: int, subject_name: str | None) -> int:
        if not subject_name or not self.plans._has_table("subject_master"):
            return 0
        from sqlalchemy import text

        row = self.db.execute(
            text(
                "SELECT subject_id FROM subject_master "
                "WHERE class_id = :class_id AND LOWER(subject_name) = LOWER(:name) LIMIT 1"
            ),
            {"class_id": class_id, "name": subject_name},
        ).first()
        return row[0] if row else 0
