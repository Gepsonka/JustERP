"""Tenant isolation suite: every endpoint, tenant A against tenant B (issue #6).

Tenant isolation is the engine's job (issue #343, ``ARCHITECTURE.md`` §5,
§6.4, §15.4, §22, §23): every statement carries its tenant, and the
runtime guard refuses any that does not. This suite proves it at the API.
Two real tenants A and B, each with a user, are seeded per test through the
same tables the API reads; everything seeded is deleted afterwards. The JWT
layer is stubbed via ``dependency_overrides`` (as in the other API tests);
only the database leg is real.

Every route the app serves — enumerated from the mounted routes, not the
OpenAPI schema — must be either covered by an isolation scenario in
:data:`ISOLATION_SCENARIOS` or listed in :data:`ISOLATION_ALLOWLIST` with
a one-line reason. A route in neither list FAILS
:func:`test_every_route_has_isolation_coverage` with a message telling the
next developer to add a scenario — that is how new endpoints are forced
into this suite.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.auth_admin import AuthConfig, AuthUserInfo, set_admin_client
from erp_api.main import create_app
from erp_api.realtime import hub
from erp_api.resource.attachments import attachment_store
from erp_api.users import VerifiedClaims, get_verified_claims
from erp_core import errors
from erp_core.db import close_pool
from erp_core.deps import (
    RequestContext,
    SignedInPerson,
    get_request_context,
    get_signed_in_person,
)
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.metadata.indexes import ensure_custom_field_index
from erp_core.storage import S3Settings
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from isolation_kit import Company, drop_companies, make_company
from made_entities import DEFINITIONS, TRIP, apply, changed
from scratch import (
    delete_node_rows,
    delete_widget_rows,
    disable_modules,
    drop_node,
    drop_widget,
    enable_modules,
    ensure_node,
    ensure_widget,
)
from settings_scratch import (
    SETTINGS,
    create_tables,
    delete_metadata,
    delete_rows,
    sync_metadata,
    write_module,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

COMPANY = "core.Company"
WIDGET = "t99.Widget"

#: Entities the resource scenarios run against. The resource routes are
#: generic — one handler serves every entity — so two representative
#: entities (core.Company and the scratch t99.Widget) prove the handler
#: scenario by scenario; ``test_isolation_entities.py`` covers every entity
#: and every module route.
ENTITIES: tuple[str, ...] = (COMPANY, WIDGET)

#: Fresh minimal create body per entity (required fields only).
_BODY_FOR: dict[str, dict[str, Any]] = {
    COMPANY: {"company_name": "Iso Co"},
    WIDGET: {"widget_name": "Iso Widget", "status": "Lead"},
}

#: Physical table per entity, for the admin-leg assertions.
_TABLE_FOR: dict[str, tuple[str, str]] = {
    COMPANY: ("core", "company"),
    WIDGET: ("t99", "widget"),
}

#: Route key ("METHOD path") -> isolation scenario test functions that
#: exercise it. The coverage test fails if a named scenario is missing, so
#: a route can never stay "covered" by a deleted test.
ISOLATION_SCENARIOS: dict[str, tuple[str, ...]] = {
    # Entities made in the app; their records: test_custom_entities_isolation.py.
    "GET /api/v1/entity-definitions": ("test_entity_definition_routes_are_tenant_scoped",),
    "POST /api/v1/entity-definitions": ("test_entity_definition_routes_are_tenant_scoped",),
    "GET /api/v1/entity-definitions/access": ("test_entity_definition_routes_are_tenant_scoped",),
    "PUT /api/v1/entity-definitions/access": ("test_entity_definition_routes_are_tenant_scoped",),
    "GET /api/v1/entity-definitions/{key}": ("test_entity_definition_routes_are_tenant_scoped",),
    "PUT /api/v1/entity-definitions/{key}": ("test_entity_definition_routes_are_tenant_scoped",),
    "DELETE /api/v1/entity-definitions/{key}": ("test_entity_definition_routes_are_tenant_scoped",),
    "POST /api/v1/entity-definitions/{key}/check": (
        "test_entity_definition_routes_are_tenant_scoped",
    ),
    "POST /api/v1/entity-definitions/{key}/apply": (
        "test_entity_definition_routes_are_tenant_scoped",
    ),
    "POST /api/v1/entity-definitions/{key}/restore": (
        "test_entity_definition_routes_are_tenant_scoped",
    ),
    "GET /api/v1/entity-definitions/{key}/versions": (
        "test_entity_definition_routes_are_tenant_scoped",
    ),
    "GET /api/v1/entity-definitions/{key}/versions/{applied_version}": (
        "test_entity_definition_routes_are_tenant_scoped",
    ),
    "GET /api/v1/resource/{entity}": (
        "test_resource_list_returns_only_own_rows",
        "test_filters_cannot_reach_other_tenant",
        "test_cursor_from_other_tenant_cannot_leak",
    ),
    "POST /api/v1/resource/{entity}": ("test_resource_create_always_lands_in_own_tenant",),
    "GET /api/v1/resource/{entity}/{document_id}": (
        "test_resource_get_and_patch_cross_tenant_are_404_and_unchanged",
    ),
    "PATCH /api/v1/resource/{entity}/{document_id}": (
        "test_resource_get_and_patch_cross_tenant_are_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/search": ("test_search_returns_only_own_rows",),
    "GET /api/v1/resource/{entity}/aggregate": ("test_aggregate_returns_only_own_rows",),
    "POST /api/v1/resource/{entity}/{document_id}/actions/{action}": (
        "test_lifecycle_actions_cross_tenant_are_404_and_unchanged",
    ),
    "DELETE /api/v1/resource/{entity}/{document_id}": (
        "test_resource_delete_cross_tenant_is_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/rights": ("test_rights_cross_tenant_are_404",),
    "GET /api/v1/resource/{entity}/{document_id}/timeline": (
        "test_timeline_cross_tenant_is_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/children": (
        "test_tree_endpoints_cross_tenant_are_404",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/ancestors": (
        "test_tree_endpoints_cross_tenant_are_404",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/comments": (
        "test_comments_cross_tenant_are_404_and_unchanged",
    ),
    "POST /api/v1/resource/{entity}/{document_id}/comments": (
        "test_comments_cross_tenant_are_404_and_unchanged",
    ),
    "PATCH /api/v1/resource/{entity}/{document_id}/comments/{comment_id}": (
        "test_comments_cross_tenant_are_404_and_unchanged",
    ),
    "DELETE /api/v1/resource/{entity}/{document_id}/comments/{comment_id}": (
        "test_comments_cross_tenant_are_404_and_unchanged",
    ),
    "POST /api/v1/resource/{entity}/attachments/uploads": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "POST /api/v1/resource/{entity}/{document_id}/attachments/uploads": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "POST /api/v1/resource/{entity}/attachments/{attachment_id}/finalize": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/attachments": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/attachments/{attachment_id}": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "DELETE /api/v1/resource/{entity}/attachments/{attachment_id}": (
        "test_attachments_cross_tenant_are_404_and_unchanged",
    ),
    "GET /api/v1/resource/{entity}/{document_id}/mentionable": (
        "test_mentionable_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/resource/{entity}/bulk": ("test_bulk_cross_tenant_is_404_and_unchanged",),
    "GET /api/v1/meta/{entity}": (
        "test_metadata_custom_field_never_leaks",
        "test_metadata_etag_is_tenant_scoped",
    ),
    "GET /api/v1/meta/{entity}/views/{view_type}": ("test_metadata_etag_is_tenant_scoped",),
    "GET /api/v1/meta/{entity}/views/{view_type}/preferences": (
        "test_preferences_are_caller_and_tenant_scoped",
    ),
    "PUT /api/v1/meta/{entity}/views/{view_type}/preferences": (
        "test_preferences_are_caller_and_tenant_scoped",
    ),
    "GET /api/v1/meta/{entity}/custom-fields": ("test_custom_field_routes_are_tenant_scoped",),
    "POST /api/v1/meta/{entity}/custom-fields": ("test_custom_field_routes_are_tenant_scoped",),
    "PATCH /api/v1/meta/{entity}/custom-fields/{field_name}": (
        "test_custom_field_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/meta/{entity}/custom-fields/{field_name}": (
        "test_custom_field_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/{entity}/custom-fields/{field_name}/values": (
        "test_deleted_custom_field_values_are_tenant_scoped",
    ),
    "POST /api/v1/meta/{entity}/custom-fields/{field_name}/clear-values": (
        "test_deleted_custom_field_values_are_tenant_scoped",
    ),
    "GET /api/v1/meta/{entity}/workflow": ("test_workflow_routes_are_tenant_scoped",),
    "PUT /api/v1/meta/{entity}/workflow": ("test_workflow_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/{entity}/workflow": ("test_workflow_routes_are_tenant_scoped",),
    "GET /api/v1/meta/{entity}/customizations": ("test_layout_routes_are_tenant_scoped",),
    "POST /api/v1/meta/{entity}/view-patches": ("test_layout_routes_are_tenant_scoped",),
    "PATCH /api/v1/meta/{entity}/view-patches/{view}": ("test_layout_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/{entity}/view-patches/{view}": ("test_layout_routes_are_tenant_scoped",),
    "POST /api/v1/meta/{entity}/property-overrides": ("test_layout_routes_are_tenant_scoped",),
    "PATCH /api/v1/meta/{entity}/property-overrides/{field}/{prop}": (
        "test_layout_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/meta/{entity}/property-overrides/{field}/{prop}": (
        "test_layout_routes_are_tenant_scoped",
    ),
    "POST /api/v1/meta/{entity}/customizations/preview": ("test_layout_routes_are_tenant_scoped",),
    "GET /api/v1/meta/{entity}/orphans": ("test_layout_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/{entity}/customizations/{customization_id}": (
        "test_layout_routes_are_tenant_scoped",
    ),
    "POST /api/v1/meta/{entity}/customizations/{customization_id}/repoint": (
        "test_layout_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/navigation": ("test_navigation_is_tenant_scoped",),
    "GET /api/v1/meta/features": ("test_features_are_tenant_scoped",),
    "GET /api/v1/tax/providers": ("test_tax_provider_catalog_is_tenant_scoped",),
    "GET /api/v1/countries": ("test_country_catalog_is_tenant_scoped",),
    "GET /api/v1/countries/{code}": ("test_country_catalog_is_tenant_scoped",),
    "GET /api/v1/meta/theme": ("test_theme_routes_are_tenant_scoped",),
    "PUT /api/v1/meta/theme": ("test_theme_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/theme": ("test_theme_routes_are_tenant_scoped",),
    "GET /api/v1/companies/{company_id}/hints": ("test_company_hints_are_tenant_scoped",),
    "GET /api/v1/meta/theme/companies/{company_id}": (
        "test_company_theme_routes_are_tenant_scoped",
    ),
    "PUT /api/v1/meta/theme/companies/{company_id}": (
        "test_company_theme_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/meta/theme/companies/{company_id}": (
        "test_company_theme_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/branding": ("test_branding_routes_are_tenant_scoped",),
    "PUT /api/v1/meta/branding/{kind}": ("test_branding_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/branding/{kind}": ("test_branding_routes_are_tenant_scoped",),
    "GET /api/v1/meta/branding/{kind}/content": ("test_branding_routes_are_tenant_scoped",),
    "GET /api/v1/meta/branding/companies/{company_id}": ("test_branding_routes_are_tenant_scoped",),
    "PUT /api/v1/meta/branding/companies/{company_id}/{kind}": (
        "test_branding_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/meta/branding/companies/{company_id}/{kind}": (
        "test_branding_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/branding/companies/{company_id}/{kind}/content": (
        "test_branding_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/theme/mode": ("test_theme_mode_is_caller_and_tenant_scoped",),
    "PUT /api/v1/meta/theme/mode": ("test_theme_mode_is_caller_and_tenant_scoped",),
    "GET /api/v1/openapi.json": (
        "test_tenant_openapi_never_leaks_custom_fields",
        "test_tenant_openapi_reflects_custom_field_lifecycle",
    ),
    "POST /api/v1/session/switch-tenant": (
        "test_switch_tenant_to_foreign_tenant_is_403",
        "test_revoked_membership_is_401_immediately",
    ),
    "GET /api/v1/settings/{entity}": ("test_settings_get_never_leaks_across_tenants",),
    "PATCH /api/v1/settings/{entity}": ("test_settings_patch_never_leaks_across_tenants",),
    "GET /api/v1/realtime/stream": ("test_realtime_stream_is_tenant_isolated",),
    "GET /api/v1/modules": (
        "test_module_catalog_is_tenant_scoped",
        "test_module_enable_disable_are_tenant_scoped",
    ),
    "GET /api/v1/modules/{name}": ("test_module_catalog_is_tenant_scoped",),
    "POST /api/v1/modules/{name}/enable": ("test_module_enable_disable_are_tenant_scoped",),
    "POST /api/v1/modules/{name}/disable": ("test_module_enable_disable_are_tenant_scoped",),
    "GET /api/v1/meta/frontend-modules": ("test_frontend_module_listing_is_tenant_scoped",),
    "GET /api/v1/frontend-modules/{module}/{version}/{path:path}": (
        "test_frontend_bundle_serving_is_installed_only",
    ),
    "GET /api/v1/meta/string-overrides": ("test_string_override_routes_are_tenant_scoped",),
    "POST /api/v1/meta/string-overrides": ("test_string_override_routes_are_tenant_scoped",),
    "DELETE /api/v1/meta/string-overrides/{override_id}": (
        "test_string_override_routes_are_tenant_scoped",
    ),
    "GET /api/v1/meta/strings": ("test_strings_catalog_never_leaks_across_tenants",),
    "GET /api/v1/tenants/current": ("test_tenants_current_is_caller_scoped",),
    "PATCH /api/v1/tenants/current": ("test_tenant_language_update_stays_in_own_tenant",),
    "POST /api/v1/shares": ("test_shares_cross_tenant_are_denied_and_empty",),
    "GET /api/v1/shares": ("test_shares_cross_tenant_are_denied_and_empty",),
    "DELETE /api/v1/shares/{share_id}": ("test_shares_cross_tenant_are_denied_and_empty",),
    "GET /api/v1/permissions/inspect": ("test_inspector_cross_tenant_user_is_404",),
    "GET /api/v1/access/users": ("test_access_routes_are_tenant_scoped",),
    "GET /api/v1/access/roles": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/roles": ("test_access_routes_are_tenant_scoped",),
    "PATCH /api/v1/access/roles/{role_id}": ("test_access_routes_are_tenant_scoped",),
    "DELETE /api/v1/access/roles/{role_id}": ("test_access_routes_are_tenant_scoped",),
    "GET /api/v1/access/role-profiles": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/role-profiles": ("test_access_routes_are_tenant_scoped",),
    "GET /api/v1/access/role-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "PATCH /api/v1/access/role-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "DELETE /api/v1/access/role-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/role-profiles/{profile_id}/members": (
        "test_access_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/access/role-profiles/{profile_id}/members/{user_id}": (
        "test_access_routes_are_tenant_scoped",
    ),
    "GET /api/v1/access/module-profiles": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/module-profiles": ("test_access_routes_are_tenant_scoped",),
    "GET /api/v1/access/module-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "PATCH /api/v1/access/module-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "DELETE /api/v1/access/module-profiles/{profile_id}": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/module-profiles/{profile_id}/members": (
        "test_access_routes_are_tenant_scoped",
    ),
    "DELETE /api/v1/access/module-profiles/{profile_id}/members/{user_id}": (
        "test_access_routes_are_tenant_scoped",
    ),
    "GET /api/v1/access/user-permissions": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/user-permissions": ("test_access_routes_are_tenant_scoped",),
    "POST /api/v1/access/user-permissions/bulk": ("test_access_routes_are_tenant_scoped",),
    "DELETE /api/v1/access/user-permissions/{permission_id}": (
        "test_access_routes_are_tenant_scoped",
    ),
    "GET /api/v1/access/service-accounts": ("test_service_accounts_are_tenant_scoped",),
    "POST /api/v1/access/service-accounts": ("test_service_accounts_are_tenant_scoped",),
    "GET /api/v1/access/service-accounts/record-types": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "GET /api/v1/access/service-accounts/{account_id}": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "PATCH /api/v1/access/service-accounts/{account_id}": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "DELETE /api/v1/access/service-accounts/{account_id}": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "POST /api/v1/access/service-accounts/{account_id}/secrets": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "DELETE /api/v1/access/service-accounts/{account_id}/secrets/{secret_id}": (
        "test_service_accounts_are_tenant_scoped",
    ),
    "GET /api/v1/access/matrix": ("test_access_routes_are_tenant_scoped",),
    "PUT /api/v1/access/matrix/cells": ("test_access_routes_are_tenant_scoped",),
    "DELETE /api/v1/access/matrix/cells": ("test_access_routes_are_tenant_scoped",),
    "GET /api/v1/users": ("test_users_routes_are_tenant_scoped",),
    "GET /api/v1/users/assignables": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/users/invite": ("test_users_routes_are_tenant_scoped",),
    "GET /api/v1/users/{user_id}": ("test_users_routes_are_tenant_scoped",),
    "PATCH /api/v1/users/{user_id}": ("test_users_routes_are_tenant_scoped",),
    "DELETE /api/v1/users/{user_id}": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/users/{user_id}/deactivate": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/users/{user_id}/reactivate": ("test_users_routes_are_tenant_scoped",),
    "GET /api/v1/users/{user_id}/sessions": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/users/{user_id}/sign-out": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/users/{user_id}/force-password-reset": ("test_users_routes_are_tenant_scoped",),
    "GET /api/v1/invitations": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/invitations/{invitation_id}/resend": ("test_users_routes_are_tenant_scoped",),
    "POST /api/v1/invitations/{invitation_id}/revoke": ("test_users_routes_are_tenant_scoped",),
    "GET /api/v1/invitations/pending": ("test_users_self_service_is_caller_scoped",),
    "POST /api/v1/invitations/accept": ("test_users_self_service_is_caller_scoped",),
    "GET /api/v1/my-files": ("test_my_files_stay_in_the_tenant_they_were_made_in",),
    "GET /api/v1/my-files/{module}/{file_id}/download": (
        "test_my_files_stay_in_the_tenant_they_were_made_in",
    ),
    "POST /api/v1/my-files/{module}/{file_id}/repeat": (
        "test_my_files_stay_in_the_tenant_they_were_made_in",
    ),
    "GET /api/v1/profile": ("test_users_self_service_is_caller_scoped",),
    "PATCH /api/v1/profile": ("test_users_self_service_is_caller_scoped",),
    "POST /api/v1/profile/sign-out-everywhere": ("test_users_self_service_is_caller_scoped",),
}

#: Route key -> why it carries no tenant data and needs no scenario.
ISOLATION_ALLOWLIST: dict[str, str] = {
    "GET /health": "liveness probe: no auth, no tenant data",
    "GET /docs": "ReDoc page: no auth, no tenant data",
    "GET /openapi.json": "OpenAPI schema: route shapes only, no tenant data",
    "GET /api/v1/entity-definitions/schema": "the rules of a definition, the same for everybody",
    "GET /api/v1/me": "returns only the caller's own identity (see test below)",
    "GET /api/v1/session/tenants": (
        "returns only the caller's own memberships (id/name/slug), like /me"
    ),
    "GET /internal/v1/token-claims/{user_id}": (
        "sign-in service only (shared secret); a user's own claims, never "
        "tenant business data; covered by apps/api/tests/test_internal_claims.py"
    ),
    # Platform API (issue #104, slice 2): operator-only routes guarded by
    # the platform_admin claim; owner-level connections, never tenant
    # transactions, and responses carry only platform-level facts (names,
    # states, tenant counts) — no tenant business data. Isolation is
    # proved by apps/api/tests/test_platform.py (403s, no-data responses).
    "GET /api/v1/platform/health": "operator health: counts only, no tenant data",
    "GET /api/v1/platform/tenants": "operator tenant list: slugs/names/counts, no personal data",
    "POST /api/v1/platform/tenants": "operator tenant create: echoes request input only",
    "GET /api/v1/platform/tenants/{slug}": (
        "operator tenant detail: modules/counts, no personal data"
    ),
    "POST /api/v1/platform/tenants/{slug}/modules/{module}/enable": (
        "operator enable: module-name plans only, no tenant data"
    ),
    "POST /api/v1/platform/tenants/{slug}/modules/{module}/disable": (
        "operator disable: module-name plans only, no tenant data"
    ),
    "GET /api/v1/platform/modules": "operator catalog: versions/states/counts, no tenant data",
    "POST /api/v1/platform/modules/{name}/install": "operator job create: plan/job only",
    "POST /api/v1/platform/modules/{name}/upgrade": "operator job create: plan/job only",
    "POST /api/v1/platform/modules/{name}/uninstall": "operator job create: plan/job only",
    "GET /api/v1/platform/jobs/{job_id}": "operator job read: progress/log only, 403 for tenants",
    # Static reference UI (ARCHITECTURE.md §9.14): no auth, no tenant data.
    # /docs/tenant is a static shell — the per-tenant fetch happens in the
    # browser with a pasted token, so nothing tenant-specific is served.
    "GET /redoc": "redirect to /docs: no auth, no tenant data",
    "GET /docs/tenant": (
        "static ReDoc shell: no auth; the per-tenant document is fetched in "
        "the browser, nothing tenant-specific served"
    ),
    "GET /docs/docs-tenant.js": "static loader script: no auth, no tenant data",
    "GET /docs/redoc.standalone.js": (
        "vendored ReDoc bundle: versioned static asset, no tenant data"
    ),
    "HEAD /openapi.json": (
        "HEAD mirror of the static OpenAPI schema: route shapes only, no tenant data"
    ),
    # The language registry is public; the default/allowed/current members
    # are the caller's own tenant settings (like /me and /api/v1/session/tenants).
    "GET /api/v1/meta/languages": (
        "public language registry; default/allowed/current are the caller's own settings"
    ),
}

_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def _served_routes() -> tuple[set[str], set[str]]:
    """``(kernel_routes, module_routes)`` the app serves (issue #222).

    Enumerated from the mounted routes — not the OpenAPI schema — via
    :func:`erp_api.module_routers.iter_served_routes`, which expands the
    deferred ``include_router`` entries every FastAPI version keeps in
    ``app.routes`` (a plain ``isinstance(route, APIRoute)`` walk only sees
    routes declared directly on the app and silently misses every router
    mount — issue #221 follow-up). Module routes are attributed via
    ``app.state.module_route_paths`` (recorded by
    :func:`erp_api.module_routers.mount_module_routers`, both the default
    ``/api/v1/m/{module}`` mounts and stable ``api_prefix`` aliases); the
    kernel gate below covers kernel routes, ``test_isolation_modules.py``
    walks every module route. A route that is neither kernel-covered nor
    module-attributed still fails loudly: no route ships without an owner.
    """
    from erp_api.module_routers import iter_served_routes

    app = create_app()
    module_paths = set(getattr(app.state, "module_route_paths", frozenset()))
    served: set[str] = set()
    for path, methods in iter_served_routes(app.routes):
        for method in methods:
            if method.lower() in _HTTP_METHODS:
                served.add(f"{method.upper()} {path}")
    return served - module_paths, served & module_paths


def _openapi_routes() -> set[str]:
    """Every kernel "METHOD path" the app serves (see :func:`_served_routes`)."""
    kernel_routes, _module_routes = _served_routes()
    return kernel_routes


def _kernel_snapshot_operations() -> set[str]:
    """``METHOD path`` pairs of the committed kernel snapshot (issue #221)."""
    snapshot = Path(__file__).resolve().parents[3] / "apps" / "api" / "openapi" / "kernel.v1.json"
    spec = json.loads(snapshot.read_text(encoding="utf-8"))
    operations: set[str] = set()
    paths = spec.get("paths", {})
    if not isinstance(paths, dict):
        return operations
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        for method in item:
            if method.lower() in _HTTP_METHODS:
                operations.add(f"{method.upper()} {path}")
    return operations


def _served_template(key: str) -> str:
    """Normalize served ``{name:convertor}`` templates to OpenAPI ``{name}`` params."""
    method, _, path = key.partition(" ")
    return f"{method} {re.sub(r'\{([^{}:]+):[^{}]*\}', r'{\1}', path)}"


def test_every_route_has_isolation_coverage() -> None:
    """Every route is covered by a scenario or allowlisted, or this fails.

    When adding an endpoint, add its isolation scenario to
    :data:`ISOLATION_SCENARIOS` (and write the scenario), or a one-line
    reason to :data:`ISOLATION_ALLOWLIST` if it carries no tenant data.
    Module routes (webhooks, CRM, ...) are covered by their owning
    module's own isolation suite instead — they are found here (the gate
    fails when a served route has no owner at all) but asserted there.
    """
    missing = [
        name
        for names in ISOLATION_SCENARIOS.values()
        for name in names
        if not (name.startswith("test_") and callable(globals().get(name)))
    ]
    assert not missing, (
        f"ISOLATION_SCENARIOS names missing test functions: {missing}; "
        "a route can never stay covered by a deleted test"
    )
    kernel_routes, _module_routes = _served_routes()
    uncovered = sorted(kernel_routes - set(ISOLATION_SCENARIOS) - set(ISOLATION_ALLOWLIST))
    assert not uncovered, (
        f"routes without isolation coverage: {uncovered}; add an isolation scenario "
        "to ISOLATION_SCENARIOS in apps/api/tests/test_isolation.py (and write it), "
        "or a one-line reason to ISOLATION_ALLOWLIST if the route carries no tenant data"
    )
    # The gate itself must not go hollow: a broken enumerator (the
    # pre-#221 APIRoute-only walk saw 2 of ~139 kernel routes on this
    # FastAPI version and passed vacuously) would green-light anything.
    # The kernel serves well over a hundred routes, and every operation
    # of the committed kernel snapshot must be among the served routes.
    assert len(kernel_routes) >= 100, (
        f"only {len(kernel_routes)} kernel routes enumerated: the route walk "
        "is broken and the coverage check above would pass vacuously"
    )
    documented = _kernel_snapshot_operations()
    assert documented, "kernel.v1.json carries no operations"
    served_templates = {_served_template(key) for key in kernel_routes}
    missing_from_app = sorted(documented - served_templates)
    assert not missing_from_app, (
        f"kernel snapshot operations with no served route: {missing_from_app}; "
        "the enumerator or the snapshot split is broken"
    )


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"iso6-{tag}-{user_id.hex}@test.example"
    slug = f"iso6-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Iso6 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    """Drop the process-wide engine pool after each test (fresh event loop)."""
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            # Tenant-scoped (unlike the older global-target deletes): two
            # suites sharing one database must never wipe each other's rows.
            for tenant in (tenant_a, tenant_b):
                for target in (COMPANY, WIDGET):
                    await admin.execute(
                        "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
                        target,
                        tenant["tenant_id"],
                    )
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.attachment WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.comment WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.doc_share WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.company WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                # Last: the audit triggers on role/user_role fire during
                # teardown, so their rows are cleaned up here too.
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await disable_modules(admin, tenant["tenant_id"])
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for tenant in (tenant_a, tenant_b):
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    def _person() -> SignedInPerson:
        return SignedInPerson(member["user_id"], str(member["tenant_id"]))

    app.dependency_overrides[get_request_context] = _override
    app.dependency_overrides[get_signed_in_person] = _person
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _fresh_body(entity: str) -> dict[str, Any]:
    return dict(_BODY_FOR[entity])


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _tenant_row_count(admin: asyncpg.Connection, entity: str, tenant_id: UUID) -> object:
    schema, table = _TABLE_FOR[entity]
    query = f"SELECT count(*) FROM {schema}.{table} WHERE tenant_id = $1"
    return await admin.fetchval(query, tenant_id)


@pytest.mark.parametrize("entity", ENTITIES)
async def test_resource_get_and_patch_cross_tenant_are_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's token gets 404 on tenant A's documents, and changes nothing."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()

    assert (
        await _request(app_b, "GET", f"/api/v1/resource/{entity}/{document['id']}")
    ).status_code == 404

    patched = await _request(
        app_b,
        "PATCH",
        f"/api/v1/resource/{entity}/{document['id']}",
        json={"version": document["version"], **_fresh_body(entity)},
    )
    assert patched.status_code == 404

    reread = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document['id']}")
    assert reread.status_code == 200
    assert reread.json() == document

    admin = await _admin()
    try:
        assert await _tenant_row_count(admin, entity, seed["tenant_b"]["tenant_id"]) == 0
    finally:
        await admin.close()


@pytest.mark.parametrize("entity", ENTITIES)
async def test_rights_cross_tenant_are_404(seed: dict[str, Any], entity: str) -> None:
    """Tenant B learns nothing about tenant A's document, not even that it exists."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    rights = f"/api/v1/resource/{entity}/{created.json()['id']}/rights"

    own = await _request(app_a, "GET", rights)
    assert own.json() == {"write": True, "read_only_fields": []}

    foreign = await _request(app_b, "GET", rights)
    missing = await _request(app_b, "GET", f"/api/v1/resource/{entity}/{uuid.uuid4()}/rights")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["title"] == missing.json()["title"]


@pytest.mark.parametrize("entity", ENTITIES)
async def test_timeline_cross_tenant_is_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's token gets 404 on tenant A's timeline and never its rows."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()

    foreign = await _request(app_b, "GET", f"/api/v1/resource/{entity}/{document['id']}/timeline")
    assert foreign.status_code == 404

    own = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document['id']}/timeline")
    assert own.status_code == 200, own.text
    assert own.json()["items"], "the owner's timeline shows the creation"

    # Scoped to the document: tenant B's own membership seeding commits
    # role/user_role audit rows, which are unrelated to this scenario.
    admin = await _admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1 AND document_id = $2",
                seed["tenant_b"]["tenant_id"],
                document["id"],
            )
            == 0
        )
    finally:
        await admin.close()


