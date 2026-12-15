-- Tenant default language is optional (issue #254, follow-up to 0049).
--
-- Resolution order is user language, tenant default, Accept-Language,
-- then English. A NOT NULL 'en' default would shadow Accept-Language
-- forever, so NULL means "no tenant opinion" and the request language
-- applies; an admin choice (including an explicit 'en') wins over it.
-- Rows written by 0049 keep their 'en' value: it renders identically
-- (English via the per-key fallback) until an admin changes it.
set lock_timeout = '5s';

alter table core.tenant alter column default_language drop not null;
alter table core.tenant alter column default_language drop default;

comment on column core.tenant.default_language is
  'Tenant default language (issue #254), or NULL for no tenant opinion: resolution falls through to Accept-Language, then English.';
