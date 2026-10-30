"""Compiled and patchable metadata layers (``ARCHITECTURE.md`` §7, §8, §10).

Submodules:

- :mod:`erp_core.metadata.patches`: the pure entity/view patch engine used
  for module patches (§10.1, §10.2) and tenant ``view_patch`` customizations
  (§8). It applies patches to plain ``dict`` structures loaded from YAML and
  never touches the database.
"""
