-- Tenant language defaults and per-language string overrides (issue #254).
--
-- Kernel language support (§9.11, ARCHITECTURE.md §20 Localization): the
-- tenant default language and the optional allowed-language restriction
-- live on core.tenant (tenant-scoped platform state, not a module), and
-- per-language labels plus tenant string overrides are a tenant
-- customization kind (string_override, §8) resolved at the edge — the
-- compiled-metadata cache is never multiplied by language.
set lock_timeout = '5s';

-- Tenant default language (BCP-47, validated by the API against the
-- supported list) and the optional restriction a tenant admin may set.
-- NULL allowed_languages means "every supported language".
alter table core.tenant
  add column default_language text not null default 'en',
  add column allowed_languages text[];

alter table core.tenant
  add constraint ck_tenant_default_language_allowed
  check (allowed_languages is null or default_language = any (allowed_languages));

-- The per-language label kind: target is a metadata label path
-- (crm.Customer.fields.customer_name.label) or a catalog key
-- (shell.nav.home); payload carries {language, value}. Display-only, so
-- the §8 ceiling needs no tightening rule — writes stay tenant-admin
-- only through the customization API.
alter table meta.customization drop constraint ck_customization_kind;
alter table meta.customization
  add constraint ck_customization_kind check (kind in (
    'custom_field', 'property_override', 'view_patch', 'naming_override',
    'permission_rule', 'record_rule', 'workflow', 'print_format',
    'report', 'automation', 'theme', 'string_override'));

comment on column core.tenant.default_language is
  'Tenant default language (issue #254): second in the resolution order after the user language.';
comment on column core.tenant.allowed_languages is
  'Optional restriction of the allowed languages (issue #254); NULL means every supported language.';
