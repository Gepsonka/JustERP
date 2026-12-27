-- core: deleted custom fields
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE TABLE meta.deleted_custom_field (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    target TEXT NOT NULL,
    name TEXT NOT NULL,
    fieldtype TEXT,
    personal_data BOOLEAN DEFAULT FALSE NOT NULL,
    clearing_records BIGINT,
    deleted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_by UUID,
    CONSTRAINT pk_deleted_custom_field PRIMARY KEY (id),
    CONSTRAINT uq_deleted_custom_field_tenant_id_target_name UNIQUE (tenant_id, target, name)
);

CREATE UNIQUE INDEX uq_customization_custom_field_name ON meta.customization (tenant_id, target, (payload ->> 'name')) WHERE kind = 'custom_field';

ALTER TABLE meta.deleted_custom_field ADD CONSTRAINT fk_deleted_custom_field_deleted_by FOREIGN KEY(deleted_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE meta.deleted_custom_field ADD CONSTRAINT fk_deleted_custom_field_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;
