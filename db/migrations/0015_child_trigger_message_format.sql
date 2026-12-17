-- Child lifecycle guard: orphan-row message format fix (issue #24).
--
-- This file used to replace `core.enforce_child_parent_lifecycle()`. The
-- child lifecycle rule is a kernel write hook in Python now
-- (`erp_core.kernel.document_guards`, issue #358), so nothing is left here.
set lock_timeout = '5s';
