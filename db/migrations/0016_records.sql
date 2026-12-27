-- core: records
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE TABLE core.record (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT NOT NULL,
    docstatus SMALLINT DEFAULT 0 NOT NULL,
    workflow_state TEXT,
    owner_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID,
    modified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    modified_by UUID,
    version INTEGER DEFAULT 1 NOT NULL,
    custom JSONB DEFAULT '{}' NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    entity_id UUID NOT NULL,
    text_1 TEXT,
    text_2 TEXT,
    text_3 TEXT,
    text_4 TEXT,
    text_5 TEXT,
    text_6 TEXT,
    text_7 TEXT,
    text_8 TEXT,
    number_1 NUMERIC,
    number_2 NUMERIC,
    number_3 NUMERIC,
    number_4 NUMERIC,
    number_5 NUMERIC,
    number_6 NUMERIC,
    date_1 DATE,
    date_2 DATE,
    date_3 DATE,
    date_4 DATE,
    moment_1 TIMESTAMP WITH TIME ZONE,
    moment_2 TIMESTAMP WITH TIME ZONE,
    link_1 UUID,
    link_2 UUID,
    link_3 UUID,
    link_4 UUID,
    link_5 UUID,
    link_6 UUID,
    link_7 UUID,
    link_8 UUID,
    unique_1 TEXT,
    unique_2 TEXT,
    unique_3 TEXT,
    CONSTRAINT pk_record PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_record_custom CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT ck_record_docstatus CHECK (docstatus IN (0, 1, 2))
)
 PARTITION BY HASH (tenant_id);

CREATE TABLE core.record_row (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT,
    docstatus SMALLINT DEFAULT 0 NOT NULL,
    workflow_state TEXT,
    owner_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID,
    modified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    modified_by UUID,
    version INTEGER DEFAULT 1 NOT NULL,
    custom JSONB DEFAULT '{}' NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    parent_id UUID NOT NULL,
    parent_field TEXT NOT NULL,
    idx INTEGER DEFAULT 0 NOT NULL,
    entity_id UUID NOT NULL,
    text_1 TEXT,
    text_2 TEXT,
    text_3 TEXT,
    text_4 TEXT,
    text_5 TEXT,
    text_6 TEXT,
    text_7 TEXT,
    text_8 TEXT,
    number_1 NUMERIC,
    number_2 NUMERIC,
    number_3 NUMERIC,
    number_4 NUMERIC,
    number_5 NUMERIC,
    number_6 NUMERIC,
    date_1 DATE,
    date_2 DATE,
    date_3 DATE,
    date_4 DATE,
    moment_1 TIMESTAMP WITH TIME ZONE,
    moment_2 TIMESTAMP WITH TIME ZONE,
    link_1 UUID,
    link_2 UUID,
    link_3 UUID,
    link_4 UUID,
    link_5 UUID,
    link_6 UUID,
    link_7 UUID,
    link_8 UUID,
    unique_1 TEXT,
    unique_2 TEXT,
    unique_3 TEXT,
    CONSTRAINT pk_record_row PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_record_row_custom CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT ck_record_row_docstatus CHECK (docstatus IN (0, 1, 2))
)
 PARTITION BY HASH (tenant_id);

CREATE TABLE meta.custom_entity (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    key TEXT NOT NULL,
    draft JSONB,
    draft_permissions JSONB DEFAULT '[]' NOT NULL,
    draft_version INTEGER DEFAULT 1 NOT NULL,
    draft_modified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    draft_modified_by UUID,
    applied_version INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID,
    CONSTRAINT pk_custom_entity PRIMARY KEY (tenant_id, id),
    CONSTRAINT ck_custom_entity_key CHECK (key ~ '^custom[.][A-Z][A-Za-z0-9]*$'),
    CONSTRAINT uq_custom_entity_tenant_key UNIQUE (tenant_id, key)
);

CREATE TABLE meta.custom_entity_copy (
    tenant_id UUID NOT NULL,
    entity_id UUID NOT NULL,
    column_name TEXT NOT NULL,
    fieldname TEXT NOT NULL,
    value_type TEXT NOT NULL,
    is_complete BOOLEAN DEFAULT FALSE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_custom_entity_copy PRIMARY KEY (tenant_id, entity_id, column_name)
);

