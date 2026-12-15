-- pgTAP: migration 0027 adds the ERPNext right columns to meta.permission.
begin;
select plan(9);

select has_table('meta', 'permission', 'meta.permission still exists');
select has_column('meta', 'permission', 'can_amend', 'permission has can_amend');
select has_column('meta', 'permission', 'can_email', 'permission has can_email');
select has_column('meta', 'permission', 'can_report', 'permission has can_report');
select has_column('meta', 'permission', 'can_import', 'permission has can_import');
select has_column('meta', 'permission', 'can_share', 'permission has can_share');
select has_column(
  'meta', 'permission', 'can_set_user_permissions',
  'permission has can_set_user_permissions'
);
select col_not_null(
  'meta', 'permission', 'can_share', 'can_share is not nullable'
);
select results_eq(
  $$ select count(*)::int from meta.permission
     where can_amend or can_email or can_report
       or can_import or can_share or can_set_user_permissions $$,
  array[0],
  'no existing grant gains a new right from the migration'
);

select * from finish();
rollback;
