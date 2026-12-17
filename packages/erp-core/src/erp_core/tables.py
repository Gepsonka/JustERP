"""The kernel tables as the write layer sees them: one definition per table.

Every kernel table written by more than one package (kernel, API, worker,
CLI, modules) is declared here once, with the union of the columns its
writers set and its real primary key (without the tenant column), and
imported everywhere it is written. A second :class:`~erp_core.data.Table`
for the same name with another definition is refused at import time, and
``tests/test_table_definitions.py`` fails on any duplicate literal
definition in the sources.

Tables with a single writer stay next to it (``erp_core.naming``,
``erp_core.metadata.sync``, ``erp_api.users``, ...). Modules import the
kernel tables they write from here (``erp_core.tables`` is public).

Tables the kernel's access and tenancy guards watch
(:mod:`erp_core.kernel.access_guards`) are declared here whatever their
number of writers: importing this module registers those write hooks, so a
writer that takes its :class:`~erp_core.data.Table` from here always writes
with the guards in place (the API, worker and CLI also call
:func:`~erp_core.kernel.access_guards.register_kernel_guards`, idempotent, at
startup).
"""

from __future__ import annotations

from typing import Final

from erp_core.data.writes import Table

__all__ = [
    "ATTACHMENT",
    "CHANGE_LOG",
    "CUSTOMIZATION",
    "DOC_SHARE",
    "MODULE_PROFILE",
    "OUTBOX",
    "ROLE",
    "ROLE_PROFILE",
    "ROLE_PROFILE_ROLE",
    "TENANT",
    "TENANT_MEMBER",
    "TENANT_MODULE",
    "USER",
    "USER_MODULE_PROFILE",
    "USER_ROLE",
    "USER_ROLE_PROFILE",
    "USER_VIEW_SETTINGS",
]

# ---------------------------------------------------------------------------
# Tenants, users and memberships
# ---------------------------------------------------------------------------
#: The tenant table itself: keyed by its own ``id`` and written by the
#: platform and the CLI before any tenant exists, so it has no tenant column
#: (updates name the tenant through the key: ``WHERE id = $n``).
TENANT: Final = Table(
    "core.tenant",
    columns=("name", "slug", "default_language", "allowed_languages", "modified_at"),
    tenant_column=None,
)
#: The user directory, shared by every tenant (a member table, no tenant column).
USER: Final = Table("core.user", columns=("active_tenant_id", "display_name"), tenant_column=None)
#: Membership state per tenant and user (history: deactivation flips
#: ``is_active``, removal keeps the row).
TENANT_MEMBER: Final = Table(
    "core.tenant_member",
    columns=(
        "is_active",
        "user_type",
        "default_company_id",
        "language",
        "time_zone",
        "deactivated_at",
        "deactivated_by",
    ),
    key=("user_id",),
)
#: Modules enabled per tenant (``meta.tenant_module``, keyed by tenant and module).
TENANT_MODULE: Final = Table("meta.tenant_module", columns=("state", "updated_at"), key=("module",))

# ---------------------------------------------------------------------------
# Roles, profiles and grants
# ---------------------------------------------------------------------------
ROLE: Final = Table("core.role", columns=("name", "description", "desk_access"))
ROLE_PROFILE: Final = Table("core.role_profile", columns=("name", "description"))
ROLE_PROFILE_ROLE: Final = Table(
    "core.role_profile_role", columns=(), key=("profile_id", "role_id")
)
MODULE_PROFILE: Final = Table(
    "core.module_profile", columns=("name", "description", "blocked_modules")
)
#: Role-profile and module-profile assignments, one row per user and profile.
USER_ROLE_PROFILE: Final = Table(
    "core.user_role_profile", columns=(), key=("user_id", "profile_id")
)
USER_MODULE_PROFILE: Final = Table(
    "core.user_module_profile", columns=(), key=("user_id", "profile_id")
)
#: Role grants: a direct grant has no provenance (``granted_via_profile_id``
#: is NULL, unique through ``uq_user_role_direct``); a profile grant names its
#: profile (unique through ``uq_user_role_via_profile``). No primary key.
USER_ROLE: Final = Table(
    "core.user_role", columns=(), key=("user_id", "role_id", "granted_via_profile_id")
)

#: One document shared with one user (or every member) outside their roles.
DOC_SHARE: Final = Table(
    "core.doc_share",
    columns=(
        "entity_key",
        "document_id",
        "shared_with_user_id",
        "can_write",
        "can_submit",
        "can_share",
        "created_by",
    ),
)

# ---------------------------------------------------------------------------
# Per-user settings and tenant customizations
# ---------------------------------------------------------------------------
#: Saved list/report view settings and the per-user preference rows.
USER_VIEW_SETTINGS: Final = Table(
    "core.user_view_settings",
    columns=(
        "name",
        "user_id",
        "entity_key",
        "view_type",
        "settings",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
    ),
)
#: Tenant customizations (§8): property overrides, custom fields, matrix
#: overrides, themes; orphaned when their target disappears.
CUSTOMIZATION: Final = Table(
    "meta.customization",
    columns=(
        "target",
        "kind",
        "payload",
        "created_by",
        "updated_at",
        "is_orphaned",
        "orphan_reason",
        "orphaned_at",
    ),
)

# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
#: Uploaded files and their claim on a document field (§20).
ATTACHMENT: Final = Table(
    "core.attachment",
    columns=(
        "parent_entity",
        "parent_id",
        "field_name",
        "storage_key",
        "filename",
        "content_type",
        "size_bytes",
        "checksum_sha256",
        "status",
        "uploaded_by",
        "attached_at",
        "deleted_at",
    ),
)

# ---------------------------------------------------------------------------
# Events and audit
# ---------------------------------------------------------------------------
#: The transactional outbox: written with the change, stamped by the dispatcher.
OUTBOX: Final = Table(
    "events.outbox",
    columns=("event_type", "entity_key", "document_id", "payload", "dispatched_at"),
)
#: The audit trail (§19). Partitioned by ``created_at``, which is part of the key.
#: Append-only: :mod:`erp_core.kernel.audit` writes it and guards it.
CHANGE_LOG: Final = Table(
    "audit.change_log",
    columns=("entity", "document_id", "action", "diff", "actor", "request_id"),
    key=("id", "created_at"),
)

# The kernel's access and tenancy guards are write hooks on the tables above
# (issue #360). The API, worker and CLI register them at startup
# (``register_kernel_guards``, idempotent); importing the module here registers
# them as well, so a script or test that writes these tables, importing its
# Table from this module, writes with the guards too. (Imported last: the
# guards module imports the tables above.)
import erp_core.kernel.access_guards  # noqa: E402, F401

# The audit hooks (issue #357) register on the tables above: importing them
# here puts them in place for every writer of a kernel table.
from erp_core.kernel import audit as _audit  # noqa: E402

del _audit

# The ``meta_changed`` publishers (issue #361) are kernel after-write hooks on
# the metadata tables; importing them here registers them for every writer.
from erp_core.kernel import meta_changed as _meta_changed  # noqa: E402

del _meta_changed
