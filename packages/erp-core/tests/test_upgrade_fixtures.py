"""Upgrade fixture coverage (issue #42, pure, no DB).

The upgrade suite must cover every kind the registry knows: a new
``CUSTOMIZATION_KINDS`` entry fails this test until
``upgrade_fixtures`` grows a builder for it.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import upgrade_fixtures as uf
from erp_core.metadata.customizations import CUSTOMIZATION_KINDS, validate_customization_payload


def test_fixture_covers_every_registry_kind() -> None:
    rows = uf.upgrade_customizations_for(
        "m.Widget",
        form_key="m.Widget.form",
        list_key="m.Widget.list",
        kanban_key="m.Widget.kanban",
    )
    uf.assert_covers_registry([kind for kind, _, _ in rows])


def test_every_fixture_payload_validates() -> None:
    for kind in CUSTOMIZATION_KINDS:
        payload = uf.upgrade_payload_for_kind(kind, "m.Widget")
        assert validate_customization_payload(kind, payload, source=f"upgrade-fixture ({kind})")
