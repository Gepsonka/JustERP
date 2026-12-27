-- notifications: link page
--
-- Generated from modules/notifications/metadata by `erp db revision notifications`
-- (ADR 0013). Review it before you commit it; once applied it is
-- checksummed and never edited.

SET LOCAL lock_timeout = '5s';

ALTER TABLE notifications.notification ADD COLUMN link_page TEXT;
