-- notes: init
--
-- Generated from modules/notes/metadata by `erp db revision notes`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE SCHEMA IF NOT EXISTS notes;

CREATE TABLE notes.note (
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
    title TEXT NOT NULL,
    body TEXT,
    is_pinned BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT note_pkey PRIMARY KEY (id),
    CONSTRAINT note_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT note_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT note_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE INDEX ix_note_tenant_id ON notes.note (tenant_id);

CREATE UNIQUE INDEX ix_note_tenant_id_id ON notes.note (tenant_id, id);

CREATE INDEX ix_note_tenant_id_modified ON notes.note (tenant_id, modified_at DESC, id);
