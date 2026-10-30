-- Upgrade core.company to the platform entity standards (policy, grants, deleted_at, audit trigger).
select core.apply_entity_standards('core', 'company', false);
