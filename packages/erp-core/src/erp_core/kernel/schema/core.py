"""``core``: tenants, users, access, files, settings and platform jobs."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from erp_core.kernel.schema.base import (
    KERNEL_METADATA,
    flag,
    foreign_key,
    id_column,
    json_object,
    tenant_column,
    tenant_key,
    text_list,
    timestamp,
    user_key,
)

# ---------------------------------------------------------------------------
# Tenants, users and memberships (ARCHITECTURE.md §5, §15.1)
# ---------------------------------------------------------------------------
#: Keyed by its own ``id``: written before any tenant exists, no ``tenant_id``.
sa.Table(
    "tenant",
    KERNEL_METADATA,
    id_column(),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("slug", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'active'")),
    timestamp("created_at"),
    timestamp("modified_at"),
    # NULL: no tenant opinion, so Accept-Language decides, then English (issue #254).
    sa.Column("default_language", sa.Text),
    # NULL: every supported language.
    sa.Column("allowed_languages", postgresql.ARRAY(sa.Text)),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("slug", name="uq_tenant_slug"),
    sa.CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="name_length"),
    sa.CheckConstraint("char_length(slug) BETWEEN 2 AND 63", name="slug_length"),
    sa.CheckConstraint("status IN ('active', 'suspended')", name="status"),
    sa.CheckConstraint(
        "allowed_languages IS NULL OR default_language = any(allowed_languages)",
        name="default_language_allowed",
    ),
    schema="core",
)

#: How many anonymizations a tenant has had (:mod:`erp_core.kernel.erasures`). Not a
#: column of ``core.tenant``: only anonymizations may lock it, and other work locks
#: the row of the tenant.
sa.Table(
    "tenant_erasures",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("erasures", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.PrimaryKeyConstraint("tenant_id"),
    tenant_key(),
    schema="core",
)

#: The user directory, shared by every tenant. ``id`` is the user of the
#: sign-in service, which lives in its own database (ADR 0012): a kernel write
#: hook checks it, not a foreign key.
sa.Table(
    "user",
    KERNEL_METADATA,
    sa.Column("id", sa.Uuid, nullable=False),
    sa.Column("active_tenant_id", sa.Uuid),
    sa.Column("display_name", sa.Text),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.ForeignKeyConstraint(["active_tenant_id"], ["core.tenant.id"], use_alter=True),
    sa.CheckConstraint("char_length(display_name) <= 200", name="display_name_length"),
    sa.Index("ix_user_active_tenant_id", "active_tenant_id"),
    schema="core",
)

#: Who belongs to a tenant. Deactivating flips ``is_active``; removing a
#: member keeps the row as history.
sa.Table(
    "tenant_member",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("user_id", sa.Uuid, nullable=False),
    flag("is_active", default=True),
    sa.Column("user_type", sa.Text, nullable=False, server_default=sa.text("'system'")),
    sa.Column("default_company_id", sa.Uuid),
    sa.Column("language", sa.Text),
    sa.Column("time_zone", sa.Text),
    timestamp("deactivated_at", now=False),
    sa.Column("deactivated_by", sa.Uuid),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("tenant_id", "user_id"),
    tenant_key(),
    user_key("user_id", on_delete="CASCADE"),
    user_key("deactivated_by"),
    sa.CheckConstraint("user_type IN ('system', 'portal')", name="user_type"),
    sa.CheckConstraint(
        "(is_active AND deactivated_at IS NULL) OR (NOT is_active AND deactivated_at IS NOT NULL)",
        name="deactivated_consistent",
    ),
    sa.CheckConstraint("char_length(language) BETWEEN 2 AND 16", name="language_length"),
    sa.CheckConstraint("char_length(time_zone) BETWEEN 1 AND 64", name="time_zone_length"),
    sa.Index("ix_tenant_member_user_id", "user_id"),
    schema="core",
)

sa.Table(
    "invitation",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("email", sa.Text, nullable=False),
    sa.Column(
        "role_ids", postgresql.ARRAY(sa.Uuid), nullable=False, server_default=sa.text("'{}'")
    ),
    sa.Column("role_profile_id", sa.Uuid),
    sa.Column("module_profile_id", sa.Uuid),
    sa.Column("user_type", sa.Text, nullable=False, server_default=sa.text("'system'")),
    sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'pending'")),
    sa.Column("auth_user_id", sa.Uuid),
    sa.Column("invited_by", sa.Uuid),
    sa.Column(
        "expires_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now() + INTERVAL '7 days'"),
    ),
    timestamp("accepted_at", now=False),
    timestamp("revoked_at", now=False),
    timestamp("created_at"),
    flag("preexisting_auth_user"),
    sa.PrimaryKeyConstraint("id"),
    tenant_key(),
    user_key("auth_user_id"),
    user_key("invited_by"),
    foreign_key(
        ["tenant_id", "role_profile_id"],
        "core.role_profile",
        ("tenant_id", "id"),
        on_delete="SET NULL (role_profile_id)",
    ),
    foreign_key(
        ["tenant_id", "module_profile_id"],
        "core.module_profile",
        ("tenant_id", "id"),
        on_delete="SET NULL (module_profile_id)",
    ),
    sa.CheckConstraint("char_length(email) BETWEEN 3 AND 320", name="email_length"),
    sa.CheckConstraint("status IN ('pending', 'accepted', 'revoked', 'expired')", name="status"),
    sa.CheckConstraint(
        "(status <> 'accepted' OR accepted_at IS NOT NULL)"
        " AND (status <> 'revoked' OR revoked_at IS NOT NULL)",
        name="terminal_timestamps",
    ),
    sa.CheckConstraint("user_type IN ('system', 'portal')", name="user_type"),
    sa.Index("ix_invitation_tenant_email", "tenant_id", "email"),
    sa.Index(
        "uq_invitation_pending_email",
        "tenant_id",
        "email",
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    ),
    schema="core",
)

#: Operators of the whole installation (§15.1).
sa.Table(
    "platform_admin",
    KERNEL_METADATA,
    sa.Column("user_id", sa.Uuid, nullable=False),
    sa.Column("granted_by", sa.Uuid),
    timestamp("granted_at"),
    sa.PrimaryKeyConstraint("user_id"),
    user_key("user_id", on_delete="CASCADE"),
    user_key("granted_by"),
    schema="core",
)

#: An identity for a program (ADR 0014): what it may do is in ``scopes`` and
#: ``limits``, never in a role. ``granted_by`` is the person who last set them:
#: the account never does more than that person may do. A deleted account keeps
#: its row, so the history still shows its name.
sa.Table(
    "service_account",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("auth_user_id", sa.Uuid, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text),
    flag("enabled", default=True),
    json_object("scopes", default="[]"),
    json_object("limits", default="[]"),
    sa.Column("granted_by", sa.Uuid),
    sa.Column("created_by", sa.Uuid),
    timestamp("created_at"),
    sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
    timestamp("deleted_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("auth_user_id", name="uq_service_account_auth_user_id"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_service_account_tenant_id_id"),
    tenant_key(),
    user_key("granted_by"),
    user_key("created_by"),
    sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="name_length"),
    sa.CheckConstraint("char_length(description) <= 500", name="description_length"),
    sa.Index(
        "uq_service_account_name",
        "tenant_id",
        sa.text("lower(name)"),
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    ),
    schema="core",
)

#: The secrets of a service account, as hashes. ``created_by`` issued the secret
#: and knows it, so a token made with it never does more than that person may do.
sa.Table(
    "service_account_secret",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("account_id", sa.Uuid, nullable=False),
    sa.Column("secret_hash", sa.Text, nullable=False),
    sa.Column("hint", sa.Text, nullable=False),
    sa.Column("created_by", sa.Uuid),
    timestamp("created_at"),
    timestamp("expires_at", now=False),
    timestamp("revoked_at", now=False),
    timestamp("last_used_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    tenant_key(),
    foreign_key(
        ["tenant_id", "account_id"],
        "core.service_account",
        ["tenant_id", "id"],
        on_delete="CASCADE",
    ),
    user_key("created_by"),
    sa.Index("ix_service_account_secret_account", "tenant_id", "account_id"),
    schema="core",
)

# ---------------------------------------------------------------------------
# Roles, profiles, grants and shares (§15.2 to §15.4)
#
# Keys that name a role, profile or user without the tenant are checked in the
# tenant by kernel write hooks (erp_core.kernel.access_guards, issue #360).
# ---------------------------------------------------------------------------
sa.Table(
    "role",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text),
    timestamp("created_at"),
    flag("desk_access", default=True),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("tenant_id", "name", name="uq_role_tenant_id_name"),
    tenant_key(),
    sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="name_length"),
    schema="core",
)

sa.Table(
    "role_profile",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_role_profile_tenant_id_id"),
    sa.UniqueConstraint("tenant_id", "name", name="uq_role_profile_tenant_id_name"),
    tenant_key(),
    sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="name_length"),
    schema="core",
)

sa.Table(
    "role_profile_role",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("profile_id", sa.Uuid, nullable=False),
    sa.Column("role_id", sa.Uuid, nullable=False),
    sa.UniqueConstraint("profile_id", "role_id", name="uq_role_profile_role"),
    tenant_key(),
    foreign_key(["profile_id"], "core.role_profile", on_delete="CASCADE"),
    foreign_key(["role_id"], "core.role", on_delete="CASCADE"),
    sa.Index("ix_role_profile_role_role_id", "role_id"),
    schema="core",
    info={"key": ("profile_id", "role_id")},
)

sa.Table(
    "module_profile",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("name", sa.Text, nullable=False),
    text_list("blocked_modules"),
    sa.Column("description", sa.Text),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_module_profile_tenant_id_id"),
    sa.UniqueConstraint("tenant_id", "name", name="uq_module_profile_tenant_id_name"),
    tenant_key(),
    sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="name_length"),
    schema="core",
)

#: A role a user has. A direct grant has no ``granted_via_profile_id``; a grant
#: that came with a role profile names it and goes with it. NULL cannot be part
#: of a primary key, so two partial unique indexes keep the grants unique.
sa.Table(
    "user_role",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("user_id", sa.Uuid, nullable=False),
    sa.Column("role_id", sa.Uuid, nullable=False),
    timestamp("granted_at"),
    sa.Column("granted_by", sa.Uuid),
    sa.Column("granted_via_profile_id", sa.Uuid),
    tenant_key(),
    user_key("user_id", on_delete="CASCADE"),
    foreign_key(["role_id"], "core.role", on_delete="CASCADE"),
    user_key("granted_by"),
    foreign_key(
        ["tenant_id", "granted_via_profile_id"],
        "core.role_profile",
        ("tenant_id", "id"),
        on_delete="CASCADE",
    ),
    sa.Index("ix_user_role_user_id", "user_id"),
    sa.Index("ix_user_role_role_id", "role_id"),
    sa.Index("ix_user_role_granted_by", "granted_by"),
    sa.Index(
        "uq_user_role_direct",
        "tenant_id",
        "user_id",
        "role_id",
        unique=True,
        postgresql_where=sa.text("granted_via_profile_id IS NULL"),
    ),
    sa.Index(
        "uq_user_role_via_profile",
        "tenant_id",
        "user_id",
        "role_id",
        "granted_via_profile_id",
        unique=True,
        postgresql_where=sa.text("granted_via_profile_id IS NOT NULL"),
    ),
    schema="core",
    info={"key": ("user_id", "role_id", "granted_via_profile_id")},
)

for _kind in ("role", "module"):
    sa.Table(
        f"user_{_kind}_profile",
        KERNEL_METADATA,
        tenant_column(),
        sa.Column("user_id", sa.Uuid, nullable=False),
        sa.Column("profile_id", sa.Uuid, nullable=False),
        timestamp("granted_at"),
        sa.PrimaryKeyConstraint("tenant_id", "user_id", "profile_id"),
        tenant_key(),
        user_key("user_id", on_delete="CASCADE"),
        foreign_key(["profile_id"], f"core.{_kind}_profile", on_delete="CASCADE"),
        sa.Index(f"ix_user_{_kind}_profile_profile_id", "profile_id"),
        schema="core",
    )

#: The documents of one entity a user is limited to (§15.4).
sa.Table(
    "user_permission",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("user_id", sa.Uuid, nullable=False),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("value", sa.Uuid, nullable=False),
    flag("apply_to_all", default=True),
    text_list("entities"),
    flag("is_default"),
    sa.Column("created_by", sa.Uuid),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("tenant_id", "user_id", "entity_key", "value", name="uq_user_permission"),
    tenant_key(),
    user_key("user_id", on_delete="CASCADE"),
    user_key("created_by"),
    sa.CheckConstraint("entity_key <> ''", name="entity_key"),
    sa.CheckConstraint(
        "(apply_to_all AND entities = '{}') OR (NOT apply_to_all AND cardinality(entities) > 0)",
        name="scope",
    ),
    schema="core",
)

#: One document shared with one user, or with every member
#: (``shared_with_user_id`` NULL), outside their roles.
sa.Table(
    "doc_share",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("document_id", sa.Uuid, nullable=False),
    sa.Column("shared_with_user_id", sa.Uuid),
    flag("can_write"),
    flag("can_submit"),
    flag("can_share"),
    sa.Column("created_by", sa.Uuid),
    timestamp("created_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint(
        "tenant_id",
        "entity_key",
        "document_id",
        "shared_with_user_id",
        name="uq_doc_share_user",
        postgresql_nulls_not_distinct=True,
    ),
    tenant_key(),
    user_key("shared_with_user_id", on_delete="CASCADE"),
    user_key("created_by"),
    sa.Index("ix_doc_share_lookup", "tenant_id", "entity_key", "shared_with_user_id"),
    schema="core",
)

# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
#: One row per uploaded file (§20, issue #34). Rights come from the parent
#: document.
sa.Table(
    "attachment",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("parent_entity", sa.Text, nullable=False),
    sa.Column("parent_id", sa.Uuid),
    # The attachment or image field; NULL for a plain section attachment.
    sa.Column("field_name", sa.Text),
    # Tenant-namespaced S3 key with a part the server generates; the API never returns it.
    sa.Column("storage_key", sa.Text, nullable=False),
    # The original name, cleaned for display and Content-Disposition.
    sa.Column("filename", sa.Text, nullable=False),
    sa.Column("content_type", sa.Text, nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    # Of the stored object, verified at finalize.
    sa.Column("checksum_sha256", sa.Text),
    sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'pending'")),
    sa.Column("uploaded_by", sa.Uuid),
    timestamp("created_at"),
    timestamp("attached_at", now=False),
    timestamp("deleted_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("size_bytes >= 0", name="size_bytes"),
    sa.CheckConstraint("status IN ('pending', 'attached', 'deleted')", name="status"),
    sa.Index("ix_attachment_tenant_id", "tenant_id"),
    sa.Index(
        "ix_attachment_parent",
        "tenant_id",
        "parent_entity",
        "parent_id",
        postgresql_where=sa.text("status = 'attached'"),
    ),
    sa.Index("ix_attachment_sweep", "status", "created_at"),
    sa.Index("uq_attachment_storage_key", "storage_key", unique=True),
    schema="core",
)

#: The logo and favicon of a tenant, or of one company (issue #258).
sa.Table(
    "tenant_asset",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("company_id", sa.Uuid),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("media_type", sa.Text, nullable=False),
    sa.Column("data", postgresql.BYTEA, nullable=False),
    sa.Column("byte_size", sa.Integer, nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    tenant_key(),
    foreign_key(
        ["tenant_id", "company_id"], "core.company", ("tenant_id", "id"), on_delete="CASCADE"
    ),
    sa.CheckConstraint("kind IN ('logo', 'favicon')", name="kind"),
    sa.CheckConstraint("byte_size > 0 AND byte_size <= 262144", name="size"),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    sa.Index(
        "uq_tenant_asset_tenant_kind",
        "tenant_id",
        "kind",
        unique=True,
        postgresql_where=sa.text("company_id IS NULL"),
    ),
    sa.Index(
        "uq_tenant_asset_company_kind",
        "tenant_id",
        "company_id",
        "kind",
        unique=True,
        postgresql_where=sa.text("company_id IS NOT NULL"),
    ),
    schema="core",
)

# ---------------------------------------------------------------------------
# Counters, replays, index management, workflow deadlines, platform jobs
# ---------------------------------------------------------------------------
#: The last number of every naming series (§7.5).
sa.Table(
    "naming_counter",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("series_key", sa.Text, nullable=False),
    sa.Column("last_value", sa.BigInteger, nullable=False, server_default=sa.text("1")),
    sa.PrimaryKeyConstraint("tenant_id", "series_key"),
    sa.CheckConstraint("last_value >= 0", name="last_value"),
    schema="core",
)

#: The stored answer of a request that may be repeated (``Idempotency-Key``).
#: Only the key and the fingerprint are there while the first request runs.
#: ``records`` names what the answer holds (``crm.Customer:<id>``). A forgotten
#: answer has neither body nor fingerprint, but its key stays used
#: (:mod:`erp_core.kernel.stored_answers`).
sa.Table(
    "idempotency_key",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("user_id", sa.Uuid, nullable=False),
    sa.Column("key", sa.Text, nullable=False),
    sa.Column("fingerprint", sa.Text),
    sa.Column("status_code", sa.Integer),
    sa.Column("response_body", postgresql.JSONB),
    sa.Column("records", postgresql.ARRAY(sa.Text)),
    # ``core.tenant_erasures`` when the request started.
    sa.Column("erasures_before", sa.Integer, nullable=False, server_default=sa.text("0")),
    timestamp("created_at"),
    sa.Column(
        "expires_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now() + INTERVAL '7 days'"),
    ),
    # No foreign key on ``user_id``: a service account has no ``core."user"`` row.
    sa.PrimaryKeyConstraint("tenant_id", "user_id", "key"),
    tenant_key(),
    sa.CheckConstraint("key <> ''", name="nonblank"),
    sa.CheckConstraint(
        "(status_code IS NULL AND records IS NULL AND response_body IS NULL"
        " AND fingerprint IS NOT NULL)"
        " OR (status_code IS NOT NULL AND records IS NOT NULL"
        " AND (response_body IS NULL) = (fingerprint IS NULL))",
        name="response_complete",
    ),
    sa.Index("ix_idempotency_key_expires_at", "expires_at"),
    sa.Index("ix_idempotency_key_records", "records", postgresql_using="gin"),
    schema="core",
)

#: Every index the engine manages (ADR 0006): ``field`` rows are shared
#: (``tenant_id`` NULL), ``custom`` rows belong to one tenant. The worker builds
#: the ``field`` indexes of large tables (``erp_core.metadata.index_builds``): from
#: ``build_after`` on, NULL when there is nothing to build. A run claims one index
#: until ``build_claimed_until``; ``build_error`` is why the last one failed, and
#: what it left is dropped from ``drop_after`` on.
sa.Table(
    "managed_index",
    KERNEL_METADATA,
    sa.Column("index_name", sa.Text, nullable=False),
    sa.Column("short_name", sa.Text, nullable=False),
    sa.Column("schema_name", sa.Text, nullable=False),
    sa.Column("table_name", sa.Text, nullable=False),
    sa.Column("column_name", sa.Text),
    sa.Column("field_name", sa.Text),
    sa.Column("fieldtype", sa.Text),
    sa.Column("tenant_id", sa.Uuid),
    sa.Column("stats_name", sa.Text),
    sa.Column("kind", sa.Text, nullable=False),
    timestamp("created_at"),
    sa.Column("note", sa.Text),
    sa.Column("build_after", sa.DateTime(timezone=True)),
    sa.Column("build_attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("build_claimed_until", sa.DateTime(timezone=True)),
    sa.Column("build_error", sa.Text),
    sa.Column("drop_after", sa.DateTime(timezone=True)),
    sa.PrimaryKeyConstraint("index_name"),
    sa.CheckConstraint("kind IN ('field', 'custom')", name="kind"),
    sa.CheckConstraint(
        "(kind = 'field' AND column_name IS NOT NULL AND field_name IS NULL"
        " AND tenant_id IS NULL AND fieldtype IS NULL)"
        " OR (kind = 'custom' AND column_name IS NULL AND field_name IS NOT NULL"
        " AND tenant_id IS NOT NULL AND fieldtype IS NOT NULL)",
        name="kind_fields",
    ),
    schema="core",
)

#: How many custom-field indexes a tenant may have (default: the engine's).
sa.Table(
    "custom_field_index_quota",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("max_indexes", sa.Integer, nullable=False),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("tenant_id"),
    sa.CheckConstraint("max_indexes > 0 AND max_indexes <= 200", name="range"),
    schema="core",
)

#: Custom-field indexes the worker suggests and an administrator decides on.
sa.Table(
    "custom_field_index_proposal",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("schema_name", sa.Text, nullable=False),
    sa.Column("table_name", sa.Text, nullable=False),
    sa.Column("field_name", sa.Text, nullable=False),
    sa.Column("fieldtype", sa.Text, nullable=False),
    sa.Column("est_rows", sa.BigInteger, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'pending'")),
    timestamp("created_at"),
    timestamp("decided_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected', 'created')", name="status"),
    sa.Index(
        "uq_custom_field_index_proposal_pending",
        "tenant_id",
        "schema_name",
        "table_name",
        "field_name",
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    ),
    schema="core",
)

#: A document that stayed in a workflow state for longer than its deadline,
#: reported once.
sa.Table(
    "workflow_sla_breach",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("document_id", sa.Uuid, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    timestamp("breached_at"),
    sa.PrimaryKeyConstraint("tenant_id", "entity_key", "document_id", "state"),
    tenant_key(),
    schema="core",
)

#: Module installs, upgrades and uninstalls run in the background. The row is
#: the job, its progress and the record of who asked. It belongs to the
#: installation, not to a tenant, and the engine component may not reach it
#: (``erp_core.data.components``). ``log`` never holds a secret.
sa.Table(
    "platform_job",
    KERNEL_METADATA,
    id_column(),
    sa.Column("operation", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'queued'")),
    sa.Column("requested_by", sa.Uuid),
    json_object("progress"),
    sa.Column("log", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("error", sa.Text),
    timestamp("created_at"),
    timestamp("updated_at"),
    timestamp("finished_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("operation IN ('install', 'upgrade', 'uninstall')", name="operation"),
    sa.CheckConstraint("char_length(module) BETWEEN 1 AND 64", name="module_length"),
    sa.CheckConstraint("state IN ('queued', 'running', 'succeeded', 'failed')", name="state"),
    sa.CheckConstraint("jsonb_typeof(progress) = 'object'", name="progress_object"),
    sa.Index("ix_platform_job_state_created", "state", sa.text("created_at DESC")),
    sa.Index("ix_platform_job_module_created", "module", sa.text("created_at DESC")),
    schema="core",
)
