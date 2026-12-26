-- HAND-WRITTEN: the rows every installation starts with.
SET LOCAL lock_timeout = '5s';

-- The metadata version is one row, which the sync counts up.
INSERT INTO meta.metadata_version (id, version) VALUES (1, 0);

-- The queues whose tables 0002 made (erp_core.kernel.schema.queue.KERNEL_QUEUES).
INSERT INTO queue.queues (name) VALUES ('default'), ('long'), ('events'), ('webhooks');