async def test_tree_endpoints_cross_tenant_are_404(seed: dict[str, Any]) -> None:
    """Tenant B's token gets 404 on tenant A's tree endpoints (issue #263).

    The scratch ``t99.Node`` stands in for every tree entity: the
    children and ancestors endpoints answer 404 for foreign documents
    exactly like reads, and the owner's own path keeps working.
    """
    admin = await _admin()
    try:
        await ensure_node(admin)
        root = uuid.uuid4()
        child = uuid.uuid4()
        await admin.execute(
            "INSERT INTO t99.node (id, tenant_id, name, title, parent) VALUES "
            "($1, $2, 'ISO6-TROOT', 'troot', NULL),"
            "($3, $2, 'ISO6-TKID', 'tkid', $1)",
            root,
            seed["tenant_a"]["tenant_id"],
            child,
        )
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])
        try:
            for path in (
                f"/api/v1/resource/t99.Node/{root}/children",
                f"/api/v1/resource/t99.Node/{child}/ancestors",
            ):
                foreign = await _request(app_b, "GET", path)
                assert foreign.status_code == 404, (path, foreign.text)
            own_children = await _request(
                app_a, "GET", f"/api/v1/resource/t99.Node/{root}/children"
            )
            assert own_children.status_code == 200, own_children.text
            assert [item["title"] for item in own_children.json()["items"]] == ["tkid"]
            own_ancestors = await _request(
                app_a, "GET", f"/api/v1/resource/t99.Node/{child}/ancestors"
            )
            assert own_ancestors.status_code == 200, own_ancestors.text
            assert [item["title"] for item in own_ancestors.json()["items"]] == ["troot"]
        finally:
            await delete_node_rows(admin, seed["tenant_a"]["tenant_id"])
            await delete_node_rows(admin, seed["tenant_b"]["tenant_id"])
    finally:
        try:
            await drop_node(admin)
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest.mark.parametrize("entity", ENTITIES)
async def test_comments_cross_tenant_are_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's token gets 404 on tenant A's comments and changes nothing."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()
    base = f"/api/v1/resource/{entity}/{document['id']}/comments"

    made = await _request(app_a, "POST", base, json={"body": "hello"})
    assert made.status_code == 201, made.text
    item = f"{base}/{made.json()['id']}"

    assert (await _request(app_b, "GET", base)).status_code == 404
    assert (await _request(app_b, "POST", base, json={"body": "intrude"})).status_code == 404
    assert (await _request(app_b, "PATCH", item, json={"body": "intrude"})).status_code == 404
    assert (await _request(app_b, "DELETE", item)).status_code == 404

    # Tenant A's comment is unchanged, and tenant B wrote nothing anywhere.
    listed = await _request(app_a, "GET", base)
    assert listed.status_code == 200, listed.text
    assert [row["body"] for row in listed.json()["items"]] == ["hello"]

    admin = await _admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM core.comment WHERE tenant_id = $1",
                seed["tenant_b"]["tenant_id"],
            )
            == 0
        )
    finally:
        await admin.close()


class _FakeS3:
    """In-memory S3 double for the isolation attachment scenario (no network)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        return f"https://fake-s3.test/{operation}/{Params['Key']}?exp={ExpiresIn}"

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise _FakeMissing
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        if Key not in self.objects:
            raise _FakeMissing
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}


class _FakeMissing(Exception):
    """Missing-key error shaped like botocore's (``response`` + name)."""

    def __init__(self) -> None:
        super().__init__("NoSuchKey")
        self.response = {"Error": {"Code": "NoSuchKey"}}


