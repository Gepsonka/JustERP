-- Core is always enabled (issue #83, ARCHITECTURE.md §9.7).
--
-- This file used to add ``meta.prevent_core_disable``, a trigger that kept
-- a tenant's ``core`` row in ``meta.tenant_module`` enabled. ``core`` is the
-- kernel now, never a module row (issue #218), and the backstop is a kernel
-- write hook in Python (``erp_core.kernel.access_guards``, issue #360):
-- no ``meta.tenant_module`` row may name ``core``.
set lock_timeout = '5s';
