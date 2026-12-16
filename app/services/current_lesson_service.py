"""Generate a lesson plan for the current topic only.

The caller does not send a chapter name. The current topic is the first
active plan row, in plan_seq, that is not yet fully taught. A later topic
cannot be requested from here.
"""

import httpx
from fastapi import HTTPException, status
from saraswati_tenant import current_school
from sqlalchemy.orm import Session

from app.api.deps import Caller
from app.core.config import settings
from app.models.calendar_block import CalendarBlock
from app.models.syllabus_plan import SyllabusPlan
from app.models.syllabus_plan_segment import SyllabusPlanSegment
from app.models.teaching_log import TeachingLog
from app.services.school_year_service import SchoolYearService
from app.utils.current_topic import checklist_counts, first_open


class CurrentLessonService:
    def __init__(self, db: Session, caller: Caller):
        self.db = db
        self.caller = caller
        self.years = SchoolYearService(db, caller)

    def generate(self, class_id: int, subject_id: int) -> dict:
        year = self.years.active()
        plans = (
            self.db.query(SyllabusPlan)
            .filter(
                SyllabusPlan.tenant_id == self.caller.tenant_id,
                SyllabusPlan.school_year_id == year.school_year_id,
                SyllabusPlan.class_id == class_id,
                SyllabusPlan.subject_id == subject_id,
            )
            .order_by(SyllabusPlan.plan_seq)
            .all()
        )
        taught = {
            plan.plan_id: self.db.query(TeachingLog)
            .filter(TeachingLog.plan_id == plan.plan_id, TeachingLog.status == "taught")
            .count()
            for plan in plans
        }
        checklist = checklist_counts(
            self.db, self.caller.tenant_id, [plan.plan_id for plan in plans]
        )
        current = first_open(plans, taught, checklist)
        if current is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No current topic. The plan is fully taught or empty.")
        body = self._plan_body(current, class_id, subject_id)
        start, end = self._target_window(current.plan_id)
        # Taught and partly both use up a period of the topic. Once these reach
        # planned_periods, Daily Marking asks what the extra period was spent on.
        periods_used = (
            self.db.query(TeachingLog)
            .filter(
                TeachingLog.plan_id == current.plan_id,
                TeachingLog.status.in_(("taught", "partly")),
            )
            .count()
        )
        return {
            "plan_id": current.plan_id,
            "topic_name": current.topic_name,
            "chapter_id": current.chapter_id,
            "class_id": class_id,
            "subject_id": subject_id,
            "planned_periods": current.planned_periods,
            "version_no": current.version_no,
            # When the calendar says this topic should run. The lesson planner
            # fills its completion date from target_end_date rather than
            # asking the teacher to pick one.
            "target_start_date": start,
            "target_end_date": end,
            "periods_used": periods_used,
            "plan": body,
        }

    def _target_window(self, plan_id: int):
        """
        The topic's calendar window: first segment's block start, last
        segment's block end.

        The last block, not the first: generate() splits a topic across blocks
        when one block has no room for all its periods, and the deadline is
        when the whole topic is due, not when its first part is.

        Returns (None, None) for a plan row with no segments yet —
        add_admin_topic creates one before it is placed in a block.
        """
        segments = (
            self.db.query(SyllabusPlanSegment)
            .filter(SyllabusPlanSegment.plan_id == plan_id)
            .order_by(SyllabusPlanSegment.segment_seq)
            .all()
        )
        if not segments:
            return None, None
        first_block = self.db.get(CalendarBlock, segments[0].block_id)
        last_block = self.db.get(CalendarBlock, segments[-1].block_id)
        return (
            first_block.start_date if first_block else None,
            last_block.end_date if last_block else None,
        )

    def _plan_body(self, plan: SyllabusPlan, class_id: int, subject_id: int) -> dict:
        periods = plan.planned_periods or 1
        header = {
            "topic": plan.topic_name,
            "class_id": class_id,
            "subject_id": subject_id,
            "no_of_periods": periods,
            "school_name": current_school().config.get("schoolName", ""),
        }
        if not settings.AI_SERVICE_URL:
            # The faculty generator is optional here. The contract of this
            # route is still met: the plan is for this topic and no other.
            return {
                **header,
                "source": "syllabus-planner",
                "lesson_plan": f"Teach {plan.topic_name} across {periods} period(s).",
            }
        payload = {
            "chapterId": plan.chapter_id or 0,
            "topic": plan.topic_name,
            "noOfPeriods": periods,
            "durationMinutes": periods * settings.PERIOD_MINUTES,
            "classLevel": f"Class {class_id}",
            "section": "Not specified",
            "subject": str(subject_id),
            "designation": "Teacher",
            "dateOfCommencement": "Not specified",
            "expectedCompletion": "Not specified",
            "actualCompletion": "",
        }
        try:
            response = httpx.post(
                f"{settings.AI_SERVICE_URL.rstrip('/')}/api/v1/ai/teacher/lesson-plan",
                json=payload,
                timeout=60,
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Lesson plan service failed: {exc}") from exc
        return {**header, "source": "ai", "lesson_plan": data.get("lessonPlan", data)}
