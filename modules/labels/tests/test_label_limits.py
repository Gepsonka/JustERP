"""What one print may cost: time, size, and threads that nobody waits for."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from erp_labels.jobs import render
from erp_labels.layout import DOTS_PER_MM, layout_label
from erp_labels.limits import Budget, TooHeavyError
from erp_labels.model import Definition
from erp_labels.pdf import render_pdf
from erp_labels.service import in_thread
from labels_helpers import definition, stock

CODE = {"type": "barcode", "symbology": "qr", "value": "doc.x", "width": 300, "height": 300}
#: Sixty codes that fill a poster: each row is half a gigadot in ZPL.
POSTER = definition(*({**CODE, "id": f"q{i}"} for i in range(60)))
SMALL = definition({**CODE, "id": "q", "width": 20, "height": 20})


def make(
    template: Definition, output: str, *, rows: int, seconds: float = 60, side: int = 300
) -> bytes:
    dpi = 300 if output == "zpl" else None
    values = [
        ({element.id: f"{element.id} {row} " * 9 for element in template.elements}, 1)
        for row in range(rows)
    ]
    return render(
        template,
        stock(side, side),
        values,
        output=output,
        dpi=dpi,
        start=1,
        title="x",
        budget=Budget(seconds=seconds, dots_per_mm=DOTS_PER_MM[dpi] if dpi else None),
    )


def test_ordinary_print_of_500_labels_is_allowed() -> None:
    for output in ("zpl", "pdf"):
        assert make(SMALL, output, rows=500, side=30)


def test_huge_bitmaps_are_refused() -> None:
    with pytest.raises(TooHeavyError):
        make(POSTER, "zpl", rows=5)


def test_too_many_marks_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("erp_labels.limits._MAX_MARKS", 20_000)
    with pytest.raises(TooHeavyError):
        make(POSTER, "pdf", rows=2)


def test_long_values_and_large_text_count_too(monkeypatch: pytest.MonkeyPatch) -> None:
    template = definition(
        {"id": "t", "type": "field", "value": "doc.x", "width": 100, "height": 50, "font_size": 60}
    )
    label = layout_label(template, stock(100, 50), {"t": "Csavar"})
    Budget(seconds=60, dots_per_mm=8.0).add(label, {"t": "Csavar"})
    with monkeypatch.context() as patched:
        patched.setattr("erp_labels.limits._MAX_MARKS", 1000)
        Budget(seconds=60, dots_per_mm=None).add(label, {"t": "x" * 900})
        with pytest.raises(TooHeavyError):
            Budget(seconds=60, dots_per_mm=None).add(label, {"t": "x" * 1001})
    # About 70 x 25 mm of letters are more than 50 000 dots.
    monkeypatch.setattr("erp_labels.limits._MAX_DOTS", 50_000)
    with pytest.raises(TooHeavyError):
        Budget(seconds=60, dots_per_mm=8.0).add(label, {})


@pytest.mark.parametrize("output", ["zpl", "pdf"])
def test_file_size_is_limited(output: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("erp_labels.limits.MAX_BYTES", 5_000)
    with pytest.raises(TooHeavyError):
        make(SMALL, output, rows=50, side=30)


@pytest.mark.parametrize("output", ["zpl", "pdf"])
def test_writing_the_file_stops_when_time_is_up(
    output: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The layout may pass and the drawing still take too long."""
    monkeypatch.setattr(Budget, "add", lambda *_: None)
    with pytest.raises(TooHeavyError):
        make(SMALL, output, rows=2, seconds=-1, side=30)


def test_pdf_is_checked_after_every_label() -> None:
    sizes: list[int] = []
    paper = stock(30, 30)
    labels = [(layout_label(SMALL, paper, {"q": f"I-{row}"}), 1) for row in range(3)]
    data = render_pdf(labels, paper, title="x", check=sizes.append)
    assert sizes == [0, 0, 0, len(data)]


def test_layout_stops_when_time_is_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("erp_labels.jobs.render_pdf", lambda *_, **__: b"")
    with pytest.raises(TooHeavyError):
        make(SMALL, "pdf", rows=1, seconds=-1, side=30)


async def test_cancelled_work_has_ended_before_the_caller_goes_on() -> None:
    budget = Budget(seconds=20, dots_per_mm=None)
    started, ended = threading.Event(), threading.Event()

    def work() -> None:
        started.set()
        try:
            while True:
                time.sleep(0.02)
                budget.check()
        finally:
            ended.set()

    task = asyncio.create_task(in_thread(work, budget))
    await asyncio.to_thread(started.wait, 5)
    cancelled = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - cancelled < 5  # told to stop, not out of time
    assert ended.is_set()
