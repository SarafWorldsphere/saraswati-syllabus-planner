"""School year, the syllabus plan, the teaching log, and coverage."""

from datetime import date, datetime
from typing import Optional

from pydantic import Field

from app.schemas.common import ApiModel


class SchoolYearCreate(ApiModel):
    board_id: int
    calendar_id: int
    academic_year: str = Field(max_length=9)
    start_date: date
    end_date: date


class SchoolYearOut(SchoolYearCreate):
    school_year_id: int
    board_name: Optional[str] = None
    calendar_name: Optional[str] = None
    is_active: bool


class HolidayCreate(ApiModel):
    holiday_date: date
    reason: str = Field(max_length=150)


class HolidayOut(HolidayCreate):
    holiday_id: int


class PlanGenerate(ApiModel):
    class_id: Optional[int] = None
    subject_id: Optional[int] = None


class PlanGenerateResult(ApiModel):
    created: int
    skipped: int


class PlanCreate(ApiModel):
    class_id: int
    subject_id: int
    block_id: int
    topic_name: str = Field(max_length=300)
    chapter_id: Optional[int] = None
    planned_periods: Optional[int] = None
    plan_seq: int


class PlanPatch(ApiModel):
    # Required so a stale editor cannot overwrite a newer version.
    version_no: int
    chapter_id: Optional[int] = None
    planned_periods: Optional[int] = None
    plan_seq: Optional[int] = None
    is_active: Optional[bool] = None


class PlanOut(ApiModel):
    plan_id: int
    class_id: int
    subject_id: int
    syllabus_item_id: Optional[int]
    chapter_id: Optional[int]
    topic_name: str
    planned_periods: Optional[int]
    plan_seq: int
    is_active: bool
    source: str
    version_no: int
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime
    block_name: Optional[str] = None
    # The window the school's calendar gives this topic, from its segments'
    # calendar blocks: the first block's start_date and the LAST block's
    # end_date, so a topic split across two months is due at the end of the
    # second. Read only — the calendar owns them, not the plan row.
    #
    # Optional because a plan row need not have segments yet: add_admin_topic
    # creates one with none until it is placed in a block.
    target_start_date: Optional[date] = None
    target_end_date: Optional[date] = None
    suggested_chapter_id: Optional[int] = None
    suggested_chapter_name: Optional[str] = None
    # Filled by /syllabus-plan/mine only: how far the class has got with this
    # topic, so the faculty screens can show done / in progress / not started.
    taught_periods: Optional[int] = None
    partly_periods: Optional[int] = None
    progress: Optional[str] = None  # done | in_progress | not_started


class AuditOut(ApiModel):
    audit_id: int
    plan_id: int
    version_no: int
    action: str
    changed_by: str
    changed_at: datetime
    changes: str


class TeachingEntry(ApiModel):
    period_no: int
    class_id: int
    subject_id: int
    plan_id: Optional[int] = None
    status: str
    remarks: Optional[str] = None


class TeachingDay(ApiModel):
    log_date: date
    entries: list[TeachingEntry]


class TeachingLogOut(ApiModel):
    log_id: Optional[int]
    log_date: date
    period_no: int
    class_id: int
    subject_id: int
    # The names behind those two ids. Without them the only labels a client
    # could build were "Class 32" and "Subject 83" — the school's own primary
    # keys, shown to a teacher who has no way to read them. Optional because a
    # syllabus database need not carry class_master or subject_master, and an
    # activity slot (Games, Yoga) has a name on the timetable but no
    # subject_master row at all.
    class_name: Optional[str] = None
    subject_name: Optional[str] = None
    plan_id: Optional[int]
    topic_name: Optional[str]
    status: Optional[str]
    remarks: Optional[str] = None
    teacher_id: Optional[str] = None
    # period_no counts breaks (P11 is the 7th teaching period at SSS), so the
    # screen shows the school's own label from period_master instead.
    period_label: Optional[str] = None
    # Daily Marking lock. A period saved on an earlier day is locked until
    # the headmaster approves a correction; unlocked_until is that window.
    locked: bool = False
    correction_id: Optional[int] = None
    correction_status: Optional[str] = None
    unlocked_until: Optional[datetime] = None


class TodayOut(ApiModel):
    log_date: date
    is_working_day: bool
    items: list[TeachingLogOut]
    total: int



class CoverageTeacher(ApiModel):
    teacher_id: str
    teacher_name: Optional[str] = None


class CoverageRow(ApiModel):
    class_id: int
    class_name: Optional[str] = None

    subject_id: int
    subject_name: Optional[str] = None

    teacher_id: Optional[str] = None
    teacher_name: Optional[str] = None

    assigned_teachers: list[CoverageTeacher] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)

    planned_topics: int
    covered_topics: int
    percent: int
    status: str

    against_board: int
    admin_approved: int

    block_id: Optional[int] = None
    block_name: Optional[str] = None



class CoverageTopic(ApiModel):
    plan_id: int
    topic_name: str
    planned_periods: Optional[int]
    periods_used: int
    status: str
    last_taught_on: Optional[date]


class CoverageDetail(CoverageRow):
    topics: list[CoverageTopic]


# ── Subject-wise and chapter-wise completion, as of a date ───────────────────
#
# The coverage grid above answers "which teacher is behind". This answers
# "where has this class actually reached", chapter by chapter, on a date the
# caller chooses. Both read the same tables and use the same definitions of
# covered and of status — see CoverageService.