def _app_with_fake_s3(member: dict[str, UUID], fake: _FakeS3) -> FastAPI:
    app = _app_for(member)

    def _override_store() -> tuple[_FakeS3, S3Settings]:
        return fake, S3Settings(
            endpoint_url="https://fake-s3.test",
            access_key="test",
            secret_key="test",
            bucket="justerp-test",
        )

    app.dependency_overrides[attachment_store] = _override_store
    return app


@pytest.mark.parametrize("entity", ENTITIES)
async def test_attachments_cross_tenant_are_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's token gets 404 on tenant A's files and changes nothing."""
    fake = _FakeS3()
    app_a = _app_with_fake_s3(seed["tenant_a"], fake)
    app_b = _app_with_fake_s3(seed["tenant_b"], fake)

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    uploads = f"/api/v1/resource/{entity}/{document_id}/attachments/uploads"

    requested = await _request(
        app_a,
        "POST",
        uploads,
        json={"filename": "own.pdf", "size": 5, "content_type": "application/pdf"},
    )
    assert requested.status_code == 201, requested.text
    attachment_id = requested.json()["id"]
    item = f"/api/v1/resource/{entity}/attachments/{attachment_id}"

    admin = await _admin()
    try:
        key = await admin.fetchval(
            "SELECT storage_key FROM core.attachment WHERE id = $1", UUID(attachment_id)
        )
    finally:
        await admin.close()
    fake.objects[str(key)] = b"hello"
    finalized = await _request(app_a, "POST", f"{item}/finalize", json={})
    assert finalized.status_code == 200, finalized.text

    # Every route touching A's file or document 404s for B...
    assert (
        await _request(app_b, "GET", f"/api/v1/resource/{entity}/{document_id}/attachments")
    ).status_code == 404
    assert (await _request(app_b, "GET", item)).status_code == 404
    assert (await _request(app_b, "DELETE", item)).status_code == 404
    assert (
        await _request(
            app_b,
            "POST",
            uploads,
            json={"filename": "evil.pdf", "size": 5, "content_type": "application/pdf"},
        )
    ).status_code == 404
    assert (await _request(app_b, "POST", f"{item}/finalize", json={})).status_code == 404
    # ...while a parentless upload lands in B's own tenant, like any create.
    own = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{entity}/attachments/uploads",
        json={"filename": "mine.pdf", "size": 5, "content_type": "application/pdf"},
    )
    assert own.status_code == 201, own.text

    # A's file is unchanged and downloadable; B holds only its own pending row.
    listed = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document_id}/attachments")
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()["items"]] == [attachment_id]
    admin = await _admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT status FROM core.attachment WHERE id = $1", UUID(attachment_id)
            )
            == "attached"
        )
        assert await _tenant_row_count(admin, entity, seed["tenant_b"]["tenant_id"]) == 0
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM core.attachment WHERE tenant_id = $1",
                seed["tenant_b"]["tenant_id"],
            )
            == 1
        )
    finally:
        await admin.close()


@pytest.mark.parametrize("entity", ENTITIES)
async def test_mentionable_cross_tenant_is_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's token gets 404 on tenant A's mentionable and learns nothing."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()
    base = f"/api/v1/resource/{entity}/{document['id']}/mentionable"

    foreign = await _request(app_b, "GET", base)
    assert foreign.status_code == 404

    own = await _request(app_a, "GET", base)
    assert own.status_code == 200, own.text
    assert own.json()["items"], "the owner's mentionable lists its members"


@pytest.mark.parametrize("entity", ENTITIES)
async def test_lifecycle_actions_cross_tenant_are_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Lifecycle transitions on a foreign document are 404, never 403-leaking."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()
    actions = f"/api/v1/resource/{entity}/{document['id']}/actions"

    for action in ("submit", "cancel", "amend"):
        foreign = await _request(
            app_b, "POST", f"{actions}/{action}", json={"version": document["version"]}
        )
        assert foreign.status_code == 404

    reread = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document['id']}")
    assert reread.status_code == 200
    assert reread.json() == document

    admin = await _admin()
    try:
        assert await _tenant_row_count(admin, entity, seed["tenant_b"]["tenant_id"]) == 0
    finally:
        await admin.close()


@pytest.mark.parametrize("entity", ENTITIES)
async def test_resource_delete_cross_tenant_is_404_and_unchanged(
    seed: dict[str, Any], entity: str
) -> None:
    """Tenant B's delete of tenant A's document is 404 and removes nothing."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()

    foreign = await _request(
        app_b,
        "DELETE",
        f"/api/v1/resource/{entity}/{document['id']}",
        json={"version": document["version"]},
    )
    assert foreign.status_code == 404

    reread = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document['id']}")
    assert reread.status_code == 200
    assert reread.json() == document

    admin = await _admin()
    try:
        assert await _tenant_row_count(admin, entity, seed["tenant_b"]["tenant_id"]) == 0
    finally:
        await admin.close()


@pytest.mark.parametrize("entity", ENTITIES)
async def test_resource_list_returns_only_own_rows(seed: dict[str, Any], entity: str) -> None:
    """Listing with tenant A's token never contains tenant B's rows."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    doc_a = (
        await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    ).json()
    doc_b = (
        await _request(app_b, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    ).json()

    listed_a = await _request(app_a, "GET", f"/api/v1/resource/{entity}")
    assert listed_a.status_code == 200
    assert [item["id"] for item in listed_a.json()["items"]] == [doc_a["id"]]

    listed_b = await _request(app_b, "GET", f"/api/v1/resource/{entity}")
    assert listed_b.status_code == 200
    assert [item["id"] for item in listed_b.json()["items"]] == [doc_b["id"]]


@pytest.mark.parametrize("entity", ENTITIES)
async def test_resource_create_always_lands_in_own_tenant(
    seed: dict[str, Any], entity: str
) -> None:
    """A create carrying tenant B's id (or owner) is rejected; a clean one lands in A."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    tenant_b = seed["tenant_b"]["tenant_id"]
    user_b = seed["tenant_b"]["user_id"]

    spoofed_tenant = await _request(
        app_a,
        "POST",
        f"/api/v1/resource/{entity}",
        json={**_fresh_body(entity), "tenant_id": str(tenant_b)},
    )
    assert spoofed_tenant.status_code == 400

    spoofed_owner = await _request(
        app_a,
        "POST",
        f"/api/v1/resource/{entity}",
        json={**_fresh_body(entity), "owner_id": str(user_b)},
    )
    assert spoofed_owner.status_code == 400

    listed_b = await _request(app_b, "GET", f"/api/v1/resource/{entity}")
    assert listed_b.status_code == 200
    assert listed_b.json()["items"] == []

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text

    admin = await _admin()
    try:
        schema, table = _TABLE_FOR[entity]
        row = await admin.fetchrow(
            f"SELECT tenant_id, owner_id FROM {schema}.{table} WHERE id = $1",
            UUID(created.json()["id"]),
        )
        assert row is not None
        assert row["tenant_id"] == seed["tenant_a"]["tenant_id"]
        assert row["owner_id"] == seed["tenant_a"]["user_id"]
        assert await _tenant_row_count(admin, entity, tenant_b) == 0
    finally:
        await admin.close()

    assert (
        await _request(app_b, "GET", f"/api/v1/resource/{entity}/{created.json()['id']}")
    ).status_code == 404


async def test_metadata_custom_field_never_leaks(seed: dict[str, Any]) -> None:
    """Tenant A's custom field never appears in tenant B's metadata or writes."""
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            COMPANY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()

        meta_a = await _request(_app_for(seed["tenant_a"]), "GET", f"/api/v1/meta/{COMPANY}")
        meta_b = await _request(_app_for(seed["tenant_b"]), "GET", f"/api/v1/meta/{COMPANY}")
        assert meta_a.status_code == 200
        assert meta_b.status_code == 200
        assert "nickname" in {field["name"] for field in meta_a.json()["fields"]}
        assert "nickname" not in {field["name"] for field in meta_b.json()["fields"]}

        # B's write path does not know the field either: it is rejected,
        # so B can never store (or read back) A's custom attribute.
        foreign_write = await _request(
            _app_for(seed["tenant_b"]),
            "POST",
            f"/api/v1/resource/{COMPANY}",
            json={**_fresh_body(COMPANY), "nickname": "sneaky"},
        )
        assert foreign_write.status_code == 400

        own_write = await _request(
            _app_for(seed["tenant_a"]),
            "POST",
            f"/api/v1/resource/{COMPANY}",
            json={**_fresh_body(COMPANY), "nickname": "nick"},
        )
        assert own_write.status_code == 201, own_write.text
        assert own_write.json()["nickname"] == "nick"
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
            COMPANY,
            seed["tenant_a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


async def test_metadata_etag_is_tenant_scoped(seed: dict[str, Any]) -> None:
    """A cached validator from tenant A never validates for tenant B (and back)."""
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            COMPANY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])

        for path in (f"/api/v1/meta/{COMPANY}", f"/api/v1/meta/{COMPANY}/views/form"):
            first_a = await _request(app_a, "GET", path)
            first_b = await _request(app_b, "GET", path)
            assert first_a.status_code == 200
            assert first_b.status_code == 200
            etag_a = first_a.headers["etag"]
            etag_b = first_b.headers["etag"]
            assert etag_a != etag_b

            # A's validator against B (and B's against A) must miss, never 304.
            cross_b = await _request(app_b, "GET", path, headers={"if-none-match": etag_a})
            assert cross_b.status_code == 200
            cross_a = await _request(app_a, "GET", path, headers={"if-none-match": etag_b})
            assert cross_a.status_code == 200

            # Each tenant's own validator still hits.
            assert (
                await _request(app_a, "GET", path, headers={"if-none-match": etag_a})
            ).status_code == 304
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
            COMPANY,
            seed["tenant_a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


async def test_custom_field_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Tenant B can neither see nor touch tenant A's custom fields (issue #13)."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(
        app_a,
        "POST",
        f"/api/v1/meta/{WIDGET}/custom-fields",
        json={"name": "vip_code", "type": "data", "label": "VIP"},
    )
    assert created.status_code == 201, created.text

    # B's list is empty: A's field never leaks.
    listed_b = await _request(app_b, "GET", f"/api/v1/meta/{WIDGET}/custom-fields")
    assert listed_b.status_code == 200, listed_b.text
    assert listed_b.json() == []

    # B's writes against A's field name miss: A's rows stay untouched.
    assert (
        await _request(
            app_b,
            "PATCH",
            f"/api/v1/meta/{WIDGET}/custom-fields/vip_code",
            json={"label": "Cross"},
        )
    ).status_code == 404
    assert (
        await _request(app_b, "DELETE", f"/api/v1/meta/{WIDGET}/custom-fields/vip_code")
    ).status_code == 404

    # The same name is free in B's own namespace; A's field is unchanged.
    other = await _request(
        app_b,
        "POST",
        f"/api/v1/meta/{WIDGET}/custom-fields",
        json={"name": "vip_code", "type": "data", "label": "B VIP"},
    )
    assert other.status_code == 201, other.text
    listed_a = await _request(app_a, "GET", f"/api/v1/meta/{WIDGET}/custom-fields")
    assert listed_a.status_code == 200, listed_a.text
    assert [item["name"] for item in listed_a.json()] == ["vip_code"]
    assert listed_a.json()[0]["label"] == "VIP"


async def test_deleted_custom_field_values_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Tenant B neither counts nor clears the values tenant A's field left (issue #482)."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    fields = f"/api/v1/meta/{WIDGET}/custom-fields"
    created = await _request(
        app_a,
        "POST",
        fields,
        json={"name": "vip_code", "type": "data", "label": "VIP", "personal_data": True},
    )
    assert created.status_code == 201, created.text
    stored = await _request(
        app_a,
        "POST",
        f"/api/v1/resource/{WIDGET}",
        json={"widget_name": "Keeps", "vip_code": "secret"},
    )
    assert stored.status_code == 201, stored.text
    assert (await _request(app_a, "DELETE", f"{fields}/vip_code")).status_code == 204

    nothing = {"records": 0, "deleted_type": None, "clearing": False, "personal_data": False}
    seen_b = await _request(app_b, "GET", f"{fields}/vip_code/values")
    assert seen_b.json() == nothing
    guessed = await _request(app_b, "POST", f"{fields}/vip_code/clear-values", json={"records": 1})
    assert guessed.status_code == 409, guessed.text
    cleared = await _request(app_b, "POST", f"{fields}/vip_code/clear-values", json={"records": 0})
    assert cleared.status_code == 200, cleared.text

    seen_a = await _request(app_a, "GET", f"{fields}/vip_code/values")
    assert seen_a.json() == {
        "records": 1,
        "deleted_type": "data",
        "clearing": False,
        "personal_data": True,
    }


async def test_entity_definition_routes_are_tenant_scoped() -> None:
    """A finds nothing of an entity B made, and may make one of the same name (#564)."""
    admin = await _admin()
    companies: list[Company] = []
    try:
        a = await make_company(admin, "A", ["crm"])
        companies.append(a)
        b = await make_company(admin, "B", ["crm"], a.user_id)
        companies.append(b)
        await apply(b, TRIP)
        await apply(b, changed(TRIP, label="B's trip"))
        theirs = f"{DEFINITIONS}/custom.Trip"
        body = {"definition": changed(TRIP, label="Mine"), "permissions": []}
        version = {"version": 2}

        async def attacks() -> list[int]:
            answers = [
                await a.send("GET", theirs),
                await a.send("GET", f"{theirs}/versions"),
                await a.send("GET", f"{theirs}/versions/1"),
                await a.send("PUT", theirs, json={**body, **version}),
                await a.send("DELETE", theirs, params=version),
                await a.send("POST", f"{theirs}/check"),
                await a.send("POST", f"{theirs}/apply", json=version),
                await a.send(
                    "POST", f"{theirs}/restore", json={"version": 0, "applied_version": 1}
                ),
            ]
            return [answer.status_code for answer in answers]

        held = await b.ok("GET", theirs), await b.ok("GET", f"{theirs}/versions")
        assert await attacks() == [404] * 8
        assert (await a.ok("GET", DEFINITIONS))["items"] == []
        # The same requests work for B, so the refusals are about the company.
        assert (await b.ok("POST", f"{theirs}/check"))["problems"] == []

        await b.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
        assert (await a.ok("GET", f"{DEFINITIONS}/access"))["roles"] == []
        await a.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Stock Manager"]})
        assert (await b.ok("GET", f"{DEFINITIONS}/access"))["roles"] == ["Director"]

        await a.ok("POST", DEFINITIONS, json=body)
        assert (await b.ok("GET", theirs), await b.ok("GET", f"{theirs}/versions")) == held
    finally:
        await drop_companies(admin, companies)
        await admin.close()


async def test_layout_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Tenant B can neither see nor touch tenant A's layout rows (issue #41)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    try:
        created_patch = await _request(
            app_a,
            "POST",
            f"/api/v1/meta/{WIDGET}/view-patches",
            json={"view": "form", "operations": [{"op": "hide", "ref": "f_phone"}]},
        )
        assert created_patch.status_code == 201, created_patch.text
        patch_id = created_patch.json()["id"]
        created_override = await _request(
            app_a,
            "POST",
            f"/api/v1/meta/{WIDGET}/property-overrides",
            json={"field": "email", "property": "required", "value": True},
        )
        assert created_override.status_code == 201, created_override.text

        # B's lists are empty: A's rows never leak.
        for path in (
            f"/api/v1/meta/{WIDGET}/customizations",
            f"/api/v1/meta/{WIDGET}/orphans",
        ):
            listed_b = await _request(app_b, "GET", path)
            assert listed_b.status_code == 200, listed_b.text
            assert listed_b.json() == []

        # B's writes against A's rows miss: A's rows stay untouched.
        assert (
            await _request(
                app_b,
                "PATCH",
                f"/api/v1/meta/{WIDGET}/view-patches/form",
                json={"operations": [{"op": "hide", "ref": "f_email"}]},
            )
        ).status_code == 404
        assert (
            await _request(app_b, "DELETE", f"/api/v1/meta/{WIDGET}/view-patches/form")
        ).status_code == 404
        assert (
            await _request(
                app_b,
                "PATCH",
                f"/api/v1/meta/{WIDGET}/property-overrides/email/required",
                json={"value": False},
            )
        ).status_code == 404
        assert (
            await _request(
                app_b, "DELETE", f"/api/v1/meta/{WIDGET}/property-overrides/email/required"
            )
        ).status_code == 404
        assert (
            await _request(app_b, "DELETE", f"/api/v1/meta/{WIDGET}/customizations/{patch_id}")
        ).status_code == 404
        assert (
            await _request(
                app_b,
                "POST",
                f"/api/v1/meta/{WIDGET}/customizations/{patch_id}/repoint",
                json={"target": "form"},
            )
        ).status_code == 404

        # B's preview is a dry run against B's own metadata: 200, nothing persists.
        preview = await _request(
            app_b,
            "POST",
            f"/api/v1/meta/{WIDGET}/customizations/preview",
            json={
                "kind": "view_patch",
                "view": "form",
                "operations": [{"op": "hide", "ref": "f_email"}],
            },
        )
        assert preview.status_code == 200, preview.text
        listed_b = await _request(app_b, "GET", f"/api/v1/meta/{WIDGET}/customizations")
        assert listed_b.status_code == 200, listed_b.text
        assert listed_b.json() == []

        # A's rows are untouched, and A can update, re-point and discard its own.
        listed_a = await _request(app_a, "GET", f"/api/v1/meta/{WIDGET}/customizations")
        assert listed_a.status_code == 200, listed_a.text
        assert sorted(item["kind"] for item in listed_a.json()) == [
            "property_override",
            "view_patch",
        ]
        assert (
            await _request(
                app_a,
                "PATCH",
                f"/api/v1/meta/{WIDGET}/view-patches/form",
                json={"operations": [{"op": "hide", "ref": "f_phone"}]},
            )
        ).status_code == 200
        # The update replaces the row, so the patch has a new id: refetch it.
        refreshed_a = await _request(app_a, "GET", f"/api/v1/meta/{WIDGET}/customizations")
        assert refreshed_a.status_code == 200, refreshed_a.text
        patch_id = next(item["id"] for item in refreshed_a.json() if item["kind"] == "view_patch")
        assert (
            await _request(
                app_a,
                "POST",
                f"/api/v1/meta/{WIDGET}/customizations/{patch_id}/repoint",
                json={"target": "form"},
            )
        ).status_code == 200
        override_id = next(
            item["id"] for item in listed_a.json() if item["kind"] == "property_override"
        )
        assert (
            await _request(app_a, "DELETE", f"/api/v1/meta/{WIDGET}/customizations/{override_id}")
        ).status_code == 204
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM meta.customization WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
        invalidate_all_cached()
        await admin.close()


