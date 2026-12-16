"""A teacher's request to change a period she already marked on an earlier day.

Daily Marking is editable on the day it is marked. After that a saved period
is read-only: the teacher asks, the headmaster approves or rejects, and an
approval opens that one period for 24 hours. The row is the audit trail —
who asked, why, who decided, when, and when the change was actually saved.

status is pending, approved, or rejected. An approved row whose
unlocked_until has passed is simply closed again; that is not a column.
"""

from sqlalchemy import BigInteger, Column, Date, DateTime, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID

from app.db.session import Base


class MarkingCorrection(Base):
    __tablename__ = "marking_correction"

    correction_id = Column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id = Column(UUID(as_uuid=False), nullable=False, index=True)
    teacher_id = Column(String(50), nullable=False)
    class_id = Column(BigInteger, nullable=False)
    subject_id = Column(BigInteger, nullable=True)
    log_date = Column(Date, nullable=False)
    period_no = Column(Integer, nullable=False)
    reason = Column(String(500), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    requested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_by = Column(String(50), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decision_note = Column(String(300), nullable=True)
    unlocked_until = Column(DateTime(timezone=True), nullable=True)
    # Set when the teacher saves the period while it is unlocked.
    used_at = Column(DateTime(timezone=True), nullable=True)
