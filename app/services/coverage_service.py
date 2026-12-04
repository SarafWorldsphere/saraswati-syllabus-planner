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
    # SUBJECT-WISE AND CHAPTER-WISE COMPLETION, AS OF A DATE
    # ---------------------------------------------------------

    def completion_report(
        self,
        class_id: int,
        as_of_date: date | None = None,
        subject_id: int | None = None,
        section: str | None = None,
    ) -> dict:
        """
        Where a class has actually reached, chapter by chapter, on a date.

        One query rather than the grid's per-plan counting. The grid walks
        every plan and issues a count for each; over a full class that is a
        query per chapter per teacher, and this report covers every subject at
        once. The arithmetic is the same — `is_fully_taught` and `percent_of`
        are the shared helpers, so "covered" means here exactly what it means
        on the coverage screen.

        as_of_date is the point the report is taken from: periods logged after
        it are not counted, and a target date is only overdue if it had passed
        by then. Defaulting it to today makes the plain call behave as the
        coverage grid does.

        Sub-topic figures come from lesson_plan_items, which the faculty module
        writes. They are read, never written, here.
        """
        as_of = as_of_date or date.today()
        year = self.years.active()

        rows = self.db.execute(
            text("""
                SELECT p.plan_id, p.plan_seq, p.topic_name, p.chapter_id,
                       p.subject_id, p.planned_periods,
                       sm.subject_name,
                       COALESCE(t.taught, 0)     AS taught_periods,
                       COALESCE(t.partly, 0)     AS partly_periods,
                       COALESCE(t.not_taken, 0)  AS not_taken_periods,
                       blk.target_end_date,
                       COALESCE(st.total, 0)     AS subtopics_total,
                       COALESCE(st.done, 0)      AS subtopics_done
                  FROM public.syllabus_plan p

                  LEFT JOIN public.subject_master sm
                         ON sm.tenant_id = p.tenant_id
                        AND sm.class_id  = p.class_id
                        AND sm.subject_id = p.subject_id

                  -- Periods actually logged against this chapter, up to the date.
                  LEFT JOIN LATERAL (
                      SELECT COUNT(*) FILTER (WHERE tl.status = 'taught')    AS taught,
                             COUNT(*) FILTER (WHERE tl.status = 'partly')    AS partly,
                             COUNT(*) FILTER (WHERE tl.status = 'not_taken') AS not_taken
                        FROM public.teaching_log tl
                       WHERE tl.tenant_id = p.tenant_id
                         AND tl.plan_id   = p.plan_id
                         AND tl.log_date <= :as_of
                  ) t ON TRUE

                  -- The last calendar block the chapter is spread over: a topic
                  -- split across two months is due at the end of the second.
                  LEFT JOIN LATERAL (
                      SELECT MAX(cb.end_date) AS target_end_date
                        FROM public.syllabus_plan_segment seg
                        JOIN platform.calendar_block cb ON cb.block_id = seg.block_id
                       WHERE seg.tenant_id = p.tenant_id
                         AND seg.plan_id   = p.plan_id
                  ) blk ON TRUE

                  -- Sub-topics written for THIS chapter. DISTINCT on both
                  -- sides: an item ticked in several periods has several log
                  -- rows, and counting those would take the figure past 100%.
                  LEFT JOIN LATERAL (
                      SELECT COUNT(DISTINCT i.item_id) AS total,
                             COUNT(DISTINCT d.item_id) AS done
                        FROM public.lesson_plan_items i
                        LEFT JOIN public.daily_marking_item_logs d
                               ON d.tenant_id = i.tenant_id
                              AND d.item_id   = i.item_id
                              AND d.is_completed
                              AND d.log_date <= :as_of
                       WHERE i.tenant_id = p.tenant_id
                         AND i.plan_id   = p.plan_id
                         AND i.item_type = 'subtopic'
                  ) st ON TRUE

                 WHERE p.tenant_id      = CAST(:tenant_id AS uuid)
                   AND p.school_year_id = :year_id
                   AND p.class_id       = :class_id
                   AND p.is_active
                   AND (CAST(:subject_id AS BIGINT) IS NULL
                        OR p.subject_id = :subject_id)
                 ORDER BY sm.subject_name NULLS LAST, p.plan_seq
            """),
            {
                "tenant_id": self.caller.tenant_id,
                "year_id": year.school_year_id,
                "class_id": class_id,
                "subject_id": subject_id,
                "as_of": as_of,
            },
        ).mappings().all()

        # Sub-topics for lesson plans saved without a syllabus plan_id. They
        # belong to the subject but to no chapter, so they are counted once per
        # subject and reported separately rather than dropped: before this
        # release every item was written this way.
        loose = {
            row["subject_id"]: row
            for row in self.db.execute(
                text("""
                    SELECT i.subject_id,
                           COUNT(DISTINCT i.item_id) AS total,
                           COUNT(DISTINCT d.item_id) AS done
                      FROM public.lesson_plan_items i
                      LEFT JOIN public.daily_marking_item_logs d
                             ON d.tenant_id = i.tenant_id
                            AND d.item_id   = i.item_id
                            AND d.is_completed
                            AND d.log_date <= :as_of
                     WHERE i.tenant_id = CAST(:tenant_id AS uuid)
                       AND i.class_id  = :class_id
                       AND i.item_type = 'subtopic'
                       AND i.plan_id IS NULL
                     GROUP BY i.subject_id
                """),
                {
                    "tenant_id": self.caller.tenant_id,
                    "class_id": class_id,
                    "as_of": as_of,
                },
            ).mappings().all()
        }

        subjects: dict[int, dict] = {}

        for row in rows:
            complete = is_fully_taught(
                row["planned_periods"], row["taught_periods"]
            )
            sub_total = row["subtopics_total"]
            sub_done = row["subtopics_done"]
            sub_percent = (
                round(100 * sub_done / sub_total) if sub_total else None
            )

            chapter = {
                "plan_id": row["plan_id"],
                "plan_seq": row["plan_seq"],
                "topic_name": row["topic_name"],
                "chapter_id": row["chapter_id"],
                "planned_periods": row["planned_periods"],
                "taught_periods": row["taught_periods"],
                "partly_periods": row["partly_periods"],
                "not_taken_periods": row["not_taken_periods"],
                "target_end_date": row["target_end_date"],
                "is_complete": complete,
                "is_overdue": bool(
                    row["target_end_date"]
                    and row["target_end_date"] < as_of
                    and not complete
                ),
                "subtopics_total": sub_total,
                "subtopics_done": sub_done,
                "subtopic_percent": sub_percent,
                # Only ever raised where there is a sub-topic list to judge it
                # against. No list is silence, not a pass and not a failure.
                "audit_flag": bool(
                    complete and sub_total and sub_done < sub_total
                ),
            }

            bucket = subjects.setdefault(row["subject_id"], {
                "subject_id": row["subject_id"],
                "subject_name": row["subject_name"],
                "planned_chapters": 0,
                "completed_chapters": 0,
                "planned_periods": 0,
                "taught_periods": 0,
                "partly_periods": 0,
                "not_taken_periods": 0,
                "subtopics_total": 0,
                "subtopics_done": 0,
                "chapters": [],
            })

            bucket["planned_chapters"] += 1
            bucket["completed_chapters"] += 1 if complete else 0
            bucket["planned_periods"] += row["planned_periods"] or 0
            bucket["taught_periods"] += row["taught_periods"]
            bucket["partly_periods"] += row["partly_periods"]
            bucket["not_taken_periods"] += row["not_taken_periods"]
            bucket["subtopics_total"] += sub_total
            bucket["subtopics_done"] += sub_done
            bucket["chapters"].append(chapter)

        for subject_key, bucket in subjects.items():
            extra = loose.get(subject_key)
            bucket["subtopics_unlinked"] = extra["total"] if extra else 0
            if extra:
                bucket["subtopics_total"] += extra["total"]
                bucket["subtopics_done"] += extra["done"]

            # Chapters completed over chapters planned, banded by the same
            # thresholds the coverage grid uses.
            bucket["percent"] = percent_of(
                bucket["completed_chapters"], bucket["planned_chapters"]
            )
            bucket["status"] = coverage_status(bucket["percent"])
            bucket["subtopic_percent"] = (
                round(100 * bucket["subtopics_done"] / bucket["subtopics_total"])
                if bucket["subtopics_total"] else None
            )

        identity = self.db.execute(
            text("""
                SELECT class_name, section_name
                  FROM public.class_master
                 WHERE tenant_id = CAST(:tenant_id AS uuid)
                   AND class_id  = :class_id
            """),
            {"tenant_id": self.caller.tenant_id, "class_id": class_id},
        ).mappings().first()

        return {
            "as_of_date": as_of,
            "class_id": class_id,
            "class_name": identity["class_name"] if identity else None,
            # Echoed back, not applied: syllabus_plan is held per class, not
            # per section, so every section of a class shares one plan. Saying
            # which section was asked for is honest; filtering by it would
            # suggest a distinction the data does not make.
            "section": section or (identity["section_name"] if identity else None),
            "subjects": sorted(
                subjects.values(),
                key=lambda s: (s["subject_name"] or ""),
            ),
        }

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