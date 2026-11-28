-- Tax Settings: store "no explicit provider choice" (issue #64).
--
-- Before this migration the auto-created singleton row was born with
-- provider = 'simple', which became indistinguishable from a person
-- explicitly saving "simple". That froze country-pack suggestions after
-- the first Tax Settings read. New rows now store an empty provider;
-- an explicit save stores the selected code. Existing rows that were
-- never modified after creation are treated as implicit.
set lock_timeout = '5s';

alter table core.tax_settings
  alter column provider set default '';

update core.tax_settings
  set provider = ''
  where provider = 'simple'
    and created_at = modified_at;

-- Manual rollback:
-- alter table core.tax_settings alter column provider set default 'simple';