CREATE TABLE meta.custom_entity_version (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    entity_id UUID NOT NULL,
    version INTEGER NOT NULL,
    definition JSONB NOT NULL,
    permissions JSONB DEFAULT '[]' NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    applied_by UUID,
    CONSTRAINT pk_custom_entity_version PRIMARY KEY (tenant_id, entity_id, version)
);

CREATE INDEX ix_record_date_1 ON core.record (tenant_id, entity_id, date_1, id) WHERE date_1 IS NOT NULL;

CREATE INDEX ix_record_date_2 ON core.record (tenant_id, entity_id, date_2, id) WHERE date_2 IS NOT NULL;

CREATE INDEX ix_record_date_3 ON core.record (tenant_id, entity_id, date_3, id) WHERE date_3 IS NOT NULL;

CREATE INDEX ix_record_date_4 ON core.record (tenant_id, entity_id, date_4, id) WHERE date_4 IS NOT NULL;

CREATE INDEX ix_record_link_1 ON core.record (tenant_id, entity_id, link_1, id) WHERE link_1 IS NOT NULL;

CREATE INDEX ix_record_link_2 ON core.record (tenant_id, entity_id, link_2, id) WHERE link_2 IS NOT NULL;

CREATE INDEX ix_record_link_3 ON core.record (tenant_id, entity_id, link_3, id) WHERE link_3 IS NOT NULL;

CREATE INDEX ix_record_link_4 ON core.record (tenant_id, entity_id, link_4, id) WHERE link_4 IS NOT NULL;

CREATE INDEX ix_record_link_5 ON core.record (tenant_id, entity_id, link_5, id) WHERE link_5 IS NOT NULL;

CREATE INDEX ix_record_link_6 ON core.record (tenant_id, entity_id, link_6, id) WHERE link_6 IS NOT NULL;

CREATE INDEX ix_record_link_7 ON core.record (tenant_id, entity_id, link_7, id) WHERE link_7 IS NOT NULL;

CREATE INDEX ix_record_link_8 ON core.record (tenant_id, entity_id, link_8, id) WHERE link_8 IS NOT NULL;

CREATE INDEX ix_record_modified ON core.record (tenant_id, entity_id, modified_at DESC, id) WHERE deleted_at IS NULL;

CREATE INDEX ix_record_moment_1 ON core.record (tenant_id, entity_id, moment_1, id) WHERE moment_1 IS NOT NULL;

CREATE INDEX ix_record_moment_2 ON core.record (tenant_id, entity_id, moment_2, id) WHERE moment_2 IS NOT NULL;

CREATE INDEX ix_record_number_1 ON core.record (tenant_id, entity_id, number_1, id) WHERE number_1 IS NOT NULL;

CREATE INDEX ix_record_number_2 ON core.record (tenant_id, entity_id, number_2, id) WHERE number_2 IS NOT NULL;

CREATE INDEX ix_record_number_3 ON core.record (tenant_id, entity_id, number_3, id) WHERE number_3 IS NOT NULL;

CREATE INDEX ix_record_number_4 ON core.record (tenant_id, entity_id, number_4, id) WHERE number_4 IS NOT NULL;

CREATE INDEX ix_record_number_5 ON core.record (tenant_id, entity_id, number_5, id) WHERE number_5 IS NOT NULL;

CREATE INDEX ix_record_number_6 ON core.record (tenant_id, entity_id, number_6, id) WHERE number_6 IS NOT NULL;

CREATE INDEX ix_record_text_1 ON core.record (tenant_id, entity_id, text_1, id) WHERE text_1 IS NOT NULL;

CREATE INDEX ix_record_text_2 ON core.record (tenant_id, entity_id, text_2, id) WHERE text_2 IS NOT NULL;

CREATE INDEX ix_record_text_3 ON core.record (tenant_id, entity_id, text_3, id) WHERE text_3 IS NOT NULL;

