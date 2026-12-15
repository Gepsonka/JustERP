-- pgTAP platform tests: run with `erp db test` (Phase 0 suite grows here).
begin;
select plan(2);
select has_table('core', 'company', 'core.company exists');
select has_table('events', 'outbox', 'events.outbox exists');
select * from finish();
rollback;
