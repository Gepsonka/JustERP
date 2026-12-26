-- core: kernel tables
--
-- Generated from erp_core.kernel by `erp db revision core`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

CREATE TABLE audit.change_log (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    entity TEXT NOT NULL,
    document_id UUID,
    action TEXT NOT NULL,
    diff JSONB DEFAULT '{}' NOT NULL,
    actor UUID,
    request_id TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_change_log PRIMARY KEY (id, created_at)
)
 PARTITION BY RANGE (created_at);

CREATE TABLE core.attachment (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    parent_entity TEXT NOT NULL,
    parent_id UUID,
    field_name TEXT,
    storage_key TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    checksum_sha256 TEXT,
    status TEXT DEFAULT 'pending' NOT NULL,
    uploaded_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    attached_at TIMESTAMP WITH TIME ZONE,
    deleted_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_attachment PRIMARY KEY (id),
    CONSTRAINT ck_attachment_size_bytes CHECK (size_bytes >= 0),
    CONSTRAINT ck_attachment_status CHECK (status IN ('pending', 'attached', 'deleted'))
);

CREATE TABLE core.comment (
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
    reference_entity TEXT NOT NULL,
    reference_id UUID NOT NULL,
    body TEXT NOT NULL,
    mentions JSONB DEFAULT '[]' NOT NULL,
    edited_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT comment_pkey PRIMARY KEY (id),
    CONSTRAINT ck_comment_body_length CHECK (char_length(body) BETWEEN 1 AND 10000),
    CONSTRAINT comment_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT comment_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT comment_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE core.company (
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
    company_name TEXT NOT NULL,
    country TEXT,
    language TEXT,
    currency TEXT,
    CONSTRAINT company_pkey PRIMARY KEY (id),
    CONSTRAINT ck_company_currency_shape CHECK (currency IS NULL OR currency ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_company_language_shape CHECK (language IS NULL OR language ~ '^[A-Za-z]{2,3}(-[A-Za-z]{2,4})?$'),
    CONSTRAINT company_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT company_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT company_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE core.custom_field_index_proposal (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    schema_name TEXT NOT NULL,
    table_name TEXT NOT NULL,
    field_name TEXT NOT NULL,
    fieldtype TEXT NOT NULL,
    est_rows BIGINT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT DEFAULT 'pending' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    decided_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_custom_field_index_proposal PRIMARY KEY (id),
    CONSTRAINT ck_custom_field_index_proposal_status CHECK (status IN ('pending', 'approved', 'rejected', 'created'))
);

CREATE TABLE core.custom_field_index_quota (
    tenant_id UUID NOT NULL,
    max_indexes INTEGER NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_custom_field_index_quota PRIMARY KEY (tenant_id),
    CONSTRAINT ck_custom_field_index_quota_range CHECK (max_indexes > 0 AND max_indexes <= 200)
);

CREATE TABLE core.doc_share (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    entity_key TEXT NOT NULL,
    document_id UUID NOT NULL,
    shared_with_user_id UUID,
    can_write BOOLEAN DEFAULT FALSE NOT NULL,
    can_submit BOOLEAN DEFAULT FALSE NOT NULL,
    can_share BOOLEAN DEFAULT FALSE NOT NULL,
    created_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_doc_share PRIMARY KEY (id),
    CONSTRAINT uq_doc_share_user UNIQUE NULLS NOT DISTINCT (tenant_id, entity_key, document_id, shared_with_user_id)
);

CREATE TABLE core.idempotency_key (
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status_code INTEGER,
    response_body JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + INTERVAL '7 days' NOT NULL,
    CONSTRAINT pk_idempotency_key PRIMARY KEY (tenant_id, user_id, key),
    CONSTRAINT ck_idempotency_key_nonblank CHECK (key <> ''),
    CONSTRAINT ck_idempotency_key_response_complete CHECK ((status_code IS NULL AND response_body IS NULL) OR (status_code IS NOT NULL AND response_body IS NOT NULL))
);

CREATE TABLE core.invitation (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    email TEXT NOT NULL,
    role_ids UUID[] DEFAULT '{}' NOT NULL,
    role_profile_id UUID,
    module_profile_id UUID,
    user_type TEXT DEFAULT 'system' NOT NULL,
    status TEXT DEFAULT 'pending' NOT NULL,
    auth_user_id UUID,
    invited_by UUID,
    expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + INTERVAL '7 days' NOT NULL,
    accepted_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    preexisting_auth_user BOOLEAN DEFAULT FALSE NOT NULL,
    CONSTRAINT pk_invitation PRIMARY KEY (id),
    CONSTRAINT ck_invitation_email_length CHECK (char_length(email) BETWEEN 3 AND 320),
    CONSTRAINT ck_invitation_status CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
    CONSTRAINT ck_invitation_terminal_timestamps CHECK ((status <> 'accepted' OR accepted_at IS NOT NULL) AND (status <> 'revoked' OR revoked_at IS NOT NULL)),
    CONSTRAINT ck_invitation_user_type CHECK (user_type IN ('system', 'portal'))
);

CREATE TABLE core.managed_index (
    index_name TEXT NOT NULL,
    short_name TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    table_name TEXT NOT NULL,
    column_name TEXT,
    field_name TEXT,
    fieldtype TEXT,
    tenant_id UUID,
    stats_name TEXT,
    kind TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    note TEXT,
    CONSTRAINT pk_managed_index PRIMARY KEY (index_name),
    CONSTRAINT ck_managed_index_kind CHECK (kind IN ('field', 'custom')),
    CONSTRAINT ck_managed_index_kind_fields CHECK ((kind = 'field' AND column_name IS NOT NULL AND field_name IS NULL AND tenant_id IS NULL AND fieldtype IS NULL) OR (kind = 'custom' AND column_name IS NULL AND field_name IS NOT NULL AND tenant_id IS NOT NULL AND fieldtype IS NOT NULL))
);

CREATE TABLE core.module_profile (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT NOT NULL,
    blocked_modules TEXT[] DEFAULT '{}' NOT NULL,
    description TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_module_profile PRIMARY KEY (id),
    CONSTRAINT ck_module_profile_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT uq_module_profile_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_module_profile_tenant_id_name UNIQUE (tenant_id, name)
);

CREATE TABLE core.naming_counter (
    tenant_id UUID NOT NULL,
    series_key TEXT NOT NULL,
    last_value BIGINT DEFAULT 1 NOT NULL,
    CONSTRAINT pk_naming_counter PRIMARY KEY (tenant_id, series_key),
    CONSTRAINT ck_naming_counter_last_value CHECK (last_value >= 1)
);

CREATE TABLE core.platform_admin (
    user_id UUID NOT NULL,
    granted_by UUID,
    granted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_platform_admin PRIMARY KEY (user_id)
);

CREATE TABLE core.platform_job (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    operation TEXT NOT NULL,
    module TEXT NOT NULL,
    state TEXT DEFAULT 'queued' NOT NULL,
    requested_by UUID,
    progress JSONB DEFAULT '{}' NOT NULL,
    log TEXT DEFAULT '' NOT NULL,
    error TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_platform_job PRIMARY KEY (id),
    CONSTRAINT ck_platform_job_module_length CHECK (char_length(module) BETWEEN 1 AND 64),
    CONSTRAINT ck_platform_job_operation CHECK (operation IN ('install', 'upgrade', 'uninstall')),
    CONSTRAINT ck_platform_job_progress_object CHECK (jsonb_typeof(progress) = 'object'),
    CONSTRAINT ck_platform_job_state CHECK (state IN ('queued', 'running', 'succeeded', 'failed'))
);

CREATE TABLE core.role (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    desk_access BOOLEAN DEFAULT TRUE NOT NULL,
    CONSTRAINT pk_role PRIMARY KEY (id),
    CONSTRAINT ck_role_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT uq_role_tenant_id_name UNIQUE (tenant_id, name)
);

CREATE TABLE core.role_profile (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_role_profile PRIMARY KEY (id),
    CONSTRAINT ck_role_profile_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT uq_role_profile_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_role_profile_tenant_id_name UNIQUE (tenant_id, name)
);

CREATE TABLE core.role_profile_role (
    tenant_id UUID NOT NULL,
    profile_id UUID NOT NULL,
    role_id UUID NOT NULL,
    CONSTRAINT uq_role_profile_role UNIQUE (profile_id, role_id)
);

CREATE TABLE core.service_account (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    auth_user_id UUID NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    enabled BOOLEAN DEFAULT TRUE NOT NULL,
    scopes JSONB DEFAULT '[]' NOT NULL,
    limits JSONB DEFAULT '[]' NOT NULL,
    granted_by UUID,
    created_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    version INTEGER DEFAULT 1 NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_service_account PRIMARY KEY (id),
    CONSTRAINT ck_service_account_description_length CHECK (char_length(description) <= 500),
    CONSTRAINT ck_service_account_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT uq_service_account_auth_user_id UNIQUE (auth_user_id),
    CONSTRAINT uq_service_account_tenant_id_id UNIQUE (tenant_id, id)
);

CREATE TABLE core.service_account_secret (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    account_id UUID NOT NULL,
    secret_hash TEXT NOT NULL,
    hint TEXT NOT NULL,
    created_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    last_used_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_service_account_secret PRIMARY KEY (id)
);

CREATE TABLE core.tax_settings (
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
    provider TEXT DEFAULT '' NOT NULL,
    CONSTRAINT tax_settings_pkey PRIMARY KEY (id),
    CONSTRAINT tax_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT tax_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT tax_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE core.tenant (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    name TEXT NOT NULL,
    slug TEXT NOT NULL,
    status TEXT DEFAULT 'active' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    modified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    default_language TEXT,
    allowed_languages TEXT[],
    CONSTRAINT pk_tenant PRIMARY KEY (id),
    CONSTRAINT ck_tenant_default_language_allowed CHECK (allowed_languages IS NULL OR default_language = any(allowed_languages)),
    CONSTRAINT ck_tenant_name_length CHECK (char_length(name) BETWEEN 1 AND 200),
    CONSTRAINT ck_tenant_slug_length CHECK (char_length(slug) BETWEEN 2 AND 63),
    CONSTRAINT ck_tenant_status CHECK (status IN ('active', 'suspended')),
    CONSTRAINT uq_tenant_slug UNIQUE (slug)
);

CREATE TABLE core.tenant_asset (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    company_id UUID,
    kind TEXT NOT NULL,
    media_type TEXT NOT NULL,
    data BYTEA NOT NULL,
    byte_size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_tenant_asset PRIMARY KEY (id),
    CONSTRAINT ck_tenant_asset_kind CHECK (kind IN ('logo', 'favicon')),
    CONSTRAINT ck_tenant_asset_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_tenant_asset_size CHECK (byte_size > 0 AND byte_size <= 262144)
);

CREATE TABLE core.tenant_member (
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    user_type TEXT DEFAULT 'system' NOT NULL,
    default_company_id UUID,
    language TEXT,
    time_zone TEXT,
    deactivated_at TIMESTAMP WITH TIME ZONE,
    deactivated_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_tenant_member PRIMARY KEY (tenant_id, user_id),
    CONSTRAINT ck_tenant_member_deactivated_consistent CHECK ((is_active AND deactivated_at IS NULL) OR (NOT is_active AND deactivated_at IS NOT NULL)),
    CONSTRAINT ck_tenant_member_language_length CHECK (char_length(language) BETWEEN 2 AND 16),
    CONSTRAINT ck_tenant_member_time_zone_length CHECK (char_length(time_zone) BETWEEN 1 AND 64),
    CONSTRAINT ck_tenant_member_user_type CHECK (user_type IN ('system', 'portal'))
);

CREATE TABLE core."user" (
    id UUID NOT NULL,
    active_tenant_id UUID,
    display_name TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_user PRIMARY KEY (id),
    CONSTRAINT ck_user_display_name_length CHECK (char_length(display_name) <= 200)
);

CREATE TABLE core.user_module_profile (
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    profile_id UUID NOT NULL,
    granted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_user_module_profile PRIMARY KEY (tenant_id, user_id, profile_id)
);

CREATE TABLE core.user_permission (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    entity_key TEXT NOT NULL,
    value UUID NOT NULL,
    apply_to_all BOOLEAN DEFAULT TRUE NOT NULL,
    entities TEXT[] DEFAULT '{}' NOT NULL,
    is_default BOOLEAN DEFAULT FALSE NOT NULL,
    created_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_user_permission PRIMARY KEY (id),
    CONSTRAINT ck_user_permission_entity_key CHECK (entity_key <> ''),
    CONSTRAINT ck_user_permission_scope CHECK ((apply_to_all AND entities = '{}') OR (NOT apply_to_all AND cardinality(entities) > 0)),
    CONSTRAINT uq_user_permission UNIQUE (tenant_id, user_id, entity_key, value)
);

CREATE TABLE core.user_role (
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    role_id UUID NOT NULL,
    granted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    granted_by UUID,
    granted_via_profile_id UUID
);

CREATE TABLE core.user_role_profile (
    tenant_id UUID NOT NULL,
    user_id UUID NOT NULL,
    profile_id UUID NOT NULL,
    granted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_user_role_profile PRIMARY KEY (tenant_id, user_id, profile_id)
);

CREATE TABLE core.user_view_settings (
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
    user_id UUID NOT NULL,
    entity_key TEXT NOT NULL,
    view_type TEXT NOT NULL,
    settings JSONB DEFAULT '{}' NOT NULL,
    CONSTRAINT user_view_settings_pkey PRIMARY KEY (id),
    CONSTRAINT ck_user_view_settings_settings_object CHECK (jsonb_typeof(settings) = 'object'),
    CONSTRAINT ck_user_view_settings_view_type_length CHECK (char_length(view_type) BETWEEN 1 AND 32),
    CONSTRAINT user_view_settings_custom_check CHECK (jsonb_typeof(custom) = 'object'),
    CONSTRAINT user_view_settings_docstatus_check CHECK (docstatus IN (0, 1, 2)),
    CONSTRAINT user_view_settings_tenant_id_name_key UNIQUE (tenant_id, name)
);

CREATE TABLE core.workflow_sla_breach (
    tenant_id UUID NOT NULL,
    entity_key TEXT NOT NULL,
    document_id UUID NOT NULL,
    state TEXT NOT NULL,
    breached_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_workflow_sla_breach PRIMARY KEY (tenant_id, entity_key, document_id, state)
);

CREATE TABLE events.dead_letters (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    queue TEXT NOT NULL,
    handler TEXT NOT NULL,
    event_id UUID,
    message JSONB DEFAULT '{}' NOT NULL,
    attempts INTEGER DEFAULT 1 NOT NULL,
    last_error TEXT NOT NULL,
    failed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_dead_letters PRIMARY KEY (id),
    CONSTRAINT ck_dead_letters_attempts_positive CHECK (attempts >= 1),
    CONSTRAINT ck_dead_letters_handler_length CHECK (char_length(handler) BETWEEN 1 AND 300),
    CONSTRAINT ck_dead_letters_last_error_length CHECK (char_length(last_error) <= 5000),
    CONSTRAINT ck_dead_letters_message_object CHECK (jsonb_typeof(message) = 'object'),
    CONSTRAINT ck_dead_letters_queue CHECK (queue IN ('default', 'long', 'events', 'webhooks'))
);

CREATE TABLE events.handler_deliveries (
    tenant_id UUID NOT NULL,
    handler TEXT NOT NULL,
    event_id UUID NOT NULL,
    attempts INTEGER DEFAULT 1 NOT NULL,
    first_seen_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_handler_deliveries PRIMARY KEY (tenant_id, handler, event_id),
    CONSTRAINT ck_handler_deliveries_attempts_positive CHECK (attempts >= 1),
    CONSTRAINT ck_handler_deliveries_handler_length CHECK (char_length(handler) BETWEEN 1 AND 300)
);

CREATE TABLE events.outbox (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    event_type TEXT NOT NULL,
    entity_key TEXT,
    document_id UUID,
    payload JSONB DEFAULT '{}' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    dispatched_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_outbox PRIMARY KEY (id)
);

CREATE TABLE events.schedule_state (
    schedule TEXT NOT NULL,
    tenant_id UUID NOT NULL,
    last_enqueued_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_schedule_state PRIMARY KEY (schedule, tenant_id),
    CONSTRAINT ck_schedule_state_schedule_length CHECK (char_length(schedule) BETWEEN 1 AND 300)
);

CREATE TABLE meta.customization (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    tenant_id UUID NOT NULL,
    target TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB DEFAULT '{}' NOT NULL,
    created_by UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    is_orphaned BOOLEAN DEFAULT FALSE NOT NULL,
    orphan_reason TEXT,
    orphaned_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_customization PRIMARY KEY (id),
    CONSTRAINT ck_customization_kind CHECK (kind IN ('custom_field', 'property_override', 'view_patch', 'naming_override', 'permission_rule', 'record_rule', 'workflow', 'print_format', 'report', 'automation', 'theme', 'string_override'))
);

CREATE TABLE meta.entity (
    key TEXT NOT NULL,
    module TEXT NOT NULL,
    table_name TEXT NOT NULL,
    label TEXT NOT NULL,
    is_child BOOLEAN DEFAULT FALSE NOT NULL,
    is_submittable BOOLEAN DEFAULT FALSE NOT NULL,
    is_singleton BOOLEAN DEFAULT FALSE NOT NULL,
    naming_rule JSONB,
    title_field TEXT,
    search_fields TEXT[],
    track_changes BOOLEAN DEFAULT TRUE NOT NULL,
    definition JSONB DEFAULT '{}' NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_entity PRIMARY KEY (key)
);

CREATE TABLE meta.field (
    entity_key TEXT NOT NULL,
    fieldname TEXT NOT NULL,
    module TEXT NOT NULL,
    fieldtype TEXT NOT NULL,
    label TEXT NOT NULL,
    storage TEXT DEFAULT 'column' NOT NULL,
    options JSONB,
    required BOOLEAN DEFAULT FALSE NOT NULL,
    read_only BOOLEAN DEFAULT FALSE NOT NULL,
    unique_field BOOLEAN DEFAULT FALSE NOT NULL,
    default_val JSONB,
    depends_on TEXT,
    permlevel SMALLINT DEFAULT 0 NOT NULL,
    allow_on_submit BOOLEAN DEFAULT FALSE NOT NULL,
    personal_data BOOLEAN DEFAULT FALSE NOT NULL,
    in_list_view BOOLEAN DEFAULT FALSE NOT NULL,
    in_filter BOOLEAN DEFAULT FALSE NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_field PRIMARY KEY (entity_key, fieldname),
    CONSTRAINT ck_field_storage CHECK (storage IN ('column', 'custom', 'virtual'))
);

CREATE TABLE meta.frontend_bundle (
    module TEXT NOT NULL,
    version TEXT NOT NULL,
    entry TEXT NOT NULL,
    integrity TEXT NOT NULL,
    files JSONB DEFAULT '[]' NOT NULL,
    navigation JSONB DEFAULT '[]' NOT NULL,
    key_id TEXT,
    installed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    manifest JSONB DEFAULT '{}' NOT NULL,
    CONSTRAINT pk_frontend_bundle PRIMARY KEY (module)
);

CREATE TABLE meta.installed_module (
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    state TEXT DEFAULT 'installed' NOT NULL,
    installed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_installed_module PRIMARY KEY (name),
    CONSTRAINT ck_installed_module_state CHECK (state IN ('available', 'installed', 'to_upgrade', 'to_remove'))
);

CREATE TABLE meta.metadata_version (
    id INTEGER NOT NULL,
    version BIGINT DEFAULT 0 NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_metadata_version PRIMARY KEY (id),
    CONSTRAINT ck_metadata_version_singleton CHECK (id = 1)
);

CREATE TABLE meta.module_migrations (
    module TEXT NOT NULL,
    filename TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_module_migrations PRIMARY KEY (module, filename),
    CONSTRAINT ck_module_migrations_checksum CHECK (checksum ~ '^[0-9a-f]{64}$')
);

CREATE TABLE meta.patch (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    module TEXT NOT NULL,
    target TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB DEFAULT '{}' NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_patch PRIMARY KEY (id),
    CONSTRAINT ck_patch_kind CHECK (kind IN ('entity_patch', 'view_patch'))
);

CREATE TABLE meta.permission (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    entity_key TEXT NOT NULL,
    role TEXT NOT NULL,
    permlevel SMALLINT DEFAULT 0 NOT NULL,
    module TEXT NOT NULL,
    can_read BOOLEAN DEFAULT FALSE NOT NULL,
    can_write BOOLEAN DEFAULT FALSE NOT NULL,
    can_create BOOLEAN DEFAULT FALSE NOT NULL,
    can_delete BOOLEAN DEFAULT FALSE NOT NULL,
    can_submit BOOLEAN DEFAULT FALSE NOT NULL,
    can_cancel BOOLEAN DEFAULT FALSE NOT NULL,
    can_amend BOOLEAN DEFAULT FALSE NOT NULL,
    can_export BOOLEAN DEFAULT FALSE NOT NULL,
    can_print BOOLEAN DEFAULT FALSE NOT NULL,
    can_email BOOLEAN DEFAULT FALSE NOT NULL,
    can_report BOOLEAN DEFAULT FALSE NOT NULL,
    can_import BOOLEAN DEFAULT FALSE NOT NULL,
    can_share BOOLEAN DEFAULT FALSE NOT NULL,
    can_set_user_permissions BOOLEAN DEFAULT FALSE NOT NULL,
    if_owner BOOLEAN DEFAULT FALSE NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_permission PRIMARY KEY (id),
    CONSTRAINT ck_permission_permlevel CHECK (permlevel >= 0),
    CONSTRAINT uq_permission_module_entity_role_level_owner UNIQUE (module, entity_key, role, permlevel, if_owner)
);

CREATE TABLE meta.record_rule (
    id UUID DEFAULT core.uuid_v7() NOT NULL,
    entity_key TEXT NOT NULL,
    module TEXT NOT NULL,
    roles TEXT[] DEFAULT '{}' NOT NULL,
    apply_to TEXT[] DEFAULT '{read,write}' NOT NULL,
    filter JSONB DEFAULT '{}' NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_record_rule PRIMARY KEY (id),
    CONSTRAINT ck_record_rule_apply_to CHECK (apply_to <@ ARRAY['read', 'write', 'create', 'delete', 'submit', 'cancel', 'export', 'print']::TEXT[])
);

CREATE TABLE meta.tenant_module (
    tenant_id UUID NOT NULL,
    module TEXT NOT NULL,
    state TEXT DEFAULT 'disabled' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_tenant_module PRIMARY KEY (tenant_id, module),
    CONSTRAINT ck_tenant_module_state CHECK (state IN ('disabled', 'enabled'))
);

CREATE TABLE meta.tenant_sample_seed (
    tenant_id UUID NOT NULL,
    loaded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    loaded_modules TEXT[] DEFAULT '{}' NOT NULL,
    CONSTRAINT pk_tenant_sample_seed PRIMARY KEY (tenant_id)
);

CREATE TABLE meta.view (
    key TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    view_type TEXT NOT NULL,
    module TEXT NOT NULL,
    layout JSONB DEFAULT '[]' NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_view PRIMARY KEY (key),
    CONSTRAINT ck_view_type CHECK (view_type IN ('form', 'list', 'kanban', 'calendar', 'report'))
);

CREATE TABLE meta.workflow (
    entity_key TEXT NOT NULL,
    module TEXT NOT NULL,
    name TEXT NOT NULL,
    definition JSONB DEFAULT '{}' NOT NULL,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_workflow PRIMARY KEY (entity_key)
);

CREATE TABLE queue.a_default (
    msg_id BIGINT NOT NULL,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_a_default PRIMARY KEY (msg_id)
);

CREATE TABLE queue.a_events (
    msg_id BIGINT NOT NULL,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_a_events PRIMARY KEY (msg_id)
);

CREATE TABLE queue.a_long (
    msg_id BIGINT NOT NULL,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_a_long PRIMARY KEY (msg_id)
);

CREATE TABLE queue.a_webhooks (
    msg_id BIGINT NOT NULL,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_a_webhooks PRIMARY KEY (msg_id)
);

CREATE TABLE queue.q_default (
    msg_id BIGINT GENERATED ALWAYS AS IDENTITY,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_q_default PRIMARY KEY (msg_id)
);

CREATE TABLE queue.q_events (
    msg_id BIGINT GENERATED ALWAYS AS IDENTITY,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_q_events PRIMARY KEY (msg_id)
);

CREATE TABLE queue.q_long (
    msg_id BIGINT GENERATED ALWAYS AS IDENTITY,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_q_long PRIMARY KEY (msg_id)
);

CREATE TABLE queue.q_webhooks (
    msg_id BIGINT GENERATED ALWAYS AS IDENTITY,
    read_ct INTEGER DEFAULT 0 NOT NULL,
    enqueued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    vt TIMESTAMP WITH TIME ZONE NOT NULL,
    message JSONB,
    CONSTRAINT pk_q_webhooks PRIMARY KEY (msg_id)
);

CREATE TABLE queue.queues (
    name TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_queues PRIMARY KEY (name),
    CONSTRAINT ck_queues_name_format CHECK (name ~ '^[a-zA-Z_][a-zA-Z0-9_]*$' AND char_length(name) <= 47)
);

CREATE INDEX ix_attachment_parent ON core.attachment (tenant_id, parent_entity, parent_id) WHERE status = 'attached';

CREATE INDEX ix_attachment_sweep ON core.attachment (status, created_at);

CREATE INDEX ix_attachment_tenant_id ON core.attachment (tenant_id);

CREATE UNIQUE INDEX uq_attachment_storage_key ON core.attachment (storage_key);

CREATE INDEX ix_comment_reference ON core.comment (tenant_id, reference_entity, reference_id, created_at DESC, id DESC);

CREATE INDEX ix_comment_tenant_id ON core.comment (tenant_id);

CREATE UNIQUE INDEX ix_comment_tenant_id_id ON core.comment (tenant_id, id);

CREATE INDEX ix_comment_tenant_id_modified ON core.comment (tenant_id, modified_at DESC, id);

CREATE INDEX ix_company_tenant_id ON core.company (tenant_id);

CREATE UNIQUE INDEX ix_company_tenant_id_id ON core.company (tenant_id, id);

CREATE INDEX ix_company_tenant_id_modified ON core.company (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX uq_custom_field_index_proposal_pending ON core.custom_field_index_proposal (tenant_id, schema_name, table_name, field_name) WHERE status = 'pending';

CREATE INDEX ix_doc_share_lookup ON core.doc_share (tenant_id, entity_key, shared_with_user_id);

CREATE INDEX ix_idempotency_key_expires_at ON core.idempotency_key (expires_at);

CREATE INDEX ix_invitation_tenant_email ON core.invitation (tenant_id, email);

CREATE UNIQUE INDEX uq_invitation_pending_email ON core.invitation (tenant_id, email) WHERE status = 'pending';

CREATE INDEX ix_platform_job_module_created ON core.platform_job (module, created_at DESC);

CREATE INDEX ix_platform_job_state_created ON core.platform_job (state, created_at DESC);

CREATE INDEX ix_role_profile_role_role_id ON core.role_profile_role (role_id);

CREATE UNIQUE INDEX uq_service_account_name ON core.service_account (tenant_id, lower(name)) WHERE deleted_at IS NULL;

CREATE INDEX ix_service_account_secret_account ON core.service_account_secret (tenant_id, account_id);

CREATE UNIQUE INDEX ix_tax_settings_tenant_id_id ON core.tax_settings (tenant_id, id);

CREATE INDEX ix_tax_settings_tenant_id_modified ON core.tax_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_tax_settings_singleton_tenant ON core.tax_settings (tenant_id);

CREATE UNIQUE INDEX uq_tenant_asset_company_kind ON core.tenant_asset (tenant_id, company_id, kind) WHERE company_id IS NOT NULL;

CREATE UNIQUE INDEX uq_tenant_asset_tenant_kind ON core.tenant_asset (tenant_id, kind) WHERE company_id IS NULL;

CREATE INDEX ix_tenant_member_user_id ON core.tenant_member (user_id);

CREATE INDEX ix_user_active_tenant_id ON core."user" (active_tenant_id);

CREATE INDEX ix_user_module_profile_profile_id ON core.user_module_profile (profile_id);

CREATE INDEX ix_user_role_granted_by ON core.user_role (granted_by);

CREATE INDEX ix_user_role_role_id ON core.user_role (role_id);

CREATE INDEX ix_user_role_user_id ON core.user_role (user_id);

CREATE UNIQUE INDEX uq_user_role_direct ON core.user_role (tenant_id, user_id, role_id) WHERE granted_via_profile_id IS NULL;

CREATE UNIQUE INDEX uq_user_role_via_profile ON core.user_role (tenant_id, user_id, role_id, granted_via_profile_id) WHERE granted_via_profile_id IS NOT NULL;

CREATE INDEX ix_user_role_profile_profile_id ON core.user_role_profile (profile_id);

CREATE INDEX ix_user_view_settings_tenant_id ON core.user_view_settings (tenant_id);

CREATE UNIQUE INDEX ix_user_view_settings_tenant_id_id ON core.user_view_settings (tenant_id, id);

CREATE INDEX ix_user_view_settings_tenant_id_modified ON core.user_view_settings (tenant_id, modified_at DESC, id);

CREATE UNIQUE INDEX ux_user_view_settings_owner ON core.user_view_settings (tenant_id, user_id, entity_key, view_type);

CREATE INDEX ix_customization_orphaned ON meta.customization (tenant_id, is_orphaned) WHERE is_orphaned;

CREATE INDEX ix_customization_target ON meta.customization (target);

CREATE INDEX ix_customization_tenant_id ON meta.customization (tenant_id);

CREATE UNIQUE INDEX uq_customization_theme_company ON meta.customization (tenant_id, target) WHERE kind = 'theme' AND target LIKE 'theme/company/%';

CREATE UNIQUE INDEX uq_customization_theme_per_tenant ON meta.customization (tenant_id) WHERE target = 'theme' AND kind = 'theme';

CREATE INDEX ix_entity_module ON meta.entity (module);

CREATE INDEX ix_field_module ON meta.field (module);

CREATE INDEX ix_patch_module ON meta.patch (module);

CREATE INDEX ix_patch_target ON meta.patch (target);

CREATE INDEX ix_permission_entity_key ON meta.permission (entity_key);

CREATE INDEX ix_record_rule_entity_key ON meta.record_rule (entity_key);

CREATE INDEX ix_record_rule_module ON meta.record_rule (module);

CREATE INDEX ix_tenant_module_module ON meta.tenant_module (module);

CREATE INDEX ix_view_entity_key ON meta.view (entity_key);

CREATE INDEX ix_view_module ON meta.view (module);

CREATE INDEX ix_workflow_module ON meta.workflow (module);

CREATE INDEX ix_dead_letters_tenant_id_failed_at ON events.dead_letters (tenant_id, failed_at DESC);

CREATE INDEX ix_handler_deliveries_tenant_id_finished_at ON events.handler_deliveries (tenant_id, finished_at);

CREATE INDEX ix_outbox_pending ON events.outbox (created_at) WHERE dispatched_at IS NULL;

CREATE INDEX ix_outbox_tenant_doc ON events.outbox (tenant_id, document_id);

CREATE INDEX ix_schedule_state_tenant_id ON events.schedule_state (tenant_id);

CREATE INDEX ix_change_log_tenant_doc ON audit.change_log (tenant_id, document_id);

CREATE INDEX ix_change_log_timeline ON audit.change_log (tenant_id, entity, document_id, created_at DESC, id DESC);

ALTER TABLE core.doc_share ADD CONSTRAINT fk_doc_share_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.doc_share ADD CONSTRAINT fk_doc_share_shared_with_user_id FOREIGN KEY(shared_with_user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.doc_share ADD CONSTRAINT fk_doc_share_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.idempotency_key ADD CONSTRAINT fk_idempotency_key_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.invitation ADD CONSTRAINT fk_invitation_auth_user_id FOREIGN KEY(auth_user_id) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.invitation ADD CONSTRAINT fk_invitation_invited_by FOREIGN KEY(invited_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.invitation ADD CONSTRAINT fk_invitation_module_profile_id FOREIGN KEY(tenant_id, module_profile_id) REFERENCES core.module_profile (tenant_id, id) ON DELETE SET NULL (module_profile_id);

ALTER TABLE core.invitation ADD CONSTRAINT fk_invitation_role_profile_id FOREIGN KEY(tenant_id, role_profile_id) REFERENCES core.role_profile (tenant_id, id) ON DELETE SET NULL (role_profile_id);

ALTER TABLE core.invitation ADD CONSTRAINT fk_invitation_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.module_profile ADD CONSTRAINT fk_module_profile_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.platform_admin ADD CONSTRAINT fk_platform_admin_granted_by FOREIGN KEY(granted_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.platform_admin ADD CONSTRAINT fk_platform_admin_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.role ADD CONSTRAINT fk_role_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.role_profile ADD CONSTRAINT fk_role_profile_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.role_profile_role ADD CONSTRAINT fk_role_profile_role_profile_id FOREIGN KEY(profile_id) REFERENCES core.role_profile (id) ON DELETE CASCADE;

ALTER TABLE core.role_profile_role ADD CONSTRAINT fk_role_profile_role_role_id FOREIGN KEY(role_id) REFERENCES core.role (id) ON DELETE CASCADE;

ALTER TABLE core.role_profile_role ADD CONSTRAINT fk_role_profile_role_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.service_account ADD CONSTRAINT fk_service_account_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.service_account ADD CONSTRAINT fk_service_account_granted_by FOREIGN KEY(granted_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.service_account ADD CONSTRAINT fk_service_account_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.service_account_secret ADD CONSTRAINT fk_service_account_secret_account_id FOREIGN KEY(tenant_id, account_id) REFERENCES core.service_account (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE core.service_account_secret ADD CONSTRAINT fk_service_account_secret_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.service_account_secret ADD CONSTRAINT fk_service_account_secret_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.tenant_asset ADD CONSTRAINT fk_tenant_asset_company_id FOREIGN KEY(tenant_id, company_id) REFERENCES core.company (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE core.tenant_asset ADD CONSTRAINT fk_tenant_asset_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.tenant_member ADD CONSTRAINT fk_tenant_member_deactivated_by FOREIGN KEY(deactivated_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.tenant_member ADD CONSTRAINT fk_tenant_member_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.tenant_member ADD CONSTRAINT fk_tenant_member_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core."user" ADD CONSTRAINT fk_user_active_tenant_id FOREIGN KEY(active_tenant_id) REFERENCES core.tenant (id);

ALTER TABLE core.user_module_profile ADD CONSTRAINT fk_user_module_profile_profile_id FOREIGN KEY(profile_id) REFERENCES core.module_profile (id) ON DELETE CASCADE;

ALTER TABLE core.user_module_profile ADD CONSTRAINT fk_user_module_profile_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.user_module_profile ADD CONSTRAINT fk_user_module_profile_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.user_permission ADD CONSTRAINT fk_user_permission_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.user_permission ADD CONSTRAINT fk_user_permission_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.user_permission ADD CONSTRAINT fk_user_permission_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.user_role ADD CONSTRAINT fk_user_role_granted_by FOREIGN KEY(granted_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE core.user_role ADD CONSTRAINT fk_user_role_granted_via_profile_id FOREIGN KEY(tenant_id, granted_via_profile_id) REFERENCES core.role_profile (tenant_id, id) ON DELETE CASCADE;

ALTER TABLE core.user_role ADD CONSTRAINT fk_user_role_role_id FOREIGN KEY(role_id) REFERENCES core.role (id) ON DELETE CASCADE;

ALTER TABLE core.user_role ADD CONSTRAINT fk_user_role_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.user_role ADD CONSTRAINT fk_user_role_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.user_role_profile ADD CONSTRAINT fk_user_role_profile_profile_id FOREIGN KEY(profile_id) REFERENCES core.role_profile (id) ON DELETE CASCADE;

ALTER TABLE core.user_role_profile ADD CONSTRAINT fk_user_role_profile_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE core.user_role_profile ADD CONSTRAINT fk_user_role_profile_user_id FOREIGN KEY(user_id) REFERENCES core."user" (id) ON DELETE CASCADE;

ALTER TABLE core.workflow_sla_breach ADD CONSTRAINT fk_workflow_sla_breach_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.customization ADD CONSTRAINT fk_customization_created_by FOREIGN KEY(created_by) REFERENCES core."user" (id) ON DELETE SET NULL;

ALTER TABLE meta.customization ADD CONSTRAINT fk_customization_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.field ADD CONSTRAINT fk_field_entity_key FOREIGN KEY(entity_key) REFERENCES meta.entity (key) ON DELETE CASCADE;

ALTER TABLE meta.permission ADD CONSTRAINT fk_permission_entity_key FOREIGN KEY(entity_key) REFERENCES meta.entity (key) ON DELETE CASCADE;

ALTER TABLE meta.record_rule ADD CONSTRAINT fk_record_rule_entity_key FOREIGN KEY(entity_key) REFERENCES meta.entity (key) ON DELETE CASCADE;

ALTER TABLE meta.tenant_module ADD CONSTRAINT fk_tenant_module_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.tenant_sample_seed ADD CONSTRAINT fk_tenant_sample_seed_tenant_id FOREIGN KEY(tenant_id) REFERENCES core.tenant (id) ON DELETE CASCADE;

ALTER TABLE meta.view ADD CONSTRAINT fk_view_entity_key FOREIGN KEY(entity_key) REFERENCES meta.entity (key) ON DELETE CASCADE;

ALTER TABLE meta.workflow ADD CONSTRAINT fk_workflow_entity_key FOREIGN KEY(entity_key) REFERENCES meta.entity (key) ON DELETE CASCADE;