CREATE INDEX ix_record_text_4 ON core.record (tenant_id, entity_id, text_4, id) WHERE text_4 IS NOT NULL;

CREATE INDEX ix_record_text_5 ON core.record (tenant_id, entity_id, text_5, id) WHERE text_5 IS NOT NULL;

CREATE INDEX ix_record_text_6 ON core.record (tenant_id, entity_id, text_6, id) WHERE text_6 IS NOT NULL;

CREATE INDEX ix_record_text_7 ON core.record (tenant_id, entity_id, text_7, id) WHERE text_7 IS NOT NULL;

CREATE INDEX ix_record_text_8 ON core.record (tenant_id, entity_id, text_8, id) WHERE text_8 IS NOT NULL;

CREATE UNIQUE INDEX ux_record_name ON core.record (tenant_id, entity_id, name);

CREATE UNIQUE INDEX ux_record_unique_1 ON core.record (tenant_id, entity_id, unique_1) WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX ux_record_unique_2 ON core.record (tenant_id, entity_id, unique_2) WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX ux_record_unique_3 ON core.record (tenant_id, entity_id, unique_3) WHERE deleted_at IS NULL;

CREATE INDEX ix_record_row_date_1 ON core.record_row (tenant_id, entity_id, date_1, id) WHERE date_1 IS NOT NULL;

CREATE INDEX ix_record_row_date_2 ON core.record_row (tenant_id, entity_id, date_2, id) WHERE date_2 IS NOT NULL;

CREATE INDEX ix_record_row_date_3 ON core.record_row (tenant_id, entity_id, date_3, id) WHERE date_3 IS NOT NULL;

CREATE INDEX ix_record_row_date_4 ON core.record_row (tenant_id, entity_id, date_4, id) WHERE date_4 IS NOT NULL;

CREATE INDEX ix_record_row_link_1 ON core.record_row (tenant_id, entity_id, link_1, id) WHERE link_1 IS NOT NULL;

CREATE INDEX ix_record_row_link_2 ON core.record_row (tenant_id, entity_id, link_2, id) WHERE link_2 IS NOT NULL;

CREATE INDEX ix_record_row_link_3 ON core.record_row (tenant_id, entity_id, link_3, id) WHERE link_3 IS NOT NULL;

CREATE INDEX ix_record_row_link_4 ON core.record_row (tenant_id, entity_id, link_4, id) WHERE link_4 IS NOT NULL;

CREATE INDEX ix_record_row_link_5 ON core.record_row (tenant_id, entity_id, link_5, id) WHERE link_5 IS NOT NULL;

CREATE INDEX ix_record_row_link_6 ON core.record_row (tenant_id, entity_id, link_6, id) WHERE link_6 IS NOT NULL;

CREATE INDEX ix_record_row_link_7 ON core.record_row (tenant_id, entity_id, link_7, id) WHERE link_7 IS NOT NULL;

CREATE INDEX ix_record_row_link_8 ON core.record_row (tenant_id, entity_id, link_8, id) WHERE link_8 IS NOT NULL;

CREATE INDEX ix_record_row_moment_1 ON core.record_row (tenant_id, entity_id, moment_1, id) WHERE moment_1 IS NOT NULL;

CREATE INDEX ix_record_row_moment_2 ON core.record_row (tenant_id, entity_id, moment_2, id) WHERE moment_2 IS NOT NULL;

CREATE INDEX ix_record_row_number_1 ON core.record_row (tenant_id, entity_id, number_1, id) WHERE number_1 IS NOT NULL;

CREATE INDEX ix_record_row_number_2 ON core.record_row (tenant_id, entity_id, number_2, id) WHERE number_2 IS NOT NULL;

CREATE INDEX ix_record_row_number_3 ON core.record_row (tenant_id, entity_id, number_3, id) WHERE number_3 IS NOT NULL;

CREATE INDEX ix_record_row_number_4 ON core.record_row (tenant_id, entity_id, number_4, id) WHERE number_4 IS NOT NULL;