async def test_workflow_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Tenant B can neither see nor touch tenant A's workflow row (issue #44)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    payload = {
        "workflow": "Widget Approval",
        "states": [
            {"name": "Draft", "docstatus": 0},
            {"name": "Approved", "docstatus": 1},
        ],
        "transitions": [
            {
                "name": "Approve",
                "from": "Draft",
                "to": "Approved",
                "roles": ["Tenant Admin"],
            }
        ],
    }
    try:
        saved = await _request(app_a, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=payload)
        assert saved.status_code == 200, saved.text
        assert saved.json()["customized"] is True

        # B sees the module default (no tenant row of its own).
        other = await _request(app_b, "GET", f"/api/v1/meta/{WIDGET}/workflow")
        assert other.status_code == 200, other.text
        assert other.json()["customized"] is False

        # B's own PUT lands in B's scope; A's row is unchanged.
        other_put = await _request(app_b, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=payload)
        assert other_put.status_code == 200, other_put.text
        reread_a = await _request(app_a, "GET", f"/api/v1/meta/{WIDGET}/workflow")
        assert reread_a.status_code == 200, reread_a.text
        assert reread_a.json()["customized"] is True

        # B's DELETE removes B's row only: B resets, A stays customized.
        assert (
            await _request(app_b, "DELETE", f"/api/v1/meta/{WIDGET}/workflow")
        ).status_code == 204
        assert (await _request(app_a, "GET", f"/api/v1/meta/{WIDGET}/workflow")).json()[
            "customized"
        ] is True

        # A resets; deleting again is 404 (nothing of A's left to remove).
        assert (
            await _request(app_a, "DELETE", f"/api/v1/meta/{WIDGET}/workflow")
        ).status_code == 204
        assert (
            await _request(app_a, "DELETE", f"/api/v1/meta/{WIDGET}/workflow")
        ).status_code == 404
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM meta.customization WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
        invalidate_all_cached()
        await admin.close()


async def test_preferences_are_caller_and_tenant_scoped(seed: dict[str, Any]) -> None:
    """Nobody can read or overwrite another user's view preferences (issue #16)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    path = f"/api/v1/meta/{WIDGET}/views/form/preferences"
    try:
        created = await _request(app_a, "PUT", path, json={"columns": ["widget_name", "email"]})
        assert created.status_code == 200, created.text

        # B reads defaults: A's settings never leak across tenants.
        listed_b = await _request(app_b, "GET", path)
        assert listed_b.status_code == 200, listed_b.text
        assert listed_b.json()["columns"] is None

        # B's own write lands in B's row; A's row is unchanged.
        other = await _request(app_b, "PUT", path, json={"columns": ["phone"]})
        assert other.status_code == 200, other.text
        listed_a = await _request(app_a, "GET", path)
        assert listed_a.status_code == 200, listed_a.text
        assert listed_a.json()["columns"] == ["widget_name", "email"]
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM core.user_view_settings WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
        invalidate_all_cached()
        await admin.close()


async def test_theme_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """One tenant's theme never reaches another tenant (issue #109)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    theme_a = {"extends": "justerp", "radius": {"radius-md": "13px"}}
    theme_b = {"extends": "justerp", "radius": {"radius-md": "15px"}}
    try:
        saved_a = await _request(app_a, "PUT", "/api/v1/meta/theme", json=theme_a)
        assert saved_a.status_code == 200, saved_a.text

        # B still sees the built-in default, with no trace of A's override.
        default_b = await _request(app_b, "GET", "/api/v1/meta/theme")
        assert default_b.status_code == 200, default_b.text
        assert default_b.json()["id"] == "justerp"
        assert default_b.json()["override"] is None
        assert "13px" not in json.dumps(default_b.json())

        # Each tenant's own write lands in its own row; ETags differ.
        saved_b = await _request(app_b, "PUT", "/api/v1/meta/theme", json=theme_b)
        assert saved_b.status_code == 200, saved_b.text
        got_a = await _request(app_a, "GET", "/api/v1/meta/theme")
        got_b = await _request(app_b, "GET", "/api/v1/meta/theme")
        assert got_a.json()["override"] == theme_a
        assert got_b.json()["override"] == theme_b
        assert got_a.headers.get("etag") != got_b.headers.get("etag")

        # A's reset returns A to the default and leaves B's theme alone.
        reset = await _request(app_a, "DELETE", "/api/v1/meta/theme")
        assert reset.status_code == 204, reset.text
        again_a = await _request(app_a, "GET", "/api/v1/meta/theme")
        assert again_a.json()["id"] == "justerp"
        again_b = await _request(app_b, "GET", "/api/v1/meta/theme")
        assert again_b.json()["override"] == theme_b
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM meta.customization WHERE target = 'theme' AND tenant_id = $1",
                tenant["tenant_id"],
            )
        invalidate_all_cached()
        await admin.close()


async def test_company_hints_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """What a company lacks is told to its own tenant only (issue #527)."""
    app_a, app_b = _app_for(seed["tenant_a"]), _app_for(seed["tenant_b"])
    created = await _request(
        app_a, "POST", f"/api/v1/resource/{COMPANY}", json={"company_name": "Iso527 Co"}
    )
    assert created.status_code == 201, created.text
    path = f"/api/v1/companies/{created.json()['id']}/hints"
    own = await _request(app_a, "GET", path)
    assert own.status_code == 200, own.text
    assert own.json()["hints"]
    # The same answer as for a company that doesn't exist.
    unknown = await _request(app_b, "GET", f"/api/v1/companies/{uuid.uuid4()}/hints")
    foreign = await _request(app_b, "GET", path)
    assert foreign.status_code == unknown.status_code == 404
    assert "Iso527" not in foreign.text


async def test_company_theme_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """One tenant's company theme never reaches another tenant (issue #109)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    company_a = uuid.uuid4()
    company_b = uuid.uuid4()
    layer = {"extends": "justerp", "radius": {"radius-md": "13px"}}
    try:
        for tenant, company in (
            (seed["tenant_a"], company_a),
            (seed["tenant_b"], company_b),
        ):
            await admin.execute(
                "INSERT INTO core.company (id, tenant_id, name, company_name)"
                " VALUES ($1, $2, $3, $4)",
                company,
                tenant["tenant_id"],
                f"iso109co-{company.hex[:8]}",
                f"Iso109 Co {company.hex[:8]}",
            )
        saved_a = await _request(
            app_a, "PUT", f"/api/v1/meta/theme/companies/{company_a}", json=layer
        )
        assert saved_a.status_code == 200, saved_a.text

        # B cannot see or touch A's company: same 404 as unknown.
        foreign = f"/api/v1/meta/theme/companies/{company_a}"
        assert (await _request(app_b, "GET", foreign)).status_code == 404
        assert (await _request(app_b, "PUT", foreign, json=layer)).status_code == 404
        assert (await _request(app_b, "DELETE", foreign)).status_code == 404

        # Each tenant's own company resolves only its own layer.
        got_a = await _request(app_a, "GET", f"/api/v1/meta/theme/companies/{company_a}")
        assert got_a.json()["override"]["radius"] == {"radius-md": "13px"}
        got_b = await _request(app_b, "GET", f"/api/v1/meta/theme/companies/{company_b}")
        assert got_b.json()["override"] is None
        assert got_b.json()["company_layer"] is None
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM meta.customization WHERE target LIKE 'theme/%' AND tenant_id = $1",
                tenant["tenant_id"],
            )
            await admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", tenant["tenant_id"]
            )
        invalidate_all_cached()
        await admin.close()


async def test_branding_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """One tenant's brand files never reach another tenant (issue #109)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    company_a = uuid.uuid4()
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS"
        b"\xde\x00\x00\x00\x0cIDATx\x9cc```\x00"
        b"\x00\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEN"
        b"D\xaeB`\x82"
    )
    try:
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name) VALUES ($1, $2, $3, $4)",
            company_a,
            seed["tenant_a"]["tenant_id"],
            f"iso109brand-{company_a.hex[:8]}",
            "Iso109 Brand Co",
        )
        put = await _request(
            app_a, "PUT", "/api/v1/meta/branding/logo", files={"file": ("l.png", png)}
        )
        assert put.status_code == 200, put.text
        company_put = await _request(
            app_a,
            "PUT",
            f"/api/v1/meta/branding/companies/{company_a}/logo",
            files={"file": ("l.png", png)},
        )
        assert company_put.status_code == 200, company_put.text

        # B sees empty branding and cannot reach A's company or files.
        assert (await _request(app_b, "GET", "/api/v1/meta/branding")).json() == {
            "logo": None,
            "favicon": None,
        }
        assert (
            await _request(app_b, "GET", "/api/v1/meta/branding/logo/content")
        ).status_code == 404
        foreign_company = f"/api/v1/meta/branding/companies/{company_a}"
        assert (await _request(app_b, "GET", foreign_company)).status_code == 404
        assert (await _request(app_b, "GET", f"{foreign_company}/logo/content")).status_code == 404
        assert (
            await _request(app_b, "PUT", f"{foreign_company}/logo", files={"file": ("l.png", png)})
        ).status_code == 404
        assert (await _request(app_b, "DELETE", f"{foreign_company}/logo")).status_code == 404

        # A company write in B's own tenant is invisible to A.
        own_b = await _request(
            app_b, "PUT", "/api/v1/meta/branding/logo", files={"file": ("l.png", png)}
        )
        assert own_b.status_code == 200, own_b.text
        content_a = await _request(app_a, "GET", "/api/v1/meta/branding/logo/content")
        assert content_a.status_code == 200
        assert content_a.content == png
        company_content = await _request(app_a, "GET", f"{foreign_company}/logo/content")
        assert company_content.status_code == 200
        assert company_content.content == png
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM core.tenant_asset WHERE tenant_id = $1", tenant["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", tenant["tenant_id"]
            )
        await admin.close()


async def test_theme_mode_is_caller_and_tenant_scoped(seed: dict[str, Any]) -> None:
    """Theme mode preferences never cross tenants (issue #109)."""
    admin = await _admin()
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    try:
        first = await _request(app_a, "GET", "/api/v1/meta/theme/mode")
        assert first.status_code == 200, first.text
        assert first.json() == {"mode": "system"}

        saved = await _request(app_a, "PUT", "/api/v1/meta/theme/mode", json={"mode": "dark"})
        assert saved.status_code == 200, saved.text
        assert saved.json() == {"mode": "dark"}

        other = await _request(app_b, "GET", "/api/v1/meta/theme/mode")
        assert other.status_code == 200, other.text
        assert other.json() == {"mode": "system"}

        again = await _request(app_a, "GET", "/api/v1/meta/theme/mode")
        assert again.json() == {"mode": "dark"}
    finally:
        for tenant in (seed["tenant_a"], seed["tenant_b"]):
            await admin.execute(
                "DELETE FROM core.user_view_settings WHERE tenant_id = $1",
                tenant["tenant_id"],
            )
        await admin.close()


async def test_switch_tenant_to_foreign_tenant_is_403(seed: dict[str, Any]) -> None:
    """Tenant A's token cannot switch into tenant B: 403, active tenant unchanged.

    401 is reserved for a missing or invalid token (which may trigger
    sign-out logic in clients); a valid token for a non-member is 403.
    """
    admin = await _admin()
    try:
        app_a = _app_for(seed["tenant_a"])
        response = await _request(
            app_a,
            "POST",
            "/api/v1/session/switch-tenant",
            json={"tenant_id": str(seed["tenant_b"]["tenant_id"])},
        )
        assert response.status_code == 403
        body = response.json()
        assert body["type"] == "forbidden"
        assert body["status"] == 403
        assert body["title"] == "Forbidden"
        assert body["detail"] == "Not a member of the requested tenant"

        active = await admin.fetchval(
            'SELECT active_tenant_id FROM core."user" WHERE id = $1', seed["tenant_a"]["user_id"]
        )
        assert UUID(str(active)) == seed["tenant_a"]["tenant_id"]
    finally:
        await admin.close()


async def test_revoked_membership_is_401_immediately(seed: dict[str, Any]) -> None:
    """Losing the membership rejects the next request, before any token expiry."""
    admin = await _admin()
    try:
        # Tenant A additionally trusts user A in tenant B, so the switch
        # below proves the 401s are membership-precise, not a blanket lockout.
        role_b = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'",
            seed["tenant_b"]["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            seed["tenant_b"]["tenant_id"],
            seed["tenant_a"]["user_id"],
            role_b,
        )
        await admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            seed["tenant_a"]["tenant_id"],
            seed["tenant_a"]["user_id"],
        )

        app_a = _app_for(seed["tenant_a"])
        listed = await _request(app_a, "GET", f"/api/v1/resource/{COMPANY}")
        assert listed.status_code == 401

        switched = await _request(
            app_a,
            "POST",
            "/api/v1/session/switch-tenant",
            json={"tenant_id": str(seed["tenant_b"]["tenant_id"])},
        )
        assert switched.status_code == 204
        active = await admin.fetchval(
            'SELECT active_tenant_id FROM core."user" WHERE id = $1', seed["tenant_a"]["user_id"]
        )
        assert UUID(str(active)) == seed["tenant_b"]["tenant_id"]
    finally:
        await admin.close()


