create schema if not exists extensions;
create schema if not exists pgmq;
create schema if not exists auth;
create table if not exists auth.users (
  id uuid primary key,
  email text,
  encrypted_password text
);
