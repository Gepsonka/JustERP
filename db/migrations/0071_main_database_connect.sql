-- Only the application role connects to the main database (issue #362, ADR 0012).
--
-- The sign-in service logs in as `erp_auth` and must reach its identity
-- database (`<main>_identity`) and nothing else. Postgres grants CONNECT on
-- every new database to PUBLIC, so without this `erp_auth` (or any other
-- login on the instance) could still open a session here. The application
-- role owns this database and runs the migrations: it keeps CONNECT
-- explicitly, everything else needs a grant.
set lock_timeout = '5s';

do $$
begin
  execute format('revoke connect on database %I from public', current_database());
  execute format('grant connect on database %I to %I', current_database(), current_user);
end $$;
