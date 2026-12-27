-- core: copies of records
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

-- The count of anonymizations moves to a row of its own (issue #568), because other
-- work locks the row of the tenant. Only requests under way compare it: it starts at 0.

SET LOCAL lock_timeout = '5s';

CREATE TABLE core.tenant_erasures (
    tenant_id UUID NOT NULL,
    erasures INTEGER DEFAULT 0 NOT NULL,
    CONSTRAINT pk_tenant_erasures PRIMARY KEY (tenant_id)
);

ALTER TABLE core.tenant DROP COLUMN erasures;

ALTER TABLE events.dead_letters ADD COLUMN records TEXT[] DEFAULT '{}' NOT NULL;

ALTER TABLE events.dead_letters ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE events.outbox ADD COLUMN records TEXT[] DEFAULT '{}' NOT NULL;

ALTER TABLE events.outbox ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE core.tenant_erasures ADD CONSTRAINT fk_tenant_erasures_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

INSERT INTO core.tenant_erasures (tenant_id) SELECT id FROM core.tenant;
