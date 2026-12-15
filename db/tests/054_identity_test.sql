-- pgTAP: identity schema of the BetterAuth sidecar (issue #327, §15.1).
-- The sidecar role (erp_auth) owns the identity tables and nothing else;
-- the engine role cannot read them; deleting an identity user cascades
-- into the kernel; the privileged helpers read the sidecar's tables.
begin;
select plan(31);

-- Shape: the six BetterAuth tables, uuid ids, snake_case columns.
select tables_are('identity',
  array['user', 'session', 'account', 'verification', 'jwks', 'rate_limit'],
  'identity holds exactly the BetterAuth tables');
select col_type_is('identity', 'user', 'id', 'uuid', 'identity user ids are uuids');
select col_type_is('identity', 'session', 'user_id', 'uuid', 'session user ids are uuids');
select has_column('identity', 'user', 'last_sign_in_at', 'the directory reads the last sign-in');

-- The sidecar role: login, no RLS bypass, DML on identity, nothing in core.
select ok((select rolcanlogin from pg_roles where rolname = 'erp_auth'), 'erp_auth can log in');
select ok(not (select rolbypassrls from pg_roles where rolname = 'erp_auth'), 'erp_auth never bypasses RLS');
select table_privs_are('identity', 'user', 'erp_auth',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'erp_auth has DML on identity users');
select table_privs_are('identity', 'session', 'erp_auth',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'erp_auth has DML on sessions');
select table_privs_are('identity', 'jwks', 'erp_auth',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'erp_auth has DML on signing keys');
select is(has_table_privilege('erp_auth', 'core.user', 'SELECT'), false,
  'erp_auth cannot read core users');
select is(has_table_privilege('erp_auth', 'core.tenant', 'SELECT'), false,
  'erp_auth cannot read tenants');
select is(has_schema_privilege('erp_auth', 'meta', 'USAGE'), false,
  'erp_auth has no metadata schema access');

-- The engine (and the client roles) cannot read identity at all.
select is(has_schema_privilege('erp_engine', 'identity', 'USAGE'), false,
  'erp_engine has no identity schema usage');
select table_privs_are('identity', 'user', 'erp_engine', array[]::text[],
  'erp_engine has no grants on identity users');
select table_privs_are('identity', 'session', 'erp_engine', array[]::text[],
  'erp_engine has no grants on sessions');
select table_privs_are('identity', 'account', 'erp_engine', array[]::text[],
  'erp_engine has no grants on credentials');
select table_privs_are('identity', 'jwks', 'erp_engine', array[]::text[],
  'erp_engine has no grants on signing keys');
select table_privs_are('identity', 'user', 'erp_worker', array[]::text[],
  'erp_worker has no grants on identity users');
select ok(not has_table_privilege('public', 'identity.user',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no grants on identity users');

grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select throws_ok('select count(*) from identity."user"', '42501'::char(5), null::text,
  'the engine role is refused identity reads');
reset role;

-- RLS is forced, and only the sidecar role has a policy.
select ok((select relforcerowsecurity from pg_class where oid = 'identity.user'::regclass),
  'identity users have forced RLS');
select policies_are('identity', 'user', array['sidecar_only'], 'identity users: sidecar policy only');

-- The owner-only provisioning helper.
select is(has_function_privilege('erp_engine', 'identity.provision_user(uuid, text, boolean)', 'execute'),
  false, 'erp_engine cannot provision identity users');
select is(has_function_privilege('erp_auth', 'identity.provision_user(uuid, text, boolean)', 'execute'),
  false, 'erp_auth provisions through BetterAuth, not the helper');
select is(identity.provision_user('cccccccc-0000-0000-0000-00000000000c', 'Ada@Example.com'),
  'cccccccc-0000-0000-0000-00000000000c'::uuid, 'provision_user returns the id');
select is((select email from identity."user" where id = 'cccccccc-0000-0000-0000-00000000000c'),
  'ada@example.com', 'provisioned emails are lowercased');

-- Kernel rows hang off identity users and cascade with them.
insert into core.tenant (id, name, slug) values ('dddddddd-0000-0000-0000-00000000000d', 'Initech', 'initech');
insert into core."user" (id, active_tenant_id) values
  ('cccccccc-0000-0000-0000-00000000000c', 'dddddddd-0000-0000-0000-00000000000d');
insert into identity.session (id, expires_at, token, updated_at, ip_address, user_agent, user_id) values
  ('eeeeeeee-0000-0000-0000-00000000000e', now() + interval '1 day', 'tok-1', now(), '203.0.113.7',
   'pgTAP', 'cccccccc-0000-0000-0000-00000000000c'),
  ('eeeeeeee-0000-0000-0000-00000000000f', now() - interval '1 day', 'tok-2', now(), null,
   null, 'cccccccc-0000-0000-0000-00000000000c');
select is((select count(*)::int from core.list_user_sessions('cccccccc-0000-0000-0000-00000000000c')), 1,
  'list_user_sessions lists only unexpired sessions');
select is((select ip from core.list_user_sessions('cccccccc-0000-0000-0000-00000000000c')), '203.0.113.7',
  'list_user_sessions returns the client address');
select is(core.revoke_user_sessions('cccccccc-0000-0000-0000-00000000000c'), 2,
  'revoke_user_sessions deletes every session of the user');
select is(core.find_auth_user_id_by_email('ADA@example.com'),
  'cccccccc-0000-0000-0000-00000000000c'::uuid, 'find_auth_user_id_by_email matches case-insensitively');
delete from identity."user" where id = 'cccccccc-0000-0000-0000-00000000000c';
select is((select count(*)::int from core."user" where id = 'cccccccc-0000-0000-0000-00000000000c'), 0,
  'deleting an identity user cascades into core.user');

select * from finish();
rollback;
