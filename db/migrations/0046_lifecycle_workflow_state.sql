-- 0046: let the lifecycle guard allow ``workflow_state`` (issue #44).
--
-- This file used to replace ``core.enforce_lifecycle_immutable`` so that a
-- workflow transition could move ``workflow_state`` alongside
-- ``docstatus``. The lifecycle rules are kernel write hooks in Python now
-- (``erp_core.kernel.document_guards``, issue #358), which allow
-- ``workflow_state`` wherever they allow ``docstatus``.
set lock_timeout = '5s';