async def test_filters_cannot_reach_other_tenant(seed: dict[str, Any]) -> None:
    """tenant_id and custom-field filters cannot escape the caller's tenant."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            COMPANY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()
        created = await _request(
            app_a, "POST", f"/api/v1/resource/{COMPANY}", json={**_fresh_body(COMPANY)}
        )
        assert created.status_code == 201, created.text
        doc_a = created.json()

        # tenant_id is not a filterable field: the request is rejected.
        scoped = await _request(
            app_b,
            "GET",
            f"/api/v1/resource/{COMPANY}",
            params={
                "filters": json.dumps(
                    {"field": "tenant_id", "op": "=", "value": str(seed["tenant_a"]["tenant_id"])}
                )
            },
        )
        assert scoped.status_code == 400

        # NOTE: filtering by a uuid field (e.g. owner_id) used to 500 on
        # real Postgres because filters.py coerced UUIDs to str while the SQL
        # casts the column to UUID, and Postgres has no uuid = varchar
        # operator. Fixed in #26 (uuid values now bind as UUID), so uuid
        # filters work like any other field filter; tenant scoping still
        # applies. The isolation-relevant filters are above/below.

        # A's custom field is unknown to B's compiled metadata: rejected.
        for field in ("nickname", "custom.nickname"):
            custom = await _request(
                app_b,
                "GET",
                f"/api/v1/resource/{COMPANY}",
                params={"filters": json.dumps({"field": field, "op": "=", "value": "x"})},
            )
            assert custom.status_code == 400, field

        # And A's own row is still exactly where it belongs.
        reread = await _request(app_a, "GET", f"/api/v1/resource/{COMPANY}/{doc_a['id']}")
        assert reread.status_code == 200
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
            COMPANY,
            seed["tenant_a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


async def test_typed_custom_filters_never_cast_other_tenants_values(seed: dict[str, Any]) -> None:
    """A's number, flag, date and link filters run past B's text in the same field (#474)."""
    values = {
        "int": 7,
        "decimal": "7.50",
        "check": True,
        "date": "2026-03-01",
        "datetime": "2026-03-01T10:00:00+00:00",
        "time": "10:00:00",
        "link": str(uuid.uuid4()),
    }
    app_a = _app_for(seed["tenant_a"])
    path = f"/api/v1/resource/{WIDGET}"
    admin = await _admin()
    ids = {}
    try:
        for tenant in ("tenant_a", "tenant_b"):
            created = await _request(_app_for(seed[tenant]), "POST", path, json=_fresh_body(WIDGET))
            assert created.status_code == 201, created.text
            ids[tenant] = created.json()["id"]
        schema, table = _TABLE_FOR[WIDGET]
        for tenant, custom in (
            ("tenant_a", {f"typed_{fieldtype}": value for fieldtype, value in values.items()}),
            ("tenant_b", {f"typed_{fieldtype}": "gold" for fieldtype in values}),
        ):
            await admin.execute(
                f"UPDATE {schema}.{table} SET custom = $2::jsonb WHERE tenant_id = $1",
                seed[tenant]["tenant_id"],
                json.dumps(custom),
            )
        for fieldtype in values:
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field', $3::jsonb)",
                seed["tenant_a"]["tenant_id"],
                WIDGET,
                json.dumps(
                    {
                        "name": f"typed_{fieldtype}",
                        "type": fieldtype,
                        "label": fieldtype,
                        **({"target": WIDGET} if fieldtype == "link" else {}),
                    }
                ),
            )
        invalidate_all_cached()
        for fieldtype, value in values.items():
            field = f"typed_{fieldtype}"
            for condition in (
                {"field": field, "op": "=", "value": value},
                {"field": field, "op": "is_null", "value": False},
            ):
                listed = await _request(
                    app_a, "GET", path, params={"filters": json.dumps(condition)}
                )
                assert listed.status_code == 200, (condition, listed.text)
                assert [item["id"] for item in listed.json()["items"]] == [ids["tenant_a"]]
        for query in (
            {"group_by": "status", "measure": "sum", "field": "typed_decimal"},
            {"group_by": "typed_date", "bucket": "month"},
        ):
            grouped = await _request(app_a, "GET", f"{path}/aggregate", params=query)
            assert grouped.status_code == 200, (query, grouped.text)
            assert len(grouped.json()["groups"]) == 1
    finally:
        invalidate_all_cached()
        await admin.close()


async def test_a_bitmap_scan_out_of_memory_never_casts_other_tenants_values(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows are rechecked page by page then, B's text beside A's numbers (#474).

    Postgres evaluates the conditions of such a recheck in the index's order, so
    a ``tenant_id`` condition beside a cast does not protect the cast.
    """
    tenant_a, tenant_b = (seed[tenant]["tenant_id"] for tenant in ("tenant_a", "tenant_b"))
    path = f"/api/v1/resource/{WIDGET}"
    rows = 5_000
    admin = await _admin()
    try:
        created = await _request(_app_for(seed["tenant_a"]), "POST", path, json=_fresh_body(WIDGET))
        partner = created.json()["id"]
        for name, fieldtype in (("tier", "int"), ("partner", "link")):
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field', $3::jsonb)",
                tenant_a,
                WIDGET,
                json.dumps(
                    {
                        "name": name,
                        "type": fieldtype,
                        "label": name,
                        "in_filter": True,
                        **({"target": WIDGET} if fieldtype == "link" else {}),
                    }
                ),
            )
        await admin.execute(
            "UPDATE t99.widget SET custom = '{\"tier\": 7}' WHERE id = $1", UUID(partner)
        )
        # Few rows to a page, so that few rows need more pages than fit in memory.
        await admin.execute("ALTER TABLE t99.widget SET (fillfactor = 10)")
        await admin.execute(
            "INSERT INTO t99.widget (tenant_id, name, widget_name, status, custom)"
            " SELECT t.id, gen_random_uuid()::text, 'W', 'Lead', t.custom"
            " FROM generate_series(1, $3) i,"
            " (VALUES ($1::uuid, $4::jsonb), ($1, $5), ($2::uuid, $6)) t (id, custom)",
            tenant_a,
            tenant_b,
            rows,
            json.dumps({"tier": 7, "partner": partner}),
            json.dumps({"tier": 8}),
            json.dumps({"tier": "gold", "partner": "gold"}),
        )
        for name, fieldtype in (("tier", "int"), ("partner", "link")):
            await ensure_custom_field_index(admin, "t99", "widget", name, fieldtype, tenant_a)
        invalidate_all_cached()
        await close_pool()
        separator = "&" if "?" in ADMIN_DSN else "?"
        with monkeypatch.context() as patched:
            patched.setenv(
                "DATABASE_URL",
                f"{ADMIN_DSN}{separator}work_mem=64kB&enable_seqscan=off"
                "&enable_indexscan=off&enable_nestloop=off",
            )
            app_a = _app_for(seed["tenant_a"])
            # The partner itself has the number, but no partner.
            for field, matches in (("tier", rows + 1), ("partner.tier", rows)):
                filters = json.dumps({"field": field, "op": "=", "value": 7})
                listed = await _request(app_a, "GET", path, params={"filters": filters, "limit": 1})
                assert listed.status_code == 200, (field, listed.text)
                assert len(listed.json()["items"]) == 1
                grouped = await _request(
                    app_a,
                    "GET",
                    f"{path}/aggregate",
                    params={
                        "filters": filters,
                        "group_by": "status",
                        "measure": "sum",
                        "field": "tier",
                    },
                )
                assert grouped.status_code == 200, (field, grouped.text)
                assert [float(g["value"]) for g in grouped.json()["groups"]] == [7.0 * matches]
            await close_pool()
    finally:
        await admin.execute("DELETE FROM core.managed_index WHERE tenant_id = $1", tenant_a)
        await admin.execute("ALTER TABLE t99.widget RESET (fillfactor)")
        invalidate_all_cached()
        await admin.close()


async def test_cursor_from_other_tenant_cannot_leak(seed: dict[str, Any]) -> None:
    """A cursor minted for tenant A, used by tenant B, yields only B's rows (or 400)."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    for _ in range(2):
        created = await _request(
            app_a, "POST", f"/api/v1/resource/{COMPANY}", json=_fresh_body(COMPANY)
        )
        assert created.status_code == 201, created.text
    own = await _request(app_b, "POST", f"/api/v1/resource/{COMPANY}", json=_fresh_body(COMPANY))
    assert own.status_code == 201, own.text
    doc_b = own.json()

    first = await _request(app_a, "GET", f"/api/v1/resource/{COMPANY}", params={"limit": 1})
    assert first.status_code == 200
    cursor_a = first.json()["next_cursor"]
    assert cursor_a is not None

    # The cursor is structurally valid for the same list, so B gets 200 —
    # but the tenant scope applies first: only B's row may come back.
    reused = await _request(
        app_b, "GET", f"/api/v1/resource/{COMPANY}", params={"limit": 10, "cursor": cursor_a}
    )
    assert reused.status_code in (200, 400)
    if reused.status_code == 200:
        ids = [item["id"] for item in reused.json()["items"]]
        assert doc_b["id"] in ids or ids == []
        assert all(
            item["tenant_id"] == str(seed["tenant_b"]["tenant_id"])
            for item in reused.json()["items"]
        )

    # A cursor bound to another sort is rejected outright.
    tampered = await _request(
        app_b,
        "GET",
        f"/api/v1/resource/{COMPANY}",
        params={"order_by": "-created_at", "limit": 10, "cursor": cursor_a},
    )
    assert tampered.status_code in (200, 400)
    if tampered.status_code == 200:
        assert all(
            item["tenant_id"] == str(seed["tenant_b"]["tenant_id"])
            for item in tampered.json()["items"]
        )


async def test_search_returns_only_own_rows(seed: dict[str, Any]) -> None:
    """The search endpoint never returns another tenant's rows."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    for app in (app_a, app_b):
        created = await _request(
            app,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={"widget_name": "Iso Searchable", "status": "Lead"},
        )
        assert created.status_code == 201, created.text

    found_a = await _request(
        app_a, "GET", f"/api/v1/resource/{WIDGET}/search", params={"q": "Iso Search"}
    )
    assert found_a.status_code == 200, found_a.text
    items_a = found_a.json()["items"]
    assert len(items_a) == 1, items_a
    assert items_a[0]["widget_name"] == "Iso Searchable"
    assert set(items_a[0]) <= {"id", "name", "widget_name", "email"}, items_a

    found_b = await _request(
        app_b, "GET", f"/api/v1/resource/{WIDGET}/search", params={"q": "Iso Search"}
    )
    assert found_b.status_code == 200, found_b.text
    items_b = found_b.json()["items"]
    assert len(items_b) == 1, items_b
    assert items_b[0]["id"] != items_a[0]["id"]


async def test_aggregate_returns_only_own_rows(seed: dict[str, Any]) -> None:
    """The aggregate endpoint groups only the caller's own tenant rows."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created_a = await _request(
        app_a,
        "POST",
        f"/api/v1/resource/{WIDGET}",
        json={"widget_name": "Iso Agg A", "email": "iso-agg-a@example.test", "status": "Active"},
    )
    assert created_a.status_code == 201, created_a.text
    created_b = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{WIDGET}",
        json={"widget_name": "Iso Agg B", "email": "iso-agg-b@example.test", "status": "Lead"},
    )
    assert created_b.status_code == 201, created_b.text

    agg_a = await _request(
        app_a,
        "GET",
        f"/api/v1/resource/{WIDGET}/aggregate",
        params={"group_by": "status", "measure": "count"},
    )
    assert agg_a.status_code == 200, agg_a.text
    groups_a = {group["key"]: group["value"] for group in agg_a.json()["groups"]}
    assert groups_a == {"Active": 1}, groups_a
    assert agg_a.json()["total"] == 1

    agg_b = await _request(
        app_b,
        "GET",
        f"/api/v1/resource/{WIDGET}/aggregate",
        params={"group_by": "status", "measure": "count"},
    )
    assert agg_b.status_code == 200, agg_b.text
    groups_b = {group["key"]: group["value"] for group in agg_b.json()["groups"]}
    assert groups_b == {"Lead": 1}, groups_b
    assert agg_b.json()["total"] == 1


async def test_me_returns_only_own_identity(seed: dict[str, Any]) -> None:
    """GET /api/v1/me (allowlisted) never carries the other tenant's identity."""
    me_a = await _request(_app_for(seed["tenant_a"]), "GET", "/api/v1/me")
    me_b = await _request(_app_for(seed["tenant_b"]), "GET", "/api/v1/me")
    assert me_a.status_code == 200
    assert me_b.status_code == 200
    assert me_a.json()["tenant_id"] == str(seed["tenant_a"]["tenant_id"])
    assert me_a.json()["user_id"] == str(seed["tenant_a"]["user_id"])
    assert me_b.json()["tenant_id"] == str(seed["tenant_b"]["tenant_id"])
    assert str(seed["tenant_b"]["tenant_id"]) not in json.dumps(me_a.json())
    assert str(seed["tenant_a"]["tenant_id"]) not in json.dumps(me_b.json())


async def test_tenants_lists_only_own_memberships(seed: dict[str, Any]) -> None:
    """GET /api/v1/session/tenants (allowlisted) never names the other tenant."""
    tenants_a = await _request(_app_for(seed["tenant_a"]), "GET", "/api/v1/session/tenants")
    assert tenants_a.status_code == 200
    rows_a = tenants_a.json()
    assert [row["id"] for row in rows_a] == [str(seed["tenant_a"]["tenant_id"])]
    assert all(row["current"] is True for row in rows_a)
    assert str(seed["tenant_b"]["tenant_id"]) not in json.dumps(rows_a)


async def test_shares_cross_tenant_are_denied_and_empty(seed: dict[str, Any]) -> None:
    """Tenant B can neither share A's documents nor see or revoke A's shares."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    created = await _request(app_a, "POST", f"/api/v1/resource/{WIDGET}", json=_fresh_body(WIDGET))
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    # Both administrators may share widgets, so only the company keeps B out.
    async with _widgets_shareable():
        await _attack_shares(app_a, app_b, seed, document_id)


@contextlib.asynccontextmanager
async def _widgets_shareable() -> AsyncIterator[None]:
    admin = await asyncpg.connect(ADMIN_DSN)
    grant = "UPDATE meta.permission SET can_share = $2 WHERE entity_key = $1"
    try:
        await admin.execute(grant, WIDGET, True)
        invalidate_all_cached()
        yield
    finally:
        await admin.execute(grant, WIDGET, False)
        invalidate_all_cached()
        await admin.close()


async def _attack_shares(
    app_a: FastAPI, app_b: FastAPI, seed: dict[str, Any], document_id: str
) -> None:
    foreign_share = await _request(
        app_b,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": WIDGET,
            "document_id": document_id,
            "shared_with_user_id": str(seed["tenant_b"]["user_id"]),
        },
    )
    assert foreign_share.status_code == 404, foreign_share.text

    foreign_list = await _request(
        app_b,
        "GET",
        "/api/v1/shares",
        params={"entity_key": WIDGET, "document_id": document_id},
    )
    # B may read widgets, so the answer is that of an id that does not exist.
    assert foreign_list.status_code == 404, foreign_list.text

    # A's own share, not a made-up id: revoking it is what a hole would allow.
    shared = await _request(
        app_a,
        "POST",
        "/api/v1/shares",
        json={"entity_key": WIDGET, "document_id": document_id, "shared_with_user_id": None},
    )
    assert shared.status_code == 201, shared.text
    share_id = shared.json()["id"]
    made_up = str(uuid.uuid4())
    unknown = await _request(app_b, "DELETE", f"/api/v1/shares/{made_up}")
    foreign_revoke = await _request(app_b, "DELETE", f"/api/v1/shares/{share_id}")
    assert foreign_revoke.status_code == unknown.status_code == 404, foreign_revoke.text
    assert foreign_revoke.text.replace(share_id, made_up) == unknown.text

    kept = await _request(
        app_a,
        "GET",
        "/api/v1/shares",
        params={"entity_key": WIDGET, "document_id": document_id},
    )
    assert kept.status_code == 200, kept.text
    assert share_id in kept.text
    # The control: the same request from the company that owns the share.
    revoked = await _request(app_a, "DELETE", f"/api/v1/shares/{share_id}")
    assert revoked.status_code == 204, revoked.text


async def test_inspector_cross_tenant_user_is_404(seed: dict[str, Any]) -> None:
    """The inspector never resolves another tenant's users, and explains own."""
    app_a = _app_for(seed["tenant_a"])
    foreign = await _request(
        app_a,
        "GET",
        "/api/v1/permissions/inspect",
        params={
            "user_id": str(seed["tenant_b"]["user_id"]),
            "entity_key": WIDGET,
            "right": "read",
        },
    )
    assert foreign.status_code == 404, foreign.text

    own = await _request(
        app_a,
        "GET",
        "/api/v1/permissions/inspect",
        params={
            "user_id": str(seed["tenant_a"]["user_id"]),
            "entity_key": WIDGET,
            "right": "read",
        },
    )
    assert own.status_code == 200, own.text
    body = own.json()
    assert body["allowed"] is True
    assert body["user_id"] == str(seed["tenant_a"]["user_id"])


