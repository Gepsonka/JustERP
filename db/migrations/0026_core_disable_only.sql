-- Core cannot be disabled, only removed with its tenant (issue #83).
--
-- This file used to narrow the ``meta.prevent_core_disable`` trigger of
-- 0025 to updates. The rule is a kernel write hook in Python now
-- (``erp_core.kernel.access_guards``, issue #360); see 0025.
set lock_timeout = '5s';
