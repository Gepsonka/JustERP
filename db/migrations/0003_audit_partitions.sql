-- HAND-WRITTEN: partitions depend on the date, so no definition holds them.
--
-- The change log is partitioned by month (ARCHITECTURE.md §19). This makes this
-- month's partition and three ahead, plus the default one, so no insert ever
-- fails for want of a partition. From then on the worker's daily
-- `audit.maintenance` job makes and drops them.
SET LOCAL lock_timeout = '5s';

DO $$
DECLARE
  first_month CONSTANT timestamptz := date_trunc('month', now());
  month timestamptz;
BEGIN
  FOR month IN
    SELECT generate_series(first_month, first_month + interval '3 months', interval '1 month')
  LOOP
    EXECUTE format(
      'CREATE TABLE audit.%I PARTITION OF audit.change_log FOR VALUES FROM (%L) TO (%L)',
      'change_log_' || to_char(month, 'YYYY_MM'), month, month + interval '1 month');
  END LOOP;
END $$;

CREATE TABLE audit.change_log_default PARTITION OF audit.change_log DEFAULT;
