"""The kernel tables as the write layer sees them.

Every kernel table written by more than one package (kernel, API, worker,
CLI, modules) is named here once and imported everywhere it is written. The
columns and the key come from the definitions in :mod:`erp_core.kernel.schema`
(for an entity, from its YAML), so none is listed here.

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

from erp_core.kernel.schema.writes import kernel_table

__all__ = [
    "ATTACHMENT",
    "CHANGE_LOG",
    "CUSTOMIZATION",
    "CUSTOM_ENTITY",
    "CUSTOM_ENTITY_COPY",
    "CUSTOM_ENTITY_VERSION",
    "DEAD_LETTERS",
    "DELETED_CUSTOM_FIELD",
    "DOC_SHARE",
    "IDEMPOTENCY_KEY",
    "MODULE_PROFILE",
    "OUTBOX",
    "ROLE",
    "ROLE_PROFILE",
    "ROLE_PROFILE_ROLE",
    "SERVICE_ACCOUNT",
    "SERVICE_ACCOUNT_SECRET",
    "TENANT",
    "TENANT_ERASURES",
    "TENANT_MEMBER",
    "TENANT_MODULE",
    "USER",
    "USER_MODULE_PROFILE",
    "USER_PERMISSION",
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
TENANT: Final = kernel_table("core.tenant")
#: The user directory, shared by every tenant (a member table, no tenant column).
USER: Final = kernel_table("core.user")
#: Membership state per tenant and user (history: deactivation flips
#: ``is_active``, removal keeps the row).
TENANT_MEMBER: Final = kernel_table("core.tenant_member")
#: Modules enabled per tenant (``meta.tenant_module``, keyed by tenant and module).
TENANT_MODULE: Final = kernel_table("meta.tenant_module")

# ---------------------------------------------------------------------------
# Roles, profiles and grants
# ---------------------------------------------------------------------------
ROLE: Final = kernel_table("core.role")
ROLE_PROFILE: Final = kernel_table("core.role_profile")
ROLE_PROFILE_ROLE: Final = kernel_table("core.role_profile_role")
MODULE_PROFILE: Final = kernel_table("core.module_profile")
#: Role-profile and module-profile assignments, one row per user and profile.
USER_ROLE_PROFILE: Final = kernel_table("core.user_role_profile")
USER_MODULE_PROFILE: Final = kernel_table("core.user_module_profile")
#: Which records of a link's target a user may see.
USER_PERMISSION: Final = kernel_table("core.user_permission")
#: Role grants: a direct grant has no provenance (``granted_via_profile_id``
#: is NULL, unique through ``uq_user_role_direct``); a profile grant names its
#: profile (unique through ``uq_user_role_via_profile``). No primary key.
USER_ROLE: Final = kernel_table("core.user_role")

#: How many anonymizations a tenant has had.
TENANT_ERASURES: Final = kernel_table("core.tenant_erasures")

#: Answers kept for repeated requests, per person or service account.
IDEMPOTENCY_KEY: Final = kernel_table("core.idempotency_key")

#: Identities for programs and their hashed secrets (ADR 0014).
SERVICE_ACCOUNT: Final = kernel_table("core.service_account")
SERVICE_ACCOUNT_SECRET: Final = kernel_table("core.service_account_secret")

#: One document shared with one user (or every member) outside their roles.
DOC_SHARE: Final = kernel_table("core.doc_share")

# ---------------------------------------------------------------------------
# Per-user settings and tenant customizations
# ---------------------------------------------------------------------------
#: Saved list/report view settings and the per-user preference rows.
USER_VIEW_SETTINGS: Final = kernel_table("core.user_view_settings")
#: Tenant customizations (§8): property overrides, custom fields, matrix
#: overrides, themes; orphaned when their target disappears.
CUSTOMIZATION: Final = kernel_table("meta.customization")
#: The entities that companies made in the app (ADR 0016): what they work on, every
#: version that was in use, and which field has which copy column.
CUSTOM_ENTITY: Final = kernel_table("meta.custom_entity")
CUSTOM_ENTITY_VERSION: Final = kernel_table("meta.custom_entity_version")
CUSTOM_ENTITY_COPY: Final = kernel_table("meta.custom_entity_copy")
#: The deleted custom fields whose values may still be in the records.
DELETED_CUSTOM_FIELD: Final = kernel_table("meta.deleted_custom_field")

# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
#: Uploaded files and their claim on a document field (§20).
ATTACHMENT: Final = kernel_table("core.attachment")

# ---------------------------------------------------------------------------
# Events and audit
# ---------------------------------------------------------------------------
#: The transactional outbox: written with the change, stamped by the dispatcher.
OUTBOX: Final = kernel_table("events.outbox")
#: Messages whose handler failed for good, with its error.
DEAD_LETTERS: Final = kernel_table("events.dead_letters")
#: The audit trail (§19). Partitioned by ``created_at``, which is part of the key.
#: Append-only: :mod:`erp_core.kernel.audit` writes it and guards it.
CHANGE_LOG: Final = kernel_table("audit.change_log")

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
