-- Let the worker maintain the audit log's partitions (issue #357).
--
-- The daily audit.maintenance job (apps/worker, erp_worker.maintenance)
-- creates the coming months' partitions of audit.change_log and detaches
-- and drops expired ones. That is plain DDL from Python on a worker-role
-- connection now, not SQL maintenance functions: creating a partition
-- needs CREATE on the schema and ownership of the parent, detaching needs
-- ownership of the parent, and dropping one needs ownership of the
-- partition. So erp_worker owns audit.change_log and every partition that
-- exists now; partitions it creates later are its own. Last on purpose:
-- earlier migrations still alter and grant on the table as its creator.
--
-- The engine keeps SELECT + INSERT (and UPDATE of `diff`, 0058); its
-- append-only rule is the kernel's before-write hook on audit.change_log
-- (erp_core.kernel.audit).
--
-- Roll back by hand (needs a migration owner session): give the table and
-- every partition back to the migration owner, then
--   REVOKE CREATE ON SCHEMA audit FROM erp_worker;
set lock_timeout = '10s';

grant usage, create on schema audit to erp_worker;

do $$
declare
  part record;
begin
  execute 'alter table audit.change_log owner to erp_worker';
  for part in
    select c.relname
      from pg_inherits i
      join pg_class c on c.oid = i.inhrelid
     where i.inhparent = 'audit.change_log'::regclass
  loop
    execute format('alter table audit.%I owner to erp_worker', part.relname);
  end loop;
end $$;
