-- pgTAP platform tests: run with `supabase test db` (Phase 0 suite grows here).
begin;
select plan(2);
select has_table('core', 'company', 'core.company exists');
select has_table('events', 'outbox', 'events.outbox exists');
select * from finish();
rollback;
