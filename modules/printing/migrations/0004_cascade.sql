-- Slice 1 follow-up: version/batch rows cascade with their format.
--
-- Test and admin teardowns delete formats; history rows must go with them
-- (versions are immutable snapshots of that format, batches pin it).
-- Forward-only; idempotent.
set lock_timeout = '5s';

do $$
begin
  if exists (
    select 1 from pg_constraint where conname = 'fk_print_format_version_format_id'
  ) then
    alter table printing.print_format_version
      drop constraint fk_print_format_version_format_id;
  end if;
  alter table printing.print_format_version
    add constraint fk_print_format_version_format_id
    foreign key (tenant_id, format_id) references printing.print_format (tenant_id, id)
    on delete cascade;

  if exists (
    select 1 from pg_constraint where conname = 'fk_print_batch_format_id'
  ) then
    alter table printing.print_batch
      drop constraint fk_print_batch_format_id;
  end if;
  alter table printing.print_batch
    add constraint fk_print_batch_format_id
    foreign key (tenant_id, format_id) references printing.print_format (tenant_id, id)
    on delete cascade;
end $$;