async def test_access_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Access management never crosses tenants: B sees only its own roles,
    profiles, restrictions and matrix overrides, and every foreign id 404s
    (foreign users are a 400 on the user-scoped routes, like the
    inspector). Own-tenant rows created here are deleted again, since the
    fixture teardown only covers roles and customizations.
    """
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    user_a = str(seed["tenant_a"]["user_id"])

    # Roles: B neither lists A's custom role nor touches it by id.
    created = await _request(app_a, "POST", "/api/v1/access/roles", json={"name": "Iso Clerk"})
    assert created.status_code == 201, created.text
    role_id = created.json()["id"]
    try:
        names_b = {
            row["name"] for row in (await _request(app_b, "GET", "/api/v1/access/roles")).json()
        }
        assert "Iso Clerk" not in names_b
        assert (
            await _request(app_b, "PATCH", f"/api/v1/access/roles/{role_id}", json={"name": "X"})
        ).status_code == 404
        assert (
            await _request(app_b, "DELETE", f"/api/v1/access/roles/{role_id}")
        ).status_code == 404
        # The same name stays available in B (per-tenant uniqueness).
        same = await _request(app_b, "POST", "/api/v1/access/roles", json={"name": "Iso Clerk"})
        assert same.status_code == 201, same.text

        # Role profiles: foreign ids 404 on detail, member and delete legs.
        profile = await _request(
            app_a,
            "POST",
            "/api/v1/access/role-profiles",
            json={"name": "Iso Crew", "roles": ["Tenant Admin"]},
        )
        assert profile.status_code == 201, profile.text
        profile_id = profile.json()["id"]
        try:
            listed = await _request(app_a, "GET", "/api/v1/access/role-profiles")
            assert listed.status_code == 200, listed.text
            assert any(row["id"] == profile_id for row in listed.json())
            renamed = await _request(
                app_a,
                "PATCH",
                f"/api/v1/access/role-profiles/{profile_id}",
                json={"name": "Iso Crew 2"},
            )
            assert renamed.status_code == 200, renamed.text
            assert renamed.json()["name"] == "Iso Crew 2"
            assert (
                await _request(app_b, "GET", f"/api/v1/access/role-profiles/{profile_id}")
            ).status_code == 404
            assert (
                await _request(
                    app_b,
                    "POST",
                    f"/api/v1/access/role-profiles/{profile_id}/members",
                    json={"user_id": user_a},
                )
            ).status_code == 404
            assigned = await _request(
                app_a,
                "POST",
                f"/api/v1/access/role-profiles/{profile_id}/members",
                json={"user_id": user_a},
            )
            assert assigned.status_code == 201, assigned.text
            assert (
                await _request(
                    app_b, "DELETE", f"/api/v1/access/role-profiles/{profile_id}/members/{user_a}"
                )
            ).status_code == 404
            assert (
                await _request(app_b, "DELETE", f"/api/v1/access/role-profiles/{profile_id}")
            ).status_code == 404
        finally:
            await _request(app_a, "DELETE", f"/api/v1/access/role-profiles/{profile_id}")

        # Module profiles: same foreign-id shape as role profiles.
        module_profile = await _request(
            app_a,
            "POST",
            "/api/v1/access/module-profiles",
            json={"name": "Iso Counters", "blocked_modules": ["crm"]},
        )
        assert module_profile.status_code == 201, module_profile.text
        module_profile_id = module_profile.json()["id"]
        try:
            listed_modules = await _request(app_a, "GET", "/api/v1/access/module-profiles")
            assert listed_modules.status_code == 200, listed_modules.text
            assert any(row["id"] == module_profile_id for row in listed_modules.json())
            renamed_module = await _request(
                app_a,
                "PATCH",
                f"/api/v1/access/module-profiles/{module_profile_id}",
                json={"blocked_modules": ["crm", "core"]},
            )
            assert renamed_module.status_code == 200, renamed_module.text
            assert renamed_module.json()["blocked_modules"] == ["core", "crm"]
            assert (
                await _request(app_b, "GET", f"/api/v1/access/module-profiles/{module_profile_id}")
            ).status_code == 404
            assert (
                await _request(
                    app_b, "DELETE", f"/api/v1/access/module-profiles/{module_profile_id}"
                )
            ).status_code == 404
        finally:
            await _request(app_a, "DELETE", f"/api/v1/access/module-profiles/{module_profile_id}")

        # User Permissions: B lists only its own rows, cannot delete A's
        # row, and cannot even name A's user (400, like the inspector).
        company = await _request(
            app_a, "POST", f"/api/v1/resource/{COMPANY}", json=_fresh_body(COMPANY)
        )
        assert company.status_code == 201, company.text
        restriction = await _request(
            app_a,
            "POST",
            "/api/v1/access/user-permissions",
            json={"user_id": user_a, "entity_key": COMPANY, "value": company.json()["id"]},
        )
        assert restriction.status_code == 201, restriction.text
        permission_id = restriction.json()["id"]
        try:
            rows_b = (await _request(app_b, "GET", "/api/v1/access/user-permissions")).json()
            assert all(row["id"] != permission_id for row in rows_b)
            assert (
                await _request(app_b, "DELETE", f"/api/v1/access/user-permissions/{permission_id}")
            ).status_code == 404
            foreign_user = await _request(
                app_b, "GET", "/api/v1/access/user-permissions", params={"user_id": user_a}
            )
            assert foreign_user.status_code == 400, foreign_user.text
            bulk = await _request(
                app_b,
                "POST",
                "/api/v1/access/user-permissions/bulk",
                json={"user_ids": [user_a], "entity_key": COMPANY, "value": company.json()["id"]},
            )
            assert bulk.status_code == 400, bulk.text
        finally:
            await _request(app_a, "DELETE", f"/api/v1/access/user-permissions/{permission_id}")

        # Matrix: A's override is invisible to B; B resets only its own.
        matrix_a = await _request(app_a, "GET", "/api/v1/access/matrix", params={"entity": COMPANY})
        assert matrix_a.status_code == 200, matrix_a.text
        admin_cell = next(
            item
            for item in matrix_a.json()["cells"]
            if item["role"] == "Tenant Admin" and item["permlevel"] == 0
        )
        assert admin_cell["tenant"] is None
        tightened = {**admin_cell["module"], "delete": False}
        saved = await _request(
            app_a,
            "PUT",
            "/api/v1/access/matrix/cells",
            json={
                "entity": COMPANY,
                "role": "Tenant Admin",
                "permlevel": 0,
                "if_owner": False,
                "rights": tightened,
            },
        )
        assert saved.status_code == 200, saved.text
        try:
            matrix_b = await _request(
                app_b, "GET", "/api/v1/access/matrix", params={"entity": COMPANY}
            )
            assert matrix_b.status_code == 200, matrix_b.text
            foreign_cell = next(
                item
                for item in matrix_b.json()["cells"]
                if item["role"] == "Tenant Admin" and item["permlevel"] == 0
            )
            assert foreign_cell["tenant"] is None
            assert (
                await _request(
                    app_b,
                    "DELETE",
                    "/api/v1/access/matrix/cells",
                    params={"entity": COMPANY, "role": "Tenant Admin", "permlevel": 0},
                )
            ).status_code == 404
            unknown = await _request(
                app_b, "GET", "/api/v1/access/matrix", params={"entity": "nope.Nope"}
            )
            assert unknown.status_code == 404, unknown.text
        finally:
            reset = await _request(
                app_a,
                "DELETE",
                "/api/v1/access/matrix/cells",
                params={"entity": COMPANY, "role": "Tenant Admin", "permlevel": 0},
            )
            assert reset.status_code == 200, reset.text

        # Member listing stays inside the tenant.
        labels_b = {
            row["id"]
            for row in (await _request(app_b, "GET", "/api/v1/access/users")).json()["items"]
        }
        assert user_a not in labels_b
    finally:
        await _request(app_a, "DELETE", f"/api/v1/access/roles/{role_id}")


async def test_allowlisted_inert_routes_carry_no_tenant_data(seed: dict[str, Any]) -> None:
    """The allowlisted docs routes answer without auth and leak no tenant ids."""
    for path in ("/docs", "/docs/tenant", "/openapi.json"):
        response = await _request(create_app(), "GET", path)
        assert response.status_code == 200, path
        body = response.text
        assert str(seed["tenant_a"]["tenant_id"]) not in body
        assert str(seed["tenant_b"]["tenant_id"]) not in body


@pytest.mark.parametrize("entity", ENTITIES)
async def test_bulk_cross_tenant_is_404_and_unchanged(seed: dict[str, Any], entity: str) -> None:
    """Bulk writes cannot touch the other tenant (atomic 404, non-atomic per-item 404)."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(app_a, "POST", f"/api/v1/resource/{entity}", json=_fresh_body(entity))
    assert created.status_code == 201, created.text
    document = created.json()

    # Atomic bulk update of a foreign document fails outright and stores nothing.
    atomic = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{entity}/bulk",
        json={
            "mode": "update",
            "items": [
                {"id": document["id"], "version": document["version"], **_fresh_body(entity)}
            ],
        },
    )
    assert atomic.status_code == 404

    # Non-atomic reports the foreign id per item (207) and still stores nothing foreign.
    split = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{entity}/bulk?atomic=false",
        json={
            "mode": "update",
            "items": [
                {"id": document["id"], "version": document["version"], **_fresh_body(entity)}
            ],
        },
    )
    assert split.status_code == 207, split.text
    body = split.json()
    assert body["items"] == [None]
    assert len(body["errors"]) == 1
    assert body["errors"][0]["index"] == 0
    assert body["errors"][0]["status"] == 404

    # Bulk create always lands in the caller's own tenant.
    made = await _request(
        app_b,
        "POST",
        f"/api/v1/resource/{entity}/bulk",
        json={"mode": "create", "items": [_fresh_body(entity)]},
    )
    assert made.status_code == 201, made.text

    admin = await _admin()
    try:
        assert await _tenant_row_count(admin, entity, seed["tenant_b"]["tenant_id"]) == 1
        reread = await _request(app_a, "GET", f"/api/v1/resource/{entity}/{document['id']}")
        assert reread.status_code == 200
        assert reread.json() == document
    finally:
        await admin.close()


@pytest_asyncio.fixture
async def catalog_members() -> AsyncIterator[dict[str, Any]]:
    """Two Tenant-Admin members with only a real module flag; no business tables.

    The module catalog tests need tenants plus ``meta`` flags, not the
    ``t99.Widget`` table, so they skip ``ensure_widget`` and stay immune
    to widget DDL contention from concurrently running suites.
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "mod-a")
    tenant_b = await _make_member(admin, "mod-b")
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'crm', 'enabled')",
            tenant["tenant_id"],
        )
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for tenant in (tenant_a, tenant_b):
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            await admin.close()


async def test_module_catalog_is_tenant_scoped(catalog_members: dict[str, Any]) -> None:
    """The module catalog reflects only the caller's own tenant flags.

    Uses :func:`catalog_members` instead of ``seed``: the catalog needs no
    business tables, so these tests skip ``ensure_widget`` and stay immune
    to ``t99.widget`` DDL contention from concurrently running suites.
    """
    admin = await _admin()
    try:
        # Tenant B drops its crm flag; tenant A keeps it.
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'crm'",
            catalog_members["tenant_b"]["tenant_id"],
        )
    finally:
        await admin.close()
    app_a = _app_for(catalog_members["tenant_a"])
    app_b = _app_for(catalog_members["tenant_b"])

    catalog_a = await _request(app_a, "GET", "/api/v1/modules")
    catalog_b = await _request(app_b, "GET", "/api/v1/modules")
    assert catalog_a.status_code == 200, catalog_a.text
    assert catalog_b.status_code == 200, catalog_b.text
    assert all(m["name"] != "core" for m in catalog_a.json())
    assert all(m["name"] != "core" for m in catalog_b.json())
    crm_a = next(m for m in catalog_a.json() if m["name"] == "crm")
    crm_b = next(m for m in catalog_b.json() if m["name"] == "crm")
    assert crm_a["enabled"] is True
    assert crm_b["enabled"] is False

    detail_a = await _request(app_a, "GET", "/api/v1/modules/crm")
    detail_b = await _request(app_b, "GET", "/api/v1/modules/crm")
    assert detail_a.status_code == 200, detail_a.text
    assert detail_b.status_code == 200, detail_b.text
    assert detail_a.json()["enabled"] is True
    assert detail_b.json()["enabled"] is False

    dumped = catalog_a.text + catalog_b.text + detail_a.text + detail_b.text
    assert str(catalog_members["tenant_a"]["tenant_id"]) not in dumped
    assert str(catalog_members["tenant_b"]["tenant_id"]) not in dumped


async def test_my_files_stay_in_the_tenant_they_were_made_in(
    catalog_members: dict[str, Any],
) -> None:
    """Not even the person who made a file finds it from another tenant of theirs."""
    here, there = catalog_members["tenant_a"], catalog_members["tenant_b"]
    abroad = {**here, "tenant_id": there["tenant_id"]}
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id)"
            " SELECT tenant_id, $2, role_id FROM core.user_role WHERE tenant_id = $1",
            there["tenant_id"],
            here["user_id"],
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " SELECT unnest($1::uuid[]), 'import_export', 'enabled'",
            [here["tenant_id"], there["tenant_id"]],
        )
        made = await _request(
            _app_for(abroad), "POST", "/api/v1/import_export/export/core.Company", json={}
        )
        assert made.status_code == 201, made.text
        listed = await _request(_app_for(abroad), "GET", "/api/v1/my-files")
        [file] = listed.json()["items"]

        for other in (here, there):
            answer = await _request(_app_for(other), "GET", "/api/v1/my-files")
            assert answer.json() == {"items": [], "next_cursor": None, "incomplete": False}
        app = _app_for(here)
        path = f"/api/v1/my-files/import_export/{file['id']}"
        assert (await _request(app, "GET", f"{path}/download")).status_code == 404
        assert (await _request(app, "POST", f"{path}/repeat")).status_code == 404
        assert await admin.fetchval(
            "SELECT count(*) = 1 FROM import_export.transfer_job WHERE tenant_id = ANY($1::uuid[])",
            [here["tenant_id"], there["tenant_id"]],
        )
    finally:
        await admin.execute(
            "DELETE FROM import_export.transfer_job WHERE tenant_id = $1", there["tenant_id"]
        )
        await admin.close()


async def test_module_enable_disable_are_tenant_scoped(
    catalog_members: dict[str, Any],
) -> None:
    """Enable/disable write only the caller's tenant (no tenant parameter exists)."""
    admin = await _admin()
    try:
        for tenant in (catalog_members["tenant_a"], catalog_members["tenant_b"]):
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'crm'",
                tenant["tenant_id"],
            )
    finally:
        await admin.close()
    app_a = _app_for(catalog_members["tenant_a"])
    app_b = _app_for(catalog_members["tenant_b"])

    enabled = await _request(app_a, "POST", "/api/v1/modules/crm/enable", json={})
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["to_enable"] == ["crm"]
    assert enabled.json()["applied"] is True

    catalog_a = await _request(app_a, "GET", "/api/v1/modules")
    catalog_b = await _request(app_b, "GET", "/api/v1/modules")
    crm_a = next(m for m in catalog_a.json() if m["name"] == "crm")
    crm_b = next(m for m in catalog_b.json() if m["name"] == "crm")
    assert crm_a["enabled"] is True
    assert crm_b["enabled"] is False

    # The kernel cannot be enabled or disabled; the refusal changes nothing.
    for path in ("/api/v1/modules/core/enable", "/api/v1/modules/core/disable"):
        refused = await _request(app_a, "POST", path, json={})
        assert refused.status_code in (400, 404), refused.text
    reread_a = await _request(app_a, "GET", "/api/v1/modules/crm")
    reread_b = await _request(app_b, "GET", "/api/v1/modules/crm")
    assert reread_a.json()["enabled"] is True
    assert reread_b.json()["enabled"] is False


async def test_country_catalog_is_tenant_scoped(seed: dict[str, Any]) -> None:
    """The pack list is build-level; the selected country is own-tenant only."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for tenant, country in (
            (seed["tenant_a"], "HU"),
            (seed["tenant_b"], "DE"),
        ):
            await admin.execute(
                "INSERT INTO core.company (id, tenant_id, name, company_name, country)"
                " VALUES ($1, $2, $3, $4, $5)",
                uuid.uuid4(),
                tenant["tenant_id"],
                f"COMP-ISO-{country}",
                f"Iso {country}",
                country,
            )
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])
        read_a = await _request(app_a, "GET", "/api/v1/countries")
        read_b = await _request(app_b, "GET", "/api/v1/countries")
        assert read_a.status_code == 200, read_a.text
        assert read_b.status_code == 200, read_b.text
        assert read_a.json()["selected"] == "HU"
        assert read_b.json()["selected"] == "DE"
        assert str(seed["tenant_a"]["tenant_id"]) not in json.dumps(read_a.json())
        assert str(seed["tenant_b"]["tenant_id"]) not in json.dumps(read_b.json())
        one = await _request(app_a, "GET", "/api/v1/countries/hu")
        assert one.status_code == 200, one.text
        assert one.json()["selected"] is True
    finally:
        await admin.close()


async def test_navigation_is_tenant_scoped(seed: dict[str, Any]) -> None:
    """Navigation is permission-aware, tenant-scoped, and leaks no tenant ids."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    for app in (app_a, app_b):
        response = await _request(app, "GET", "/api/v1/meta/navigation")
        assert response.status_code == 200, response.text
        body = response.json()
        assert isinstance(body["navigation"], list)
        assert {entry["path"] for entry in body["navigation"]} >= {
            f"/app/{COMPANY}",
            f"/app/{WIDGET}",
        }
        assert all(entry["section"] and entry["label"] for entry in body["navigation"])
        assert set(body["enabled_modules"]) >= {"t99"}
        assert "core" not in body["enabled_modules"]
        dumped = json.dumps(body)
        assert str(seed["tenant_a"]["tenant_id"]) not in dumped
        assert str(seed["tenant_b"]["tenant_id"]) not in dumped

    # ETag round-trip: the caller's own validator hits, and navigation
    # entries never expose child or tenant-scoped rows.
    first = await _request(app_a, "GET", "/api/v1/meta/navigation")
    assert first.headers.get("etag")
    cached = await _request(
        app_a, "GET", "/api/v1/meta/navigation", headers={"if-none-match": first.headers["etag"]}
    )
    assert cached.status_code == 304


