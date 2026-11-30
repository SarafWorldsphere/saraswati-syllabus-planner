"""Coverage is derived from the teaching log against the syllabus plan.

It is not a table. against_board counts board topics whose first block has
ended and that are still not fully taught. admin_approved counts topics an
admin added or switched off, so the screen can separate a decision from a delay.
"""

from datetime import date

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.api.deps import Caller
from app.models.assessment_block import AssessmentBlock
from app.models.calendar_block import CalendarBlock
from app.models.syllabus_plan import SyllabusPlan
from app.models.syllabus_plan_segment import SyllabusPlanSegment
from app.models.teaching_log import TeachingLog
from app.services.school_year_service import SchoolYearService
from app.utils.coverage import coverage_status, percent_of
from app.utils.current_topic import is_fully_taught


class CoverageService:

    def __init__(self, db: Session, caller: Caller):
        self.db = db
        self.caller = caller
        self.years = SchoolYearService(db, caller)

    # ---------------------------------------------------------
    # COVERAGE GRID - Teacher-wise coverage
    # ---------------------------------------------------------

    def grid(self, block_id: int | None) -> list[dict]:

        year = self.years.active()

        plans = self._plans(
            year.school_year_id,
            None,
            None,
            block_id
        )

        groups: dict[tuple[int, int], list[SyllabusPlan]] = {}

        for plan in plans:
            groups.setdefault(
                (plan.class_id, plan.subject_id), []
            ).append(plan)

        block = (
            self.db.get(CalendarBlock, block_id)
            if block_id else None
        )

        rows = []

        for (class_id, subject_id), group in sorted(groups.items()):

            identity = self._school_identity(
                class_id,
                subject_id,
                year.academic_year
            )

            teachers = identity.get("assigned_teachers", [])

            for teacher in teachers:

                teacher_id = str(teacher["teacher_id"])

                row = self._summarise(
                    group,
                    teacher_id
                )

                row.update({
                    "class_id": class_id,
                    "subject_id": subject_id,
                    "teacher_id": teacher_id,
                    "teacher_name": teacher["teacher_name"],
                    "assigned_teachers": [teacher],
                    "class_name": identity.get("class_name"),
                    "subject_name": identity.get("subject_name"),
                    "sections": identity.get("sections", []),
                    "block_id": block_id,
                    "block_name": block.block_name if block else None,
                })

                rows.append(row)

        return rows

    # ---------------------------------------------------------
    # SCHOOL / CLASS / SUBJECT / TEACHER DETAILS
    # ---------------------------------------------------------

    def _school_identity(
        self,
        class_id: int,
        subject_id: int,
        academic_year: str
    ) -> dict:
        """Resolve actual class, subject and assigned teacher details."""

        identity = self.db.execute(
            text("""
                SELECT
                    cm.class_name,
                    cm.section_name AS master_section_name,
                    sm.subject_name
                FROM public.class_master cm
                LEFT JOIN public.subject_master sm
                    ON sm.tenant_id = cm.tenant_id
                    AND sm.class_id = cm.class_id
                    AND sm.subject_id = :subject_id
                WHERE cm.tenant_id = :tenant_id
                    AND cm.class_id = :class_id
                    AND (
                        sm.subject_id IS NOT NULL
                        OR NOT EXISTS (
                            SELECT 1
                            FROM public.subject_master sx
                            WHERE sx.tenant_id = cm.tenant_id
                                AND sx.class_id = cm.class_id
                        )
                    )
                ORDER BY cm.class_name
                LIMIT 1
            """),
            {
                "tenant_id": self.caller.tenant_id,
                "class_id": class_id,
                "subject_id": subject_id,
            },
        ).mappings().first()

        assignments = self.db.execute(
            text("""
                SELECT DISTINCT
                    tcm.teacher_id::text AS teacher_id,
                    tm.full_name AS teacher_name,
                    tcm.section AS section_name
                FROM public.teacher_class_subject_map tcm
                JOIN public.teacher_master tm
                    ON tm.tenant_id = tcm.tenant_id
                    AND tm.teacher_id = tcm.teacher_id
                JOIN public.subject_master sm
                    ON sm.tenant_id = tcm.tenant_id
                    AND sm.class_id = tcm.class_id
                    AND lower(trim(sm.subject_name))
                        = lower(trim(tcm.subject_name))
                    AND sm.subject_id = :subject_id
                WHERE tcm.tenant_id = :tenant_id
                    AND tcm.class_id = :class_id
                    AND LEFT(TRIM(tcm.academic_year), 4)
                        = LEFT(TRIM(:academic_year), 4)
                    AND RIGHT(TRIM(tcm.academic_year), 2)
                        = RIGHT(TRIM(:academic_year), 2)
                    AND tcm.is_active IS TRUE
                    AND (
                        tm.is_active IS TRUE
                        OR tm.is_active IS NULL
                    )
                ORDER BY
                    section_name,
                    teacher_name,
                    teacher_id
            """),
            {
                "subject_id": subject_id,
                "tenant_id": self.caller.tenant_id,
                "class_id": class_id,
                "academic_year": academic_year,
            },
        ).mappings().all()

        teachers_by_id: dict[str, dict] = {}
        sections: set[str] = set()

        if identity and identity["master_section_name"]:
            sections.add(str(identity["master_section_name"]))

        for assignment in assignments:

            teacher_id = str(assignment["teacher_id"])

            teachers_by_id[teacher_id] = {
                "teacher_id": teacher_id,
                "teacher_name": assignment["teacher_name"],
            }

            if assignment["section_name"]:
                sections.add(str(assignment["section_name"]))

        teachers = sorted(
            teachers_by_id.values(),
            key=lambda item: item["teacher_name"] or ""
        )

        return {
            "class_name": identity["class_name"] if identity else None,
            "subject_name": identity["subject_name"] if identity else None,
            "teacher_id": (
                teachers[0]["teacher_id"]
                if len(teachers) == 1 else None
            ),
            "teacher_name": (
                teachers[0]["teacher_name"]
                if len(teachers) == 1 else None
            ),
            "assigned_teachers": teachers,
            "sections": sorted(sections),
        }

    # ---------------------------------------------------------
    # COVERAGE DETAIL - Filter by individual teacher
    # ---------------------------------------------------------

    def detail(
        self,
        class_id: int,
        subject_id: int,
        block_id: int | None,
        teacher_id: str | None = None
    ) -> dict:

        year = self.years.active()

        plans = self._plans(
            year.school_year_id,
            class_id,
            subject_id,
            block_id
        )

        summary = self._summarise(
            plans,
            teacher_id
        )

        summary["class_id"] = class_id
        summary["subject_id"] = subject_id
        summary["teacher_id"] = teacher_id

        identity = self._school_identity(
            class_id,
            subject_id,
            year.academic_year
        )

        selected_teacher = next(
            (
                teacher
                for teacher in identity.get("assigned_teachers", [])
                if str(teacher["teacher_id"]) == str(teacher_id)
            ),
            None
        )

        summary.update({
            "class_name": identity.get("class_name"),
            "subject_name": identity.get("subject_name"),
            "teacher_name": (
                selected_teacher["teacher_name"]
                if selected_teacher else None
            ),
            "assigned_teachers": identity.get("assigned_teachers", []),
            "sections": identity.get("sections", []),
        })

        topics = []

        for plan in plans:

            used = self._taught_count(
                plan.plan_id,
                teacher_id
            )

            last_query = (
                self.db.query(func.max(TeachingLog.log_date))
                .filter(
                    TeachingLog.tenant_id == self.caller.tenant_id,
                    TeachingLog.plan_id == plan.plan_id,
                    TeachingLog.status == "taught",
                )
            )

            if teacher_id is not None:
                last_query = last_query.filter(
                    TeachingLog.teacher_id == str(teacher_id)
                )

            last = last_query.scalar()

            topics.append({
                "plan_id": plan.plan_id,
                "topic_name": plan.topic_name,
                "planned_periods": plan.planned_periods,
                "periods_used": used,
                "status": (
                    "covered"
                    if is_fully_taught(plan.planned_periods, used)
                    else "open"
                ),
                "last_taught_on": last,
            })

        summary["topics"] = topics
        summary["block_id"] = block_id

        block = (
            self.db.get(CalendarBlock, block_id)
            if block_id else None
        )

        summary["block_name"] = block.block_name if block else None

        return summary

    # ---------------------------------------------------------
    # COVERED TOPICS
    # ---------------------------------------------------------

    def covered_topics(
        self,
        class_id: int,
        subject_id: int,
        template_id: int | None,
        teacher_id: str | None = None
    ) -> list[dict]:

        year = self.years.active()
        block_ids = None

        if template_id:
            block_ids = [
                row.block_id
                for row in self.db.query(AssessmentBlock)
                .filter(
                    AssessmentBlock.template_id == template_id
                )
                .all()
            ]

        plans = self._plans(
            year.school_year_id,
            class_id,
            subject_id,
            None
        )

        covered = []

        for plan in plans:

            if block_ids is not None:

                segments = (
                    self.db.query(SyllabusPlanSegment)
                    .filter(
                        SyllabusPlanSegment.tenant_id
                            == self.caller.tenant_id,
                        SyllabusPlanSegment.plan_id == plan.plan_id,
                    )
                    .all()
                )

                if not any(
                    segment.block_id in block_ids
                    for segment in segments
                ):
                    continue

            used = self._taught_count(
                plan.plan_id,
                teacher_id
            )

            if used < 1:
                continue

            last_query = (
                self.db.query(func.max(TeachingLog.log_date))
                .filter(
                    TeachingLog.tenant_id == self.caller.tenant_id,
                    TeachingLog.plan_id == plan.plan_id,
                    TeachingLog.status == "taught",
                )
            )

            if teacher_id is not None:
                last_query = last_query.filter(
                    TeachingLog.teacher_id == str(teacher_id)
                )

            last = last_query.scalar()

            covered.append({
                "plan_id": plan.plan_id,
                "topic_name": plan.topic_name,
                "chapter_id": plan.chapter_id,
                "covered_on": last,
            })

        return covered

    # ---------------------------------------------------------
    # FETCH SYLLABUS PLANS
    # ---------------------------------------------------------

    def _plans(
        self,
        school_year_id: int,
        class_id: int | None,
        subject_id: int | None,
        block_id: int | None
    ):

        query = self.db.query(SyllabusPlan).filter(
            SyllabusPlan.tenant_id == self.caller.tenant_id,
            SyllabusPlan.school_year_id == school_year_id,
            SyllabusPlan.is_active.is_(True),
        )

        if class_id:
            query = query.filter(
                SyllabusPlan.class_id == class_id
            )

        if subject_id:
            query = query.filter(
                SyllabusPlan.subject_id == subject_id
            )

        rows = query.order_by(
            SyllabusPlan.plan_seq
        ).all()

        if not block_id:
            return rows

        wanted = {
            segment.plan_id
            for segment in self.db.query(SyllabusPlanSegment).filter(
                SyllabusPlanSegment.tenant_id == self.caller.tenant_id,
                SyllabusPlanSegment.block_id == block_id,
            ).all()
        }

        return [
            row for row in rows
            if row.plan_id in wanted
        ]

    # ---------------------------------------------------------
    # SUMMARISE COVERAGE
    # ---------------------------------------------------------

    def _summarise(
        self,
        plans: list[SyllabusPlan],
        teacher_id: str | None = None
    ) -> dict:

        active = plans
        covered = 0
        against_board = 0
        admin_approved = 0

        today = date.today()

        for plan in active:

            taught = self._taught_count(
                plan.plan_id,
                teacher_id
            )

            done = is_fully_taught(
                plan.planned_periods,
                taught
            )

            if done:
                covered += 1

            if plan.source == "admin":
                admin_approved += 1

            elif not done and self._first_block_ended(
                plan.plan_id,
                today
            ):
                against_board += 1

        planned = len(active)
        percent = percent_of(covered, planned)

        return {
            "planned_topics": planned,
            "covered_topics": covered,
            "percent": percent,
            "status": coverage_status(percent),
            "against_board": against_board,
            "admin_approved": admin_approved,
        }

    # ---------------------------------------------------------
    # TEACHER-SPECIFIC TAUGHT COUNT
    # ---------------------------------------------------------

    def _taught_count(
        self,
        plan_id: int,
        teacher_id: str | None = None
    ) -> int:

        query = self.db.query(TeachingLog).filter(
            TeachingLog.tenant_id == self.caller.tenant_id,
            TeachingLog.plan_id == plan_id,
            TeachingLog.status == "taught",
        )

        if teacher_id is not None:
            query = query.filter(
                TeachingLog.teacher_id == str(teacher_id)
            )

        return query.count()

    # ---------------------------------------------------------
    # CHECK FIRST BLOCK END DATE
    # ---------------------------------------------------------

    def _first_block_ended(
        self,
        plan_id: int,
        today: date
    ) -> bool:

        segment = (
            self.db.query(SyllabusPlanSegment)
            .filter(
                SyllabusPlanSegment.tenant_id == self.caller.tenant_id,
                SyllabusPlanSegment.plan_id == plan_id,
            )
            .order_by(SyllabusPlanSegment.segment_seq)
            .first()
        )

        if segment is None:
            return False

        block = self.db.get(
            CalendarBlock,
            segment.block_id
        )

        return bool(
            block and block.end_date < today
        )