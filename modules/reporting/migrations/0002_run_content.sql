-- reporting: run content
--
-- Generated from modules/reporting/metadata by `erp db revision reporting`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- What a run was asked for and what its file shows moves to a table without
-- change history (#524). An expired run has none. Why a run failed is kept as a
-- code from now on, so a failure of before only says that it failed.

SET LOCAL lock_timeout = '5s';

ALTER TABLE reporting.report_run DROP CONSTRAINT ck_report_run_definition_object;

ALTER TABLE reporting.report_run DROP CONSTRAINT ck_report_run_params_object;

ALTER TABLE reporting.report_run DROP CONSTRAINT ck_report_run_shown_object;

ALTER TABLE reporting.report_run DROP CONSTRAINT ck_report_run_target;

CREATE TABLE reporting.run_content (
    tenant_id UUID NOT NULL,
    run_id UUID NOT NULL,
    params JSONB DEFAULT '{}' NOT NULL,
    definition JSONB DEFAULT '{}' NOT NULL,
    shown JSONB DEFAULT '{}' NOT NULL,
    failure JSONB,
    CONSTRAINT run_content_pkey PRIMARY KEY (tenant_id, run_id),
    CONSTRAINT ck_run_content_definition_object CHECK (jsonb_typeof(definition) = 'object'),
    CONSTRAINT ck_run_content_params_object CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT ck_run_content_shown_object CHECK (jsonb_typeof(shown) = 'object')
);

INSERT INTO reporting.run_content (tenant_id, run_id, params, definition, shown)
SELECT tenant_id, id, params, definition, shown
FROM reporting.report_run
WHERE status <> 'expired';

ALTER TABLE reporting.report_run DROP COLUMN error;

ALTER TABLE reporting.report_run DROP COLUMN definition;

ALTER TABLE reporting.report_run DROP COLUMN params;

ALTER TABLE reporting.report_run DROP COLUMN shown;

ALTER TABLE reporting.report_run ADD CONSTRAINT ck_report_run_target CHECK (report_id IS NULL OR query_name IS NULL);

CREATE INDEX ix_report_run_requester ON reporting.report_run (tenant_id, requested_by, created_at DESC, id DESC);
