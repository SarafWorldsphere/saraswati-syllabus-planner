"""The current topic is the first active plan row, in teaching order, that is not fully taught.

When is a chapter fully taught? Visala's rule: when every sub-topic on its
checklist has been ticked in Daily Marking. The checklist is the lesson plan's
sub-topics for that chapter (lesson_plan_items with this plan_id, written by
the faculty module), and a tick is a daily_marking_item_logs row.

A chapter with no checklist yet (no lesson plan saved for it) falls back to the
period count: fully taught once the periods marked taught reach
planned_periods. A null planned_periods is fully taught by a single taught
mark. partly and not_taken do not finish the topic.

Periods stay as information either way. A teacher who finishes the checklist
in fewer periods than planned is done; one who needs more is not.
"""

from sqlalchemy import text


def is_fully_taught(
    planned_periods: int | None,
    taught_periods: int,
    subtopics_total: int = 0,
    subtopics_done: int = 0,
) -> bool:
    if subtopics_total:
        return subtopics_done >= subtopics_total
    if not planned_periods:
        return taught_periods >= 1
    return taught_periods >= planned_periods


def checklist_counts(db, tenant_id, plan_ids) -> dict[int, tuple[int, int]]:
    """
    {plan_id: (sub-topics, sub-topics ticked)} for the given syllabus plans.

    DISTINCT on both sides: an item ticked in several periods has several log
    rows. A plan with no sub-topics is absent from the result, which
    is_fully_taught reads as "use the period count". If the faculty tables are
    missing (a planner database without the faculty module) every plan falls
    back to periods.
    """
    ids = sorted({int(p) for p in plan_ids if p is not None})
    if not ids:
        return {}
    try:
        with db.begin_nested():
            rows = db.execute(
                text("""
                    SELECT i.plan_id,
                           COUNT(DISTINCT i.item_id) AS total,
                           COUNT(DISTINCT d.item_id) AS done
                      FROM public.lesson_plan_items i
                      LEFT JOIN public.daily_marking_item_logs d
                             ON d.tenant_id = i.tenant_id
                            AND d.item_id   = i.item_id
                            AND d.is_completed
                     WHERE i.tenant_id = CAST(:tenant_id AS uuid)
                       AND i.plan_id = ANY(:ids)
                       AND i.item_type = 'subtopic'
                     GROUP BY i.plan_id
                """),
                {"tenant_id": str(tenant_id), "ids": ids},
            ).all()
    except Exception:
        return {}
    return {int(plan_id): (int(total), int(done)) for plan_id, total, done in rows}


def first_open(
    plans: list,
    taught_by_plan: dict[int, int],
    checklist: dict[int, tuple[int, int]] | None = None,
):
    """plans are already ordered by plan_seq. Each item has plan_id, planned_periods, is_active."""
    checklist = checklist or {}
    for plan in plans:
        if not plan.is_active:
            continue
        taught = taught_by_plan.get(plan.plan_id, 0)
        total, done = checklist.get(plan.plan_id, (0, 0))
        if not is_fully_taught(plan.planned_periods, taught, total, done):
            return plan
    return None