class DailyLogEntry(ApiModel):
    """One period as the teacher marked it in Daily Marking."""
    log_id: int
    log_date: date
    period_no: int
    status: str
    remarks: Optional[str] = None
    plan_id: Optional[int] = None
    topic_name: Optional[str] = None
    teacher_id: str
    teacher_name: Optional[str] = None
    # Sub-topics ticked in this period, and extra periods (workbook, review…)
    # ticked in it, kept apart so the headmaster can tell them apart.
    ticked: list[str] = []
    extras_ticked: list[str] = []


class SubtopicState(ApiModel):
    item_text: str
    done_on: Optional[date] = None


class DailyLog(ApiModel):
    entries: list[DailyLogEntry] = []
    # Only filled when one chapter (plan_id) is asked for.
    subtopics: list[SubtopicState] = []
    # Extra periods planned for the chapter in the Lesson Planner, and when each was done.
    extras: list[SubtopicState] = []


class CompletionChapter(ApiModel):
    plan_id: int
    plan_seq: int
    topic_name: str
    # Null on most rows: the school's chapter master is only partly matched to
    # the board's topics. The topic name is the reliable label, not this.
    chapter_id: Optional[int] = None

    planned_periods: Optional[int] = None
    taught_periods: int = 0
    partly_periods: int = 0
    not_taken_periods: int = 0

    # From the topic's segments: the last calendar block's end_date.
    target_end_date: Optional[date] = None

    is_complete: bool = False
    # Past its target date and still not fully taught, as at as_of_date.
    is_overdue: bool = False

    # Sub-topics the teacher ticked in Daily Marking, for THIS chapter.
    # Only lesson plans saved with a syllabus plan_id can be counted here;
    # see `subtopics_unlinked` on the subject for the ones that cannot.
    subtopics_total: int = 0
    subtopics_done: int = 0
    subtopic_percent: Optional[int] = None

    # Marked fully taught, yet the sub-topic list is not finished. Not an
    # accusation — a plan can be covered without every bullet ticked — but it
    # is the pair a headmaster asked to be able to see.
    audit_flag: bool = False


class CompletionSubject(ApiModel):
    subject_id: int
    subject_name: Optional[str] = None

    planned_chapters: int = 0
    completed_chapters: int = 0

    planned_periods: int = 0
    taught_periods: int = 0
    partly_periods: int = 0
    not_taken_periods: int = 0

    # Chapters completed over chapters planned, and the shared 90/70 banding.
    percent: int = 0
    status: str = "critical"

    # Every sub-topic for this class and subject, linked to a chapter or not.
    subtopics_total: int = 0
    subtopics_done: int = 0
    subtopic_percent: Optional[int] = None
    # Sub-topics belonging to lesson plans saved without a syllabus plan_id.
    # They count towards the subject but cannot be shown against a chapter, so
    # the screen can say so rather than appearing to lose them.
    subtopics_unlinked: int = 0

    chapters: list[CompletionChapter] = Field(default_factory=list)


class CompletionReport(ApiModel):
    as_of_date: date
    class_id: int
    class_name: Optional[str] = None
    section: Optional[str] = None
    subjects: list[CompletionSubject] = Field(default_factory=list)


class CoveredTopic(ApiModel):
    plan_id: int
    topic_name: str
    chapter_id: Optional[int]
    covered_on: Optional[date]


class AlertOut(ApiModel):
    alert_id: int
    teacher_id: str
    alert_type: str = "not_marking"
    first_missed_date: date
    missed_days: int
    status: str
    raised_at: datetime


class CorrectionRequest(ApiModel):
    class_id: int
    log_date: date
    period_no: int
    reason: str


class CorrectionDecision(ApiModel):
    status: str
    note: Optional[str] = None


class CorrectionOut(ApiModel):
    correction_id: int
    teacher_id: str
    teacher_name: Optional[str] = None
    class_id: int
    class_name: Optional[str] = None
    subject_id: Optional[int] = None
    subject_name: Optional[str] = None
    log_date: date
    period_no: int
    # What the period is marked as right now, so the headmaster sees what would change.
    current_status: Optional[str] = None
    reason: str
    status: str
    requested_at: datetime
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    decision_note: Optional[str] = None
    unlocked_until: Optional[datetime] = None
    is_open: bool = False
    used_at: Optional[datetime] = None


class AlertPatch(ApiModel):
    status: str
    closed_reason: Optional[str] = None


class CurrentLessonRequest(ApiModel):
    class_id: int
    subject_id: int


class CurrentLessonOut(ApiModel):
    plan_id: int
    topic_name: str
    # The chapter the plan row is matched to, and where it is taught. The
    # lesson planner's "Use this" fills its class, subject and chapter boxes
    # from these; without them it could only say "chapter not matched".
    chapter_id: Optional[int] = None
    class_id: Optional[int] = None
    subject_id: Optional[int] = None
    planned_periods: Optional[int]
    version_no: int
    # The calendar window for this topic — see PlanOut above. Optional for
    # the same reason: a plan row need not be placed in a block yet.
    target_start_date: Optional[date] = None
    target_end_date: Optional[date] = None
    # Periods already marked taught or partly against this topic. When it has
    # reached planned_periods, the next period is an extra one.
    periods_used: int = 0
    plan: dict
