-- pgTAP: CRM module tables (issue #47, ARCHITECTURE.md §6.4, §22).
--
-- Customer, Contact, Address, Lead, Opportunity: no RLS, tenant
-- isolation holds through the engine, client roles
-- hold no grants on business tables, the documented uniqueness rules
-- hold (one primary contact per customer; customer e-mail unique per
-- tenant), and the enum/range checks reject bad values.
begin;
select plan(21);

select has_schema('crm', 'crm schema exists');
select has_table('crm', 'customer', 'customer table exists');
select has_table('crm', 'contact', 'contact table exists');
select has_table('crm', 'address', 'address table exists');
select has_table('crm', 'lead', 'lead table exists');
select has_table('crm', 'opportunity', 'opportunity table exists');


select ok(not has_table_privilege('public', 'crm.customer',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on crm.customer');
select ok(not has_table_privilege('public', 'crm.opportunity',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on crm.opportunity');

-- One primary contact per customer (partial unique index).
select has_index('crm', 'contact', 'uq_contact_primary_per_customer',
  'primary-contact uniqueness index exists');

-- Customer e-mail stays unique per tenant (soft-deleted and NULL mails exempt).
select has_index('crm', 'customer', 'uq_customer_tenant_id_email',
  'customer e-mail uniqueness index exists');

-- Every tenant insert defaults through the engine role; cross-tenant
-- reads are the engine's concern (scoped by tenant_id in Python).
select lives_ok(
  $$insert into crm.customer (id, tenant_id, name, customer_name, owner_id, created_by, modified_by)
     values ('22222222-2222-2222-2222-222222222222',
             '11111111-1111-1111-1111-111111111111', 'CUST-00001', 'Tap Co',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'customer insert lives with engine defaults (status Lead, kind Company)');

select is(
  (select status from crm.customer where tenant_id = '11111111-1111-1111-1111-111111111111'
    and name = 'CUST-00001'),
  'Lead', 'status defaults to Lead');

select throws_ok(
  $$insert into crm.customer (tenant_id, name, customer_name, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'CUST-00002', 'Bad Co', 'Zombie',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'bad customer status rejected by the check');

select throws_ok(
  $$insert into crm.lead (tenant_id, name, lead_name, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'LEAD-00001', 'Tap Lead', 'Won',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'bad lead status rejected by the check');

select throws_ok(
  $$insert into crm.opportunity (tenant_id, name, opportunity_name, customer, probability,
                                 owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'OPP-00001', 'Tap Deal',
             '22222222-2222-2222-2222-222222222222', 150,
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'out-of-range probability rejected by the check');

select throws_ok(
  $$insert into crm.address (tenant_id, name, kind, address_line1,
                             owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'ADDR-00001', 'Billing', '1 Tap Street',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'address without a customer or contact rejected by the check');

select lives_ok(
  $$insert into crm.contact (tenant_id, name, contact_name, customer, is_primary,
                             owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'CONT-00001', 'Tap One',
             '22222222-2222-2222-2222-222222222222', true,
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'first primary contact lives');

select throws_ok(
  $$insert into crm.contact (tenant_id, name, contact_name, customer, is_primary,
                             owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'CONT-00002', 'Tap Two',
             '22222222-2222-2222-2222-222222222222', true,
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23505'::char(5), null::text, 'second primary contact for the same customer rejected');

-- Links are composite foreign keys (#365): never into another tenant, and
-- a linked record cannot be deleted.
select throws_ok(
  $$insert into crm.contact (tenant_id, name, contact_name, customer)
     values ('33333333-3333-3333-3333-333333333333', 'CONT-00003', 'Tap Three',
             '22222222-2222-2222-2222-222222222222')$$,
  '23503'::char(5), null::text, 'a contact cannot link to another tenant''s customer');
select throws_ok(
  $$delete from crm.customer where id = '22222222-2222-2222-2222-222222222222'$$,
  '23503'::char(5), null::text, 'a customer with contacts cannot be deleted');

-- Every CRM row carries its tenant (isolation is the engine's job, #343).
select col_not_null('crm', 'customer', 'tenant_id', 'every customer row carries its tenant');

select * from finish();
rollback;
