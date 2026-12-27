-- notifications: copies of records
--
-- Generated from modules/notifications/metadata by `erp db revision notifications`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE notifications.notification ADD COLUMN records TEXT[] DEFAULT ARRAY[]::TEXT[] NOT NULL;

ALTER TABLE notifications.notification ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE notifications.notification_email ADD COLUMN records TEXT[] DEFAULT ARRAY[]::TEXT[] NOT NULL;

ALTER TABLE notifications.notification_email ADD COLUMN emptied_at TIMESTAMP WITH TIME ZONE;
