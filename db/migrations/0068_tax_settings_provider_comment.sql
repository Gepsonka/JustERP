-- Document the one-way heuristic in 0067 (issue #64).
--
-- An existing Tax Settings row whose provider is `simple` and whose
-- created_at equals modified_at cannot be distinguished from the lazy
-- auto-created row. The 0067 back-fill treats it as "no explicit choice".
-- This is accepted, tested in pgTAP 052 and called out in the upgrade
-- notes; a future schema could store an explicit-choice marker.
comment on column core.tax_settings.provider is
  'Empty means no explicit choice; country packs may suggest a provider. '
  'The 0067 back-fill treats an untouched simple row as implicit; an '
  'explicit first save of simple with no later edit cannot be distinguished.';
