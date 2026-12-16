-- Same as alembic/versions/0003_marking_correction.py, for running by hand with psql.
-- Run as swaispostgres (the app role has no CREATE). Safe to run twice.

CREATE TABLE IF NOT EXISTS marking_correction (
    correction_id   BIGSERIAL PRIMARY KEY,
    tenant_id       UUID         NOT NULL,
    teacher_id      VARCHAR(50)  NOT NULL,
    class_id        BIGINT       NOT NULL,
    subject_id      BIGINT,
    log_date        DATE         NOT NULL,
    period_no       INTEGER      NOT NULL,
    reason          VARCHAR(500) NOT NULL,
    status          VARCHAR(20)  NOT NULL DEFAULT 'pending',
    requested_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    decided_by      VARCHAR(50),
    decided_at      TIMESTAMPTZ,
    decision_note   VARCHAR(300),
    unlocked_until  TIMESTAMPTZ,
    used_at         TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_marking_correction_tenant_id ON marking_correction (tenant_id);
CREATE INDEX IF NOT EXISTS ix_marking_correction_slot
    ON marking_correction (tenant_id, class_id, log_date, period_no);

ALTER TABLE marking_correction ENABLE ROW LEVEL SECURITY;
ALTER TABLE marking_correction FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON marking_correction;
CREATE POLICY tenant_isolation ON marking_correction
    USING (tenant_id = (SELECT platform.current_tenant_id()))
    WITH CHECK (tenant_id = (SELECT platform.current_tenant_id()))
;

-- The faculty API checks this table before saving checklist ticks.
GRANT SELECT, INSERT, UPDATE ON marking_correction TO saraswati_app;
GRANT USAGE, SELECT ON SEQUENCE marking_correction_correction_id_seq TO saraswati_app;