CREATE INDEX ix_record_row_number_5 ON core.record_row (tenant_id, entity_id, number_5, id) WHERE number_5 IS NOT NULL;

CREATE INDEX ix_record_row_number_6 ON core.record_row (tenant_id, entity_id, number_6, id) WHERE number_6 IS NOT NULL;

CREATE INDEX ix_record_row_parent ON core.record_row (tenant_id, entity_id, parent_id, parent_field, idx);

CREATE INDEX ix_record_row_text_1 ON core.record_row (tenant_id, entity_id, text_1, id) WHERE text_1 IS NOT NULL;

CREATE INDEX ix_record_row_text_2 ON core.record_row (tenant_id, entity_id, text_2, id) WHERE text_2 IS NOT NULL;

CREATE INDEX ix_record_row_text_3 ON core.record_row (tenant_id, entity_id, text_3, id) WHERE text_3 IS NOT NULL;

CREATE INDEX ix_record_row_text_4 ON core.record_row (tenant_id, entity_id, text_4, id) WHERE text_4 IS NOT NULL;

CREATE INDEX ix_record_row_text_5 ON core.record_row (tenant_id, entity_id, text_5, id) WHERE text_5 IS NOT NULL;

CREATE INDEX ix_record_row_text_6 ON core.record_row (tenant_id, entity_id, text_6, id) WHERE text_6 IS NOT NULL;

CREATE INDEX ix_record_row_text_7 ON core.record_row (tenant_id, entity_id, text_7, id) WHERE text_7 IS NOT NULL;

CREATE INDEX ix_record_row_text_8 ON core.record_row (tenant_id, entity_id, text_8, id) WHERE text_8 IS NOT NULL;

CREATE UNIQUE INDEX ux_record_row_unique_1 ON core.record_row (tenant_id, entity_id, unique_1) WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX ux_record_row_unique_2 ON core.record_row (tenant_id, entity_id, unique_2) WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX ux_record_row_unique_3 ON core.record_row (tenant_id, entity_id, unique_3) WHERE deleted_at IS NULL;

ALTER TABLE core.record ADD CONSTRAINT fk_record_entity_id FOREIGN KEY(tenant_id, entity_id) REFERENCES meta.custom_entity (tenant_id, id) ON DELETE NO ACTION;

ALTER TABLE core.record ADD CONSTRAINT fk_record_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.record_row ADD CONSTRAINT fk_record_row_entity_id FOREIGN KEY(tenant_id, entity_id) REFERENCES meta.custom_entity (tenant_id, id) ON DELETE NO ACTION;

ALTER TABLE core.record_row ADD CONSTRAINT fk_record_row_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.custom_entity ADD CONSTRAINT fk_custom_entity_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE meta.custom_entity ADD CONSTRAINT fk_custom_entity_draft_modified_by FOREIGN KEY(draft_modified_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE meta.custom_entity ADD CONSTRAINT fk_custom_entity_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.custom_entity_copy ADD CONSTRAINT fk_custom_entity_copy_entity_id FOREIGN KEY(tenant_id, entity_id) REFERENCES meta.custom_entity (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE meta.custom_entity_copy ADD CONSTRAINT fk_custom_entity_copy_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.custom_entity_version ADD CONSTRAINT fk_custom_entity_version_applied_by FOREIGN KEY(applied_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE meta.custom_entity_version ADD CONSTRAINT fk_custom_entity_version_entity_id FOREIGN KEY(tenant_id, entity_id) REFERENCES meta.custom_entity (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE meta.custom_entity_version ADD CONSTRAINT fk_custom_entity_version_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

-- HAND-WRITTEN: the partitions, which no definition holds (ADR 0016).
DO $$
DECLARE
  shared text;
BEGIN
  FOREACH shared IN ARRAY ARRAY['record', 'record_row'] LOOP
    FOR part IN 0..31 LOOP
      EXECUTE format(
        'CREATE TABLE core.%I PARTITION OF core.%I FOR VALUES WITH (MODULUS 32, REMAINDER %s)',
        shared || '_p' || lpad(part::text, 2, '0'), shared, part);
    END LOOP;
  END LOOP;
END $$;