async def test_features_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Feature verdicts follow the caller's own enablement, never the other's.

    A scratch provider (``courier`` → ``post.send``, never a business
    module) is enabled for tenant A only: A sees the feature available,
    B sees it unavailable with the enablement reason. Kernel flags need
    nobody enabled. Neither body nor validator leaks a tenant id, and
    each tenant's ETag round-trips independently.
    """
    from erp_core.modules.features import get_feature_manifests, get_feature_registry
    from erp_core.modules.manifest import ModuleManifest
    from erp_core.modules.registration import Module, ModuleEntry
    from erp_core.registries import build_engine_registries
    from erp_core.services import get_service_registry

    class CourierModule(Module):
        name = "courier"

        def register(self, ctx: Any) -> None:
            ctx.features.provide("post.send")

    # Building registries publishes them process-wide: put back what was there.
    previous = (get_feature_registry(), get_feature_manifests(), get_service_registry())
    registries = await build_engine_registries(
        {
            "courier": ModuleEntry(
                manifest=ModuleManifest(
                    name="courier",
                    version="1.0.0",
                    provides_features=("post.send",),
                ),
                module=CourierModule(),
            ),
        }
    )

    def _app_with(member: dict[str, UUID]) -> FastAPI:
        app = create_app()
        app.state.engine_registries = registries

        def _override() -> RequestContext:
            return _ctx_for(member)

        app.dependency_overrides[get_request_context] = _override
        return app

    app_a = _app_with(seed["tenant_a"])
    app_b = _app_with(seed["tenant_b"])
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'courier', 'enabled')"
            " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'enabled'",
            seed["tenant_a"]["tenant_id"],
        )

        response_a = await _request(app_a, "GET", "/api/v1/meta/features")
        response_b = await _request(app_b, "GET", "/api/v1/meta/features")
        assert response_a.status_code == 200, response_a.text
        assert response_b.status_code == 200, response_b.text
        verdicts_a = {row["id"]: row for row in response_a.json()["features"]}
        verdicts_b = {row["id"]: row for row in response_b.json()["features"]}
        assert verdicts_a["post.send"]["available"] is True
        assert verdicts_a["post.send"]["provider"] == "courier"
        assert verdicts_b["post.send"]["available"] is False
        assert "not enabled" in (verdicts_b["post.send"]["reason"] or "")
        for body in (response_a.json(), response_b.json()):
            dumped = json.dumps(body)
            assert str(seed["tenant_a"]["tenant_id"]) not in dumped
            assert str(seed["tenant_b"]["tenant_id"]) not in dumped
        assert response_a.headers["etag"] != response_b.headers["etag"]

        cached_a = await _request(
            app_a,
            "GET",
            "/api/v1/meta/features",
            headers={"if-none-match": response_a.headers["etag"]},
        )
        assert cached_a.status_code == 304
        cached_b = await _request(
            app_b,
            "GET",
            "/api/v1/meta/features",
            headers={"if-none-match": response_b.headers["etag"]},
        )
        assert cached_b.status_code == 304
        # A's validator means nothing to B: per-tenant validators never hit.
        cross = await _request(
            app_b,
            "GET",
            "/api/v1/meta/features",
            headers={"if-none-match": response_a.headers["etag"]},
        )
        assert cross.status_code == 200
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE module = 'courier' AND tenant_id = $1",
                seed["tenant_a"]["tenant_id"],
            )
        finally:
            await admin.close()
        from erp_core.modules.features import (
            invalidate_feature_cache,
            set_feature_manifests,
            set_feature_registry,
        )
        from erp_core.services import set_service_registry

        set_feature_registry(previous[0])
        set_feature_manifests(previous[1])
        set_service_registry(previous[2])
        invalidate_feature_cache()


async def test_tax_provider_catalog_is_tenant_scoped(seed: dict[str, Any]) -> None:
    """Provider availability follows the caller's tenant, without leaking ids."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'tax_hu', 'enabled')"
            " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'enabled'",
            seed["tenant_a"]["tenant_id"],
        )
        from erp_core.modules.features import invalidate_feature_cache

        invalidate_feature_cache(str(seed["tenant_a"]["tenant_id"]))
        invalidate_feature_cache(str(seed["tenant_b"]["tenant_id"]))
        response_a = await _request(app_a, "GET", "/api/v1/tax/providers")
        response_b = await _request(app_b, "GET", "/api/v1/tax/providers")
        assert response_a.status_code == 200, response_a.text
        assert response_b.status_code == 200, response_b.text
        providers_a = {row["code"]: row for row in response_a.json()["providers"]}
        providers_b = {row["code"]: row for row in response_b.json()["providers"]}
        assert providers_a["simple"]["available"] is True
        assert providers_b["simple"]["available"] is True
        assert providers_a["hu"]["available"] is True
        assert providers_b["hu"]["available"] is False
        assert "not enabled" in (providers_b["hu"]["reason"] or "")
        for body in (response_a.json(), response_b.json()):
            dumped = json.dumps(body)
            assert str(seed["tenant_a"]["tenant_id"]) not in dumped
            assert str(seed["tenant_b"]["tenant_id"]) not in dumped
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE module = 'tax_hu' AND tenant_id = $1",
                seed["tenant_a"]["tenant_id"],
            )
        finally:
            await admin.close()
        from erp_core.modules.features import invalidate_feature_cache

        invalidate_feature_cache(str(seed["tenant_a"]["tenant_id"]))
        invalidate_feature_cache(str(seed["tenant_b"]["tenant_id"]))


async def test_tenant_openapi_never_leaks_custom_fields(seed: dict[str, Any]) -> None:
    """Per-tenant OpenAPI carries only the caller's custom fields."""
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            COMPANY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()

        doc_a = await _request(_app_for(seed["tenant_a"]), "GET", "/api/v1/openapi.json")
        doc_b = await _request(_app_for(seed["tenant_b"]), "GET", "/api/v1/openapi.json")
        assert doc_a.status_code == 200, doc_a.text
        assert doc_b.status_code == 200, doc_b.text
        dumped_a = json.dumps(doc_a.json())
        dumped_b = json.dumps(doc_b.json())
        assert "nickname" in dumped_a
        assert "nickname" not in dumped_b
        assert str(seed["tenant_b"]["tenant_id"]) not in dumped_a
        assert str(seed["tenant_a"]["tenant_id"]) not in dumped_b
        assert doc_a.headers["etag"] != doc_b.headers["etag"]

        cached = await _request(
            _app_for(seed["tenant_a"]),
            "GET",
            "/api/v1/openapi.json",
            headers={"if-none-match": doc_a.headers["etag"]},
        )
        assert cached.status_code == 304
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
            COMPANY,
            seed["tenant_a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


async def test_tenant_openapi_reflects_custom_field_lifecycle(seed: dict[str, Any]) -> None:
    """A field created through the custom-fields endpoint appears in the
    caller's per-tenant OpenAPI document, and deactivating it removes it
    again (issues #13, #33).
    """
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(
        app_a,
        "POST",
        f"/api/v1/meta/{WIDGET}/custom-fields",
        json={"name": "loyalty_tier", "type": "data", "label": "Loyalty tier"},
    )
    assert created.status_code == 201, created.text

    doc_a = await _request(app_a, "GET", "/api/v1/openapi.json")
    doc_b = await _request(app_b, "GET", "/api/v1/openapi.json")
    assert doc_a.status_code == 200, doc_a.text
    assert doc_b.status_code == 200, doc_b.text
    schemas_a = doc_a.json()["components"]["schemas"]
    schemas_b = doc_b.json()["components"]["schemas"]
    for schema in ("T99WidgetCreate", "T99WidgetUpdate", "T99Widget"):
        assert "loyalty_tier" in schemas_a[schema]["properties"], schema
        assert "loyalty_tier" not in schemas_b[schema]["properties"], schema

    deleted = await _request(app_a, "DELETE", f"/api/v1/meta/{WIDGET}/custom-fields/loyalty_tier")
    assert deleted.status_code == 204, deleted.text

    reread = await _request(app_a, "GET", "/api/v1/openapi.json")
    assert reread.status_code == 200, reread.text
    assert reread.headers["etag"] != doc_a.headers["etag"]
    schemas_reread = reread.json()["components"]["schemas"]
    for schema in ("T99WidgetCreate", "T99WidgetUpdate", "T99Widget"):
        assert "loyalty_tier" not in schemas_reread[schema]["properties"], schema


async def _seed_settings_scratch(tmp_path: Path) -> asyncpg.Connection:
    """Create and sync the scratch singleton module; caller cleans up."""
    admin = await _admin()
    write_module(tmp_path)
    await create_tables(admin)
    await sync_metadata(admin, tmp_path)
    return admin


async def _drop_settings_scratch(admin: asyncpg.Connection, seed: dict[str, Any]) -> None:
    tenants = [seed["tenant_a"]["tenant_id"], seed["tenant_b"]["tenant_id"]]
    await delete_rows(admin, tenants)
    await delete_metadata(admin)
    await admin.close()


async def test_settings_get_never_leaks_across_tenants(
    seed: dict[str, Any], tmp_path: Path
) -> None:
    """Each tenant's settings read returns its own document, never the other's."""
    admin = await _seed_settings_scratch(tmp_path)
    try:
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])

        doc_a = await _request(app_a, "GET", f"/api/v1/settings/{SETTINGS}")
        assert doc_a.status_code == 200, doc_a.text
        got_a = await _request(app_a, "GET", f"/api/v1/settings/{SETTINGS}")
        assert got_a.status_code == 200, got_a.text
        assert got_a.json()["id"] == doc_a.json()["id"]

        got_b = await _request(app_b, "GET", f"/api/v1/settings/{SETTINGS}")
        assert got_b.status_code == 200, got_b.text
        assert got_b.json()["id"] != doc_a.json()["id"]
        assert got_b.json()["mode"] == "auto"

        # Admin leg: one row per tenant, each tenant-scoped.
        for member in (seed["tenant_a"], seed["tenant_b"]):
            count = await admin.fetchval(
                "SELECT count(*) FROM t37.settings WHERE tenant_id = $1",
                member["tenant_id"],
            )
            assert count == 1
    finally:
        await _drop_settings_scratch(admin, seed)


async def test_settings_patch_never_leaks_across_tenants(
    seed: dict[str, Any], tmp_path: Path
) -> None:
    """Tenant B patching its settings changes only tenant B's row."""
    admin = await _seed_settings_scratch(tmp_path)
    try:
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])

        doc_a = await _request(app_a, "GET", f"/api/v1/settings/{SETTINGS}")
        assert doc_a.status_code == 200, doc_a.text

        patched = await _request(
            app_b,
            "PATCH",
            f"/api/v1/settings/{SETTINGS}",
            json={"mode": "manual", "version": 1},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["mode"] == "manual"

        reread_a = await _request(app_a, "GET", f"/api/v1/settings/{SETTINGS}")
        assert reread_a.status_code == 200, reread_a.text
        assert reread_a.json()["id"] == doc_a.json()["id"]
        assert reread_a.json()["mode"] == "auto"

        # Admin leg: B's row changed, A's row untouched.
        mode_a = await admin.fetchval(
            "SELECT mode FROM t37.settings WHERE tenant_id = $1",
            seed["tenant_a"]["tenant_id"],
        )
        mode_b = await admin.fetchval(
            "SELECT mode FROM t37.settings WHERE tenant_id = $1",
            seed["tenant_b"]["tenant_id"],
        )
        assert (mode_a, mode_b) == ("auto", "manual")
    finally:
        await _drop_settings_scratch(admin, seed)


async def test_realtime_stream_is_tenant_isolated(seed: dict[str, Any]) -> None:
    """A subscriber in tenant A never receives tenant B hints (and vice versa)."""
    from live_server import live_server, next_data_payload, next_line

    await hub.reset_for_tests()
    try:
        async with (
            live_server(_ctx_for(seed["tenant_a"])) as base_url,
            httpx.AsyncClient(base_url=base_url) as client,
            client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
        ):
            assert stream.status_code == 200
            lines = stream.aiter_lines()
            assert await next_line(lines) == ": connected"
            tenant_b = seed["tenant_b"]["tenant_id"]
            hub.publish_local(
                {
                    "tenant_id": str(tenant_b),
                    "entity": WIDGET,
                    "id": str(uuid.uuid4()),
                    "version": 1,
                    "event": "created",
                }
            )
            # Give a foreign hint every chance to arrive (a timed read
            # would cancel httpx's pending next-line poll and break the
            # stream, so sleep instead): anything queued must be ours.
            await asyncio.sleep(1.0)
            own_id = uuid.uuid4()
            hub.publish_local(
                {
                    "tenant_id": str(seed["tenant_a"]["tenant_id"]),
                    "entity": WIDGET,
                    "id": str(own_id),
                    "version": 1,
                    "event": "created",
                }
            )
            hint = await next_data_payload(lines, timeout=5.0)
            assert hint["id"] == str(own_id)
    finally:
        await hub.reset_for_tests()


class _FakeAdminClient:
    """Minimal auth sidecar fake for isolation: fresh ids, no email delivery."""

    def __init__(self) -> None:
        self.sent_recovery: list[str] = []
        self.revoked: list[str] = []
        self.revoked_invitations: list[str] = []

    async def invite_user(self, email: str) -> str | None:
        return str(uuid.uuid4())

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        return str(uuid.uuid4())

    async def auth_config(self) -> AuthConfig:
        return AuthConfig(signup_enabled=False, email_verification_required=True)

    async def get_user(self, user_id: str) -> AuthUserInfo:
        raise errors.NotFound(f"Unknown user {user_id} in this tenant")

    async def delete_user(self, user_id: str) -> None:
        return None

    async def update_user(
        self, user_id: str, *, email: str | None = None, password: str | None = None
    ) -> AuthUserInfo:
        raise errors.NotFound(f"Unknown user {user_id} in this tenant")

    async def send_recovery_email(self, user_id: str) -> None:
        self.sent_recovery.append(user_id)

    async def revoke_invitation(self, user_id: str) -> None:
        self.revoked_invitations.append(user_id)

    async def revoke_sessions(self, user_id: str) -> int:
        self.revoked.append(user_id)
        return 0


def _claims_app_for(user_id: UUID, email: str) -> FastAPI:
    app = create_app()

    def _override() -> VerifiedClaims:
        return VerifiedClaims(user_id=str(user_id), email=email)

    app.dependency_overrides[get_verified_claims] = _override
    return app


async def test_users_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """User/invitation admin routes never cross tenants (issue #215).

    A's directory, detail, sessions, invitations and assignables contain
    only A; every cross-tenant id (member, invitation) is 404 from B, and
    B's invitation list stays empty after A invites.
    """
    fake = _FakeAdminClient()
    set_admin_client(fake)
    try:
        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])
        user_b = str(seed["tenant_b"]["user_id"])

        listed_a = await _request(app_a, "GET", "/api/v1/users")
        assert listed_a.status_code == 200, listed_a.text
        assert {user["email"] for user in listed_a.json()["users"]} == {
            f"iso6-a-{seed['tenant_a']['user_id'].hex}@test.example"
        }
        listed_b = await _request(app_b, "GET", "/api/v1/users")
        assert listed_b.status_code == 200, listed_b.text
        assert {user["email"] for user in listed_b.json()["users"]} == {
            f"iso6-b-{seed['tenant_b']['user_id'].hex}@test.example"
        }

        assignables = await _request(app_a, "GET", "/api/v1/users/assignables")
        assert assignables.status_code == 200, assignables.text
        assert {item["name"] for item in assignables.json()["roles"]} >= {"Tenant Admin"}

        for method, path in (
            ("GET", f"/api/v1/users/{user_b}"),
            ("PATCH", f"/api/v1/users/{user_b}"),
            ("DELETE", f"/api/v1/users/{user_b}"),
            ("POST", f"/api/v1/users/{user_b}/deactivate"),
            ("POST", f"/api/v1/users/{user_b}/reactivate"),
            ("GET", f"/api/v1/users/{user_b}/sessions"),
            ("POST", f"/api/v1/users/{user_b}/sign-out"),
            ("POST", f"/api/v1/users/{user_b}/force-password-reset"),
        ):
            response = await _request(app_a, method, path, json={})
            assert response.status_code == 404, f"{method} {path}: {response.text}"

        invited = await _request(
            app_a, "POST", "/api/v1/users/invite", json={"email": "iso215@test.example"}
        )
        # No roles: the invitation is refused before any cross-tenant read.
        assert invited.status_code == 400, invited.text

        admin = await _admin()
        try:
            role_a = await admin.fetchval(
                "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'",
                seed["tenant_a"]["tenant_id"],
            )
        finally:
            await admin.close()
        invited = await _request(
            app_a,
            "POST",
            "/api/v1/users/invite",
            json={"email": "iso215@test.example", "role_ids": [str(role_a)]},
        )
        assert invited.status_code == 201, invited.text
        invitation_id = invited.json()["id"]

        invitations_b = await _request(app_b, "GET", "/api/v1/invitations")
        assert invitations_b.status_code == 200, invitations_b.text
        assert invitations_b.json() == {"invitations": [], "total": 0}

        for path in (
            f"/api/v1/invitations/{invitation_id}/resend",
            f"/api/v1/invitations/{invitation_id}/revoke",
        ):
            response = await _request(app_b, "POST", path)
            assert response.status_code == 404, f"{path}: {response.text}"
    finally:
        set_admin_client(None)


