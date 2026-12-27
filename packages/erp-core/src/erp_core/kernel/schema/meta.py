"""``meta``: the metadata catalogue, installed modules and tenant customizations.

Module metadata is the same for every tenant, so the catalogue has no
``tenant_id``. Rows the YAML no longer declares are flagged inactive, never
deleted: customizations that target them are then reported as orphaned
instead of lost (ARCHITECTURE.md §7.1, §8, §9.5).
"""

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


def _entity_key() -> sa.ForeignKeyConstraint:
    return foreign_key(["entity_key"], "meta.entity", ("key",), on_delete="CASCADE")


# ---------------------------------------------------------------------------
# The catalogue: one row per thing the YAML declares
# ---------------------------------------------------------------------------
sa.Table(
    "entity",
    KERNEL_METADATA,
    sa.Column("key", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("table_name", sa.Text, nullable=False),
    sa.Column("label", sa.Text, nullable=False),
    flag("is_child"),
    flag("is_submittable"),
    # One document per tenant, served by /api/v1/settings (issue #37).
    flag("is_singleton"),
    sa.Column("naming_rule", postgresql.JSONB),
    sa.Column("title_field", sa.Text),
    sa.Column("search_fields", postgresql.ARRAY(sa.Text)),
    flag("track_changes", default=True),
    json_object("definition"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("key"),
    sa.Index("ix_entity_module", "module"),
    schema="meta",
)

#: ``module`` defines the field; it differs from the entity's module for a
#: field that a patch adds (§10.1).
sa.Table(
    "field",
    KERNEL_METADATA,
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("fieldname", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("fieldtype", sa.Text, nullable=False),
    sa.Column("label", sa.Text, nullable=False),
    sa.Column("storage", sa.Text, nullable=False, server_default=sa.text("'column'")),
    sa.Column("options", postgresql.JSONB),
    flag("required"),
    flag("read_only"),
    flag("unique_field"),
    sa.Column("default_val", postgresql.JSONB),
    sa.Column("depends_on", sa.Text),
    sa.Column("permlevel", sa.SmallInteger, nullable=False, server_default=sa.text("0")),
    flag("allow_on_submit"),
    # Replaced by the anonymization service (GDPR, issue #71).
    flag("personal_data"),
    flag("in_list_view"),
    flag("in_filter"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("entity_key", "fieldname"),
    _entity_key(),
    sa.CheckConstraint("storage IN ('column', 'custom', 'virtual')", name="storage"),
    sa.Index("ix_field_module", "module"),
    schema="meta",
)

sa.Table(
    "view",
    KERNEL_METADATA,
    sa.Column("key", sa.Text, nullable=False),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("view_type", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    json_object("layout", default="[]"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("key"),
    _entity_key(),
    sa.CheckConstraint(
        "view_type IN ('form', 'list', 'kanban', 'calendar', 'report')", name="type"
    ),
    sa.Index("ix_view_entity_key", "entity_key"),
    sa.Index("ix_view_module", "module"),
    schema="meta",
)

sa.Table(
    "workflow",
    KERNEL_METADATA,
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    json_object("definition"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("entity_key"),
    _entity_key(),
    sa.Index("ix_workflow_module", "module"),
    schema="meta",
)

#: What a role may do with an entity, per permission level (§15.2). The
#: ``can_*`` columns are ``erp_core.permissions.RIGHTS``; a test compares them.
sa.Table(
    "permission",
    KERNEL_METADATA,
    id_column(),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("role", sa.Text, nullable=False),
    sa.Column("permlevel", sa.SmallInteger, nullable=False, server_default=sa.text("0")),
    sa.Column("module", sa.Text, nullable=False),
    flag("can_read"),
    flag("can_write"),
    flag("can_create"),
    flag("can_delete"),
    flag("can_submit"),
    flag("can_cancel"),
    flag("can_amend"),
    flag("can_export"),
    flag("can_print"),
    flag("can_email"),
    flag("can_report"),
    flag("can_import"),
    flag("can_share"),
    flag("can_set_user_permissions"),
    flag("if_owner"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint(
        "module",
        "entity_key",
        "role",
        "permlevel",
        "if_owner",
        name="uq_permission_module_entity_role_level_owner",
    ),
    _entity_key(),
    sa.CheckConstraint("permlevel >= 0", name="permlevel"),
    sa.Index("ix_permission_entity_key", "entity_key"),
    schema="meta",
)

sa.Table(
    "record_rule",
    KERNEL_METADATA,
    id_column(),
    sa.Column("entity_key", sa.Text, nullable=False),
    sa.Column("module", sa.Text, nullable=False),
    text_list("roles"),
    text_list("apply_to", default="{read,write}"),
    json_object("filter"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    _entity_key(),
    sa.CheckConstraint(
        "apply_to <@ ARRAY['read', 'write']::TEXT[]",
        name="apply_to",
    ),
    sa.Index("ix_record_rule_entity_key", "entity_key"),
    sa.Index("ix_record_rule_module", "module"),
    schema="meta",
)

#: What one module changes in another's metadata (§10.1, §10.2).
sa.Table(
    "patch",
    KERNEL_METADATA,
    id_column(),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("target", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    json_object("payload"),
    flag("is_active", default=True),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("kind IN ('entity_patch', 'view_patch')", name="kind"),
    sa.Index("ix_patch_module", "module"),
    sa.Index("ix_patch_target", "target"),
    schema="meta",
)

#: One row, ``id = 1``: the catalogue version, part of the compiled cache key.
sa.Table(
    "metadata_version",
    KERNEL_METADATA,
    sa.Column("id", sa.Integer, nullable=False, autoincrement=False),
    sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("id"),
    sa.CheckConstraint("id = 1", name="singleton"),
    schema="meta",
)

# ---------------------------------------------------------------------------
# Modules
# ---------------------------------------------------------------------------
sa.Table(
    "installed_module",
    KERNEL_METADATA,
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'installed'")),
    timestamp("installed_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("name"),
    sa.CheckConstraint(
        "state IN ('available', 'installed', 'to_upgrade', 'to_remove')", name="state"
    ),
    schema="meta",
)

#: The ledger of module migrations (``erp_core.modules.migrations``). A NULL
#: checksum is adopted on the next run.
sa.Table(
    "module_migrations",
    KERNEL_METADATA,
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("filename", sa.Text, nullable=False),
    sa.Column("checksum", sa.Text, nullable=False),
    timestamp("applied_at"),
    sa.PrimaryKeyConstraint("module", "filename"),
    sa.CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="checksum"),
    schema="meta",
)

#: The validated frontend bundle of a module installed at runtime (issue #67);
#: its files live in the bundles directory.
sa.Table(
    "frontend_bundle",
    KERNEL_METADATA,
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("entry", sa.Text, nullable=False),
    sa.Column("integrity", sa.Text, nullable=False),
    json_object("files", default="[]"),
    json_object("navigation", default="[]"),
    sa.Column("key_id", sa.Text),
    timestamp("installed_at"),
    json_object("manifest"),
    sa.PrimaryKeyConstraint("module"),
    schema="meta",
)

sa.Table(
    "tenant_module",
    KERNEL_METADATA,
    tenant_column(),
    sa.Column("module", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'disabled'")),
    timestamp("created_at"),
    timestamp("updated_at"),
    sa.PrimaryKeyConstraint("tenant_id", "module"),
    tenant_key(),
    sa.CheckConstraint("state IN ('disabled', 'enabled')", name="state"),
    sa.Index("ix_tenant_module_module", "module"),
    schema="meta",
)

#: The modules whose sample data a tenant has.
sa.Table(
    "tenant_sample_seed",
    KERNEL_METADATA,
    tenant_column(),
    timestamp("loaded_at"),
    text_list("loaded_modules"),
    sa.PrimaryKeyConstraint("tenant_id"),
    tenant_key(),
    schema="meta",
)

# ---------------------------------------------------------------------------
# Tenant customizations (§8)
# ---------------------------------------------------------------------------
#: An orphaned row is one whose target no longer exists: the compiler skips it
#: with a warning until the target is back or the row is deleted.
sa.Table(
    "customization",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("target", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    json_object("payload"),
    sa.Column("created_by", sa.Uuid),
    timestamp("created_at"),
    timestamp("updated_at"),
    flag("is_orphaned"),
    sa.Column("orphan_reason", sa.Text),
    timestamp("orphaned_at", now=False),
    sa.PrimaryKeyConstraint("id"),
    tenant_key(),
    user_key("created_by"),
    sa.CheckConstraint(
        "kind IN ('custom_field', 'property_override', 'view_patch', 'naming_override',"
        " 'permission_rule', 'record_rule', 'workflow', 'print_format', 'report',"
        " 'automation', 'theme', 'string_override')",
        name="kind",
    ),
    sa.Index("ix_customization_tenant_id", "tenant_id"),
    sa.Index("ix_customization_target", "target"),
    sa.Index(
        "ix_customization_orphaned",
        "tenant_id",
        "is_orphaned",
        postgresql_where=sa.text("is_orphaned"),
    ),
    sa.Index(
        "uq_customization_theme_per_tenant",
        "tenant_id",
        unique=True,
        postgresql_where=sa.text("target = 'theme' AND kind = 'theme'"),
    ),
    sa.Index(
        "uq_customization_theme_company",
        "tenant_id",
        "target",
        unique=True,
        postgresql_where=sa.text("kind = 'theme' AND target LIKE 'theme/company/%'"),
    ),
    # Two fields of one name would break every request for the entity.
    sa.Index(
        "uq_customization_custom_field_name",
        "tenant_id",
        "target",
        sa.text("(payload ->> 'name')"),
        unique=True,
        postgresql_where=sa.text("kind = 'custom_field'"),
    ),
    schema="meta",
)

#: The type of each custom field a tenant deleted, as long as the name is free:
#: the values are still in the records, and another field of that name must not
#: read them as something else. ``clearing_records`` says that they are being
#: removed, and how many there were (:mod:`erp_core.metadata.custom_fields`).
sa.Table(
    "deleted_custom_field",
    KERNEL_METADATA,
    id_column(),
    tenant_column(),
    sa.Column("target", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    # NULL when nobody recorded it: the field was deleted by other means.
    sa.Column("fieldtype", sa.Text),
    # The field held personal data; one that brings its values back does too.
    flag("personal_data"),
    sa.Column("clearing_records", sa.BigInteger),
    timestamp("deleted_at"),
    sa.Column("deleted_by", sa.Uuid),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint(
        "tenant_id", "target", "name", name="uq_deleted_custom_field_tenant_id_target_name"
    ),
    tenant_key(),
    user_key("deleted_by"),
    schema="meta",
)
