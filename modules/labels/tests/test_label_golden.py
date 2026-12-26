"""Golden files: the layout and the ZPL of every shipped template and size.

A change here means that labels in use print differently. After a wanted
change write them again and look at the difference::

    LABELS_UPDATE_GOLDEN=1 uv run pytest modules/labels/tests/test_label_golden.py
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from erp_labels.layout import DOTS_PER_MM, Label, Rect, layout_label
from erp_labels.model import Stock, parse_stock, size_key
from erp_labels.shipped import shipped_templates
from erp_labels.store import COMMON_STOCK
from erp_labels.zpl import render_zpl
from labels_helpers import read_zpl, scan

GOLDEN = Path(__file__).parent / "golden"
VALUES = {
    "item_name": "Hatlapfejű csavar, horganyzott M8x40 mm",
    "item_code": "CSAV-M8X40",
    "code_text": "CSAV-M8X40",
    "uom": "db",
    "warehouse": "Ide: Központi raktár",
    "entry": "STE-00042",
}
TEMPLATES = sorted(shipped_templates())


def stocks() -> Iterator[tuple[str, Stock]]:
    for size in COMMON_STOCK:
        measures = {k: v for k, v in size.items() if k in Stock.model_fields}
        yield str(size["seed_key"]), parse_stock(measures)


ROLLS = [(key, paper) for key, paper in stocks() if paper.kind == "roll"]


def describe(label: Label) -> Iterator[str]:
    """The layout as text a person can compare: millimetres, two decimals."""
    for group in label.groups:
        bars = [item for item in group if isinstance(item, Rect) and item.bar]
        if bars:
            narrow = min(bar.width for bar in bars)
            left, top = min(b.x for b in bars), min(b.y for b in bars)
            right, bottom = max(b.x + b.width for b in bars), max(b.y + b.height for b in bars)
            yield (
                f"  code {len(bars)} marks, module {narrow:.3f},"
                f" at {left:.2f} {top:.2f} to {right:.2f} {bottom:.2f}"
            )
        for item in group:
            if isinstance(item, Rect):
                if not item.bar:
                    yield f"  rect {item.x:.2f} {item.y:.2f} {item.width:.2f} {item.height:.2f}"
            else:
                weight = " bold" if item.bold else ""
                yield (
                    f"  text {item.x:.2f} {item.baseline:.2f} {item.size:g} pt{weight}: {item.text}"
                )
    for issue in label.issues:
        yield f"  {issue.level} {issue.code} {issue.element}"


def compare(name: str, text: str) -> None:
    path = GOLDEN / name
    if os.environ.get("LABELS_UPDATE_GOLDEN"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("key", TEMPLATES)
def test_layout(key: str) -> None:
    out = []
    for name, paper in stocks():
        out.append(f"{name} ({size_key(*paper.canvas)})")
        out.extend(describe(layout_label(shipped_templates()[key].definition, paper, VALUES)))
    compare(f"{key}.layout.txt", "\n".join(out) + "\n")


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize(("name", "paper"), ROLLS, ids=[name for name, _ in ROLLS])
@pytest.mark.parametrize("key", TEMPLATES)
def test_zpl(key: str, name: str, paper: Stock, dpi: int) -> None:
    label = layout_label(
        shipped_templates()[key].definition, paper, VALUES, dots_per_mm=DOTS_PER_MM[dpi]
    )
    data = render_zpl([(label, 1)], paper, dpi)
    compare(f"{key}.{name}.{dpi}.zpl", data.decode("ascii"))
    # Shipped labels are useful as they are: the code scans on every size.
    [(printed, _)] = read_zpl(data)
    assert [text for _, text in scan(printed)] == ["CSAV-M8X40"]