@pytest_asyncio.fixture
async def _stubbed_safe_auth() -> AsyncIterator[_FakeAdminClient]:
    """Stub the auth sidecar client with safe settings (isolation, not the gate)."""
    fake = _FakeAdminClient()
    set_admin_client(fake)
    try:
        yield fake
    finally:
        set_admin_client(None)


async def test_users_self_service_is_caller_scoped(
    seed: dict[str, Any], monkeypatch: Any, _stubbed_safe_auth: _FakeAdminClient
) -> None:
    """Profile, pending invitations and acceptance are caller-scoped (#215).

    Each caller reads and edits only their own profile; pending invitations
    match the verified email only; accepting with another email is 403 and
    unknown ids are 404 (never another tenant's emails). The Auth settings
    are stubbed safe so the scenarios exercise isolation, not the gate.
    """
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    profile_a = await _request(app_a, "GET", "/api/v1/profile")
    assert profile_a.status_code == 200, profile_a.text
    assert profile_a.json()["email"] == f"iso6-a-{seed['tenant_a']['user_id'].hex}@test.example"
    profile_b = await _request(app_b, "GET", "/api/v1/profile")
    assert profile_b.status_code == 200, profile_b.text
    assert "iso6-a-" not in profile_b.json()["email"]

    patched = await _request(app_a, "PATCH", "/api/v1/profile", json={"language": "de"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["language"] == "de"
    unchanged = await _request(app_b, "GET", "/api/v1/profile")
    assert unchanged.json().get("language") is None

    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO core.invitation (tenant_id, email) VALUES ($1, 'roamer215@test.example')",
            seed["tenant_a"]["tenant_id"],
        )
    finally:
        await admin.close()
    try:
        roamer = _claims_app_for(uuid.uuid4(), "roamer215@test.example")
        pending = await _request(roamer, "GET", "/api/v1/invitations/pending")
        assert pending.status_code == 200, pending.text
        assert [item["tenant_id"] for item in pending.json()] == [
            str(seed["tenant_a"]["tenant_id"])
        ]
        stranger = _claims_app_for(uuid.uuid4(), "nobody215@test.example")
        assert (await _request(stranger, "GET", "/api/v1/invitations/pending")).json() == []

        invitation_id = pending.json()[0]["invitation_id"]
        # No effective grant (seeded without roles): acceptance fails closed.
        refused = await _request(
            roamer, "POST", "/api/v1/invitations/accept", json={"invitation_id": invitation_id}
        )
        assert refused.status_code == 400, refused.text
        other = _claims_app_for(seed["tenant_b"]["user_id"], "other215@test.example")
        forbidden = await _request(
            other, "POST", "/api/v1/invitations/accept", json={"invitation_id": invitation_id}
        )
        assert forbidden.status_code == 403, forbidden.text
        missing = await _request(
            roamer, "POST", "/api/v1/invitations/accept", json={"invitation_id": str(uuid.uuid4())}
        )
        assert missing.status_code == 404, missing.text
    finally:
        admin = await _admin()
        try:
            await admin.execute(
                "DELETE FROM core.invitation WHERE tenant_id = $1",
                seed["tenant_a"]["tenant_id"],
            )
        finally:
            await admin.close()

    signed_out = await _request(app_a, "POST", "/api/v1/profile/sign-out-everywhere")
    assert signed_out.status_code == 204, signed_out.text
    # Only the caller's own sessions are revoked, never another tenant's user.
    assert _stubbed_safe_auth.revoked == [str(seed["tenant_a"]["user_id"])]


# ---------------------------------------------------------------------------
# Tenant settings, string overrides and frontend bundles (issue #221)
# ---------------------------------------------------------------------------


async def test_tenants_current_is_caller_scoped(seed: dict[str, Any]) -> None:
    """GET /api/v1/tenants/current only ever describes the caller's tenant."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    got_a = await _request(app_a, "GET", "/api/v1/tenants/current")
    assert got_a.status_code == 200, got_a.text
    assert got_a.json()["id"] == str(seed["tenant_a"]["tenant_id"])
    got_b = await _request(app_b, "GET", "/api/v1/tenants/current")
    assert got_b.status_code == 200, got_b.text
    assert got_b.json()["id"] == str(seed["tenant_b"]["tenant_id"])
    assert got_b.json()["slug"] != got_a.json()["slug"]


async def test_tenant_language_update_stays_in_own_tenant(seed: dict[str, Any]) -> None:
    """PATCH /api/v1/tenants/current writes the caller's tenant row only."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    patched = await _request(
        app_a, "PATCH", "/api/v1/tenants/current", json={"default_language": "de"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["default_language"] == "de"

    still_b = await _request(app_b, "GET", "/api/v1/tenants/current")
    assert still_b.status_code == 200, still_b.text
    assert still_b.json()["default_language"] != "de"

    admin = await _admin()
    try:
        assert (
            await admin.fetchval(
                "SELECT default_language FROM core.tenant WHERE id = $1",
                seed["tenant_a"]["tenant_id"],
            )
            == "de"
        )
        assert (
            await admin.fetchval(
                "SELECT default_language FROM core.tenant WHERE id = $1",
                seed["tenant_b"]["tenant_id"],
            )
            is None
        )
    finally:
        await admin.close()


async def test_string_override_routes_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """Tenant B's admin can neither list, create into, nor delete A's overrides.

    Overrides live in tenant-scoped ``meta.customization`` rows: the list shows
    only the caller's rows, and deleting a foreign id is a 404 that changes
    nothing.
    """
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    admin = await _admin()
    try:
        created = await _request(
            app_a,
            "POST",
            "/api/v1/meta/string-overrides",
            json={"target": "shell.nav.home", "language": "de", "value": "Startseite"},
        )
        assert created.status_code == 201, created.text
        override_id = created.json()["id"]

        list_a = await _request(app_a, "GET", "/api/v1/meta/string-overrides")
        assert list_a.status_code == 200, list_a.text
        assert [row["id"] for row in list_a.json()] == [override_id]

        list_b = await _request(app_b, "GET", "/api/v1/meta/string-overrides")
        assert list_b.status_code == 200, list_b.text
        assert list_b.json() == []

        foreign = await _request(app_b, "DELETE", f"/api/v1/meta/string-overrides/{override_id}")
        assert foreign.status_code == 404

        reread = await _request(app_a, "GET", "/api/v1/meta/string-overrides")
        assert reread.status_code == 200, reread.text
        assert [row["id"] for row in reread.json()] == [override_id]

        # B's own override lands in B and never in A.
        created_b = await _request(
            app_b,
            "POST",
            "/api/v1/meta/string-overrides",
            json={"target": "shell.nav.home", "language": "fr", "value": "Accueil"},
        )
        assert created_b.status_code == 201, created_b.text
        both_a = await _request(app_a, "GET", "/api/v1/meta/string-overrides")
        assert [row["id"] for row in both_a.json()] == [override_id]
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.customization WHERE kind = 'string_override'"
                " AND tenant_id = ANY($1)",
                [seed["tenant_a"]["tenant_id"], seed["tenant_b"]["tenant_id"]],
            )
        finally:
            await admin.close()


async def test_strings_catalog_never_leaks_across_tenants(seed: dict[str, Any]) -> None:
    """GET /api/v1/meta/strings merges only the caller's own overrides."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    admin = await _admin()
    try:
        created = await _request(
            app_a,
            "POST",
            "/api/v1/meta/string-overrides",
            json={"target": "shell.nav.home", "language": "de", "value": "Startseite-A"},
        )
        assert created.status_code == 201, created.text

        catalog_a = await _request(app_a, "GET", "/api/v1/meta/strings?language=de")
        assert catalog_a.status_code == 200, catalog_a.text
        assert catalog_a.json()["language"] == "de"
        assert catalog_a.json()["strings"].get("shell.nav.home") == "Startseite-A"

        catalog_b = await _request(app_b, "GET", "/api/v1/meta/strings?language=de")
        assert catalog_b.status_code == 200, catalog_b.text
        assert "shell.nav.home" not in catalog_b.json()["strings"]
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.customization WHERE kind = 'string_override'"
                " AND tenant_id = ANY($1)",
                [seed["tenant_a"]["tenant_id"], seed["tenant_b"]["tenant_id"]],
            )
        finally:
            await admin.close()


async def _publish_scratch_bundle(
    admin: asyncpg.Connection, store: Path, source: Path
) -> dict[str, Any]:
    """Publish a bundle for the scratch ``t99`` module into an isolated store."""
    from erp_api.frontend_modules import invalidate_bundle_index
    from erp_core.frontend import (
        bundle_store_dir,
        install_bundle_from_dir,
        sha384_sri,
        upsert_bundle_row,
    )

    module, version, entry = "t99", "1.0.0", "index.js"
    body = b"export default {name: 't99-iso'};"
    manifest_data = {
        "name": module,
        "version": version,
        "entry": entry,
        "files": [{"path": entry, "sha384": sha384_sri(body), "size": len(body)}],
        "depends": ["core"],
        "platform": ">=0.1",
        "shared": {"react": "19.0.0"},
        "navigation": [{"section": "Extras", "label": "T99 Board", "path": "/t99"}],
    }
    store.mkdir(parents=True, exist_ok=True)
    source.mkdir(parents=True, exist_ok=True)
    (source / "bundle.json").write_text(json.dumps(manifest_data), encoding="utf-8")
    (source / entry).write_bytes(body)
    await admin.execute(
        "INSERT INTO meta.installed_module (name, version, state) VALUES ($1, $2, 'installed')"
        " ON CONFLICT (name) DO UPDATE SET version = $2, state = 'installed'",
        module,
        version,
    )
    invalidate_bundle_index()
    manifest = install_bundle_from_dir(
        source, module=module, platform_version="0.1.0", root=bundle_store_dir()
    )
    await upsert_bundle_row(admin, manifest)
    invalidate_bundle_index()
    return {"module": module, "version": version, "entry": entry, "body": body}


async def _unpublish_scratch_bundle(admin: asyncpg.Connection, module: str) -> None:
    """Remove the scratch bundle rows and files (mirror of the publish above)."""
    from erp_api.frontend_modules import invalidate_bundle_index
    from erp_core.frontend import bundle_store_dir, delete_bundle_row, remove_bundle_files

    invalidate_bundle_index()
    try:
        await delete_bundle_row(admin, module)
        await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", module)
    finally:
        remove_bundle_files(bundle_store_dir(), module)
        invalidate_bundle_index()


async def test_frontend_module_listing_is_tenant_scoped(
    seed: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/v1/meta/frontend-modules lists only the caller's enabled bundles.

    A bundle published for the scratch ``t99`` module (enabled for A,
    disabled for B mid-test) appears in A's listing with its entry URL
    and SRI hash, never in B's.
    """
    monkeypatch.setenv("JUSTERP_FRONTEND_BUNDLES_DIR", str(tmp_path / "bundles-iso"))
    admin = await _admin()
    try:
        published = await _publish_scratch_bundle(
            admin, tmp_path / "bundles-iso", tmp_path / "source-iso"
        )
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = $2",
            seed["tenant_b"]["tenant_id"],
            published["module"],
        )

        app_a = _app_for(seed["tenant_a"])
        app_b = _app_for(seed["tenant_b"])
        list_a = await _request(app_a, "GET", "/api/v1/meta/frontend-modules")
        assert list_a.status_code == 200, list_a.text
        modules_a = list_a.json()["modules"]
        assert [entry["module"] for entry in modules_a] == [published["module"]]
        assert modules_a[0]["entry"].startswith(
            f"/api/v1/frontend-modules/{published['module']}/{published['version']}/"
        )
        assert modules_a[0]["integrity"]

        list_b = await _request(app_b, "GET", "/api/v1/meta/frontend-modules")
        assert list_b.status_code == 200, list_b.text
        assert list_b.json()["modules"] == []
    finally:
        try:
            await _unpublish_scratch_bundle(admin, "t99")
        finally:
            await admin.close()


async def test_frontend_bundle_serving_is_installed_only(
    seed: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bundle files are public static code: served when published, 404 otherwise.

    Serving needs no authentication by design — the code carries no tenant
    data and is identical for every tenant (the SRI-verified, tenant-scoped
    listing above is the enablement boundary) — but only installed,
    published modules resolve. Anything else is a 404.
    """
    monkeypatch.setenv("JUSTERP_FRONTEND_BUNDLES_DIR", str(tmp_path / "bundles-iso"))
    admin = await _admin()
    try:
        published = await _publish_scratch_bundle(
            admin, tmp_path / "bundles-iso", tmp_path / "source-iso"
        )
        # No dependency overrides: the route is public on purpose.
        app = create_app()
        served = await _request(
            app,
            "GET",
            f"/api/v1/frontend-modules/{published['module']}"
            f"/{published['version']}/{published['entry']}",
        )
        assert served.status_code == 200, served.text
        assert served.content == published["body"]

        assert (
            await _request(app, "GET", "/api/v1/frontend-modules/ghost/9.9.9/index.js")
        ).status_code == 404
        assert (
            await _request(
                app,
                "GET",
                f"/api/v1/frontend-modules/{published['module']}/9.9.9/{published['entry']}",
            )
        ).status_code == 404
        assert (
            await _request(
                app,
                "GET",
                f"/api/v1/frontend-modules/{published['module']}/{published['version']}/missing.js",
            )
        ).status_code == 404
    finally:
        try:
            await _unpublish_scratch_bundle(admin, "t99")
        finally:
            await admin.close()


class _IdentityAdminClient(_FakeAdminClient):
    """Like the fake, but the identities exist: a service account needs one."""

    def __init__(self) -> None:
        super().__init__()
        self.identities: list[UUID] = []

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        admin = await _admin()
        try:
            self.identities.append(uuid.uuid4())
            await create_identity_user(admin, self.identities[-1], email)
        finally:
            await admin.close()
        return str(self.identities[-1])


async def test_service_accounts_are_tenant_scoped(seed: dict[str, Any]) -> None:
    """An administrator of B neither sees nor changes an account of A (issue #412)."""
    client = _IdentityAdminClient()
    set_admin_client(client)
    base = "/api/v1/access/service-accounts"
    app_a, app_b = _app_for(seed["tenant_a"]), _app_for(seed["tenant_b"])
    scopes = [{"entity": WIDGET, "actions": ["read"]}]
    try:
        types = await _request(app_a, "GET", f"{base}/record-types")
        assert WIDGET in {item["entity"] for item in types.json()["items"]}, types.text
        created = await _request(app_a, "POST", base, json={"name": "Shop", "scopes": scopes})
        assert created.status_code == 201, created.text
        account = f"{base}/{created.json()['id']}"
        issued = await _request(app_a, "POST", f"{account}/secrets", json={})
        assert issued.status_code == 201, issued.text
        secret = f"{account}/secrets/{issued.json()['id']}"

        assert (await _request(app_b, "GET", base)).json() == {"items": []}
        for method, path, body in (
            ("GET", account, None),
            ("PATCH", account, {"version": 1, "enabled": False}),
            ("POST", f"{account}/secrets", {}),
            ("DELETE", secret, None),
            ("DELETE", account, None),
        ):
            refused = await _request(app_b, method, path, json=body)
            assert refused.status_code == 404, (method, path, refused.text)
        # The name is free in B: A's account doesn't show there either.
        same = await _request(app_b, "POST", base, json={"name": "Shop"})
        assert same.status_code == 201, same.text

        unchanged = (await _request(app_a, "GET", account)).json()
        assert unchanged["enabled"] is True
        assert [item["id"] for item in unchanged["secrets"]] == [issued.json()["id"]]
        assert (await _request(app_a, "DELETE", secret)).status_code == 204
        assert (await _request(app_a, "DELETE", account)).status_code == 204
    finally:
        set_admin_client(None)
        admin = await _admin()
        try:
            for tenant in seed.values():
                await admin.execute(
                    "DELETE FROM core.service_account WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for identity in client.identities:
                await delete_identity_user(admin, identity)
        finally:
            await admin.close()
