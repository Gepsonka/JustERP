-- Webhook subscription title (issue #55, follow-up to 0005).
--
-- Forward-only: 0005 created the table without the human-readable title
-- column (the metadata entity uses `title`, the standard `name` column
-- keeps the WH-##### series value). This migration adds it.
-- Re-runnable: only the missing column is added.

alter table core.webhook_subscription
  add column if not exists title text;

-- Backfill for rows created before this column existed, then tighten.
update core.webhook_subscription set title = name where title is null;
alter table core.webhook_subscription alter column title set not null;
