-- HAND-WRITTEN: what the table definitions cannot express, needed before them.
--
-- Every table comes from `erp db revision core` (0002, ADR 0013). This file
-- makes the schemas, the one extension and the one function those tables use.
SET LOCAL lock_timeout = '5s';

CREATE SCHEMA core;
CREATE SCHEMA meta;
CREATE SCHEMA events;
CREATE SCHEMA queue;
CREATE SCHEMA audit;

-- Issue #363 removes the extension and its schema.
CREATE SCHEMA extensions;
CREATE EXTENSION pgcrypto WITH SCHEMA extensions;

-- The default of every `id`: a time-ordered UUID (ADR 0005). Issue #363 moves
-- it to Python. The same text is `UUID_V7_SQL` in erp_core.kernel.schema.base;
-- `erp db check` compares the two.
CREATE FUNCTION core.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$
  select encode(
    set_bit(set_bit(
      overlay(uuid_send(gen_random_uuid())
        placing substring(
          int8send(floor(extract(epoch from clock_timestamp()) * 1000)::bigint) from 3)
        from 1 for 6),
      52, 1), 53, 1),
    'hex')::uuid
$$;
