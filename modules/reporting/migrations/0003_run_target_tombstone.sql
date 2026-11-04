-- Report runs keep their history when a saved report is deleted
-- (issue #53 review): the ``report_id`` foreign key already nulls the
-- reference ``on delete set null``, but the original
-- ``ck_report_run_target`` only accepted exactly one live target, so
-- deleting a referenced report crashed on the CHECK instead of
-- tombstoning the row. A tombstoned run (neither pointer set) can never
-- re-run: the worker reads it as "no target" and marks it ``failed``.
--
-- The exactly-one-source rule still holds at creation time (enforced by
-- ``create_run``): a row may not name both a saved report and a query
-- report, and a row that names either must not carry an ad-hoc
-- definition alongside it.
--
-- Forward-only; all statements are idempotent.
set lock_timeout = '5s';

alter table reporting.report_run drop constraint if exists ck_report_run_target;

alter table reporting.report_run
  add constraint ck_report_run_target
  check (
    (report_id is not null and query_name is null and definition = '{}'::jsonb)
    or (report_id is null and query_name is not null and definition = '{}'::jsonb)
    or (report_id is null and query_name is null)
  );
