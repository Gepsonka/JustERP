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

-- An anonymization finds a copy by the records it names. Older events get the record
-- they are about, and older errors any record. Other records that an older event quotes
-- are not found, and neither are messages that the queues have archived.
UPDATE events.outbox SET records = ARRAY[entity_key || ':' || document_id::TEXT]
WHERE entity_key IS NOT NULL AND document_id IS NOT NULL;

-- An event about no record can quote any, as a new one does.
UPDATE events.outbox SET records = ARRAY['*']
WHERE (entity_key IS NULL OR document_id IS NULL) AND payload <> '{}';

UPDATE events.dead_letters SET records = ARRAY['*'];
