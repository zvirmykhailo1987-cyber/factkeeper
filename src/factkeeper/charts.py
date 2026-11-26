# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Charts as SVG drawn on the server (the console runs no script). Every chart has an axis, a unit and a text label."""

from __future__ import annotations

from datetime import date
from typing import Any

from markupsafe import Markup, escape


def percent(x: float) -> str:
    """Whole percent, except that 99.6% is not all and 0.4% is not nothing."""
    return f"{x * 100:.1f}%" if 0 < x < 1 and round(x * 100) in (0, 100) else f"{x * 100:.0f}%"


def _nice(top: float) -> int:
    for step in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000):
        if top <= step * 5:
            return step
    return 10_000


def bars(rows: list[tuple[str, int, str]], unit: str, title: str, width: int = 560, label_w: int = 190) -> Markup:
    """Horizontal bars: [(label, value, css class)]."""
    top = max((n for _, n, _ in rows), default=0)
    step = _nice(max(top, 1))
    hi = max(step * 2, (top + step - 1) // step * step)
    rh, bw = 34, width - label_w - 40
    h = 12 + len(rows) * rh + 34
    out = [f'<svg class="chart" viewBox="0 0 {width} {h}" role="img" aria-label="{escape(title)}">']
    base = 8 + len(rows) * rh
    for tick in range(0, hi + 1, step):
        x = label_w + bw * tick / hi
        out.append(
            f'<line class="grid" x1="{x:.1f}" y1="4" x2="{x:.1f}" y2="{base}"/><text x="{x:.1f}" y="{base + 16}" text-anchor="middle">{tick}</text>'
        )
    out.append(f'<line class="axis" x1="{label_w}" y1="4" x2="{label_w}" y2="{base}"/>')
    for i, (label, n, cls) in enumerate(rows):
        y = 8 + i * rh
        out.append(f'<text class="lbl" x="{label_w - 10}" y="{y + 18}" text-anchor="end">{escape(label)}</text>')
        out.append(
            f'<rect class="{escape(cls)}" x="{label_w}" y="{y + 4}" width="{max(bw * n / hi, 1.5 if n else 0):.1f}" height="20" rx="3"><title>{escape(label)}: {n} {escape(unit)}</title></rect>'
        )
        out.append(f'<text class="val" x="{label_w + bw * n / hi + 7:.1f}" y="{y + 18}">{n}</text>')
    out.append(f'<text class="unit" x="{label_w + bw}" y="{base + 32}" text-anchor="end">{escape(unit)}</text></svg>')
    return Markup("".join(out))  # noqa: S704 # nosec B704


def columns(rows: list[tuple[str, int, str]], unit: str, title: str, width: int = 560, height: int = 236) -> Markup:
    """Vertical columns: [(short label, value, tooltip)]."""
    top = max((n for _, n, _ in rows), default=0)
    step = _nice(max(top, 1))
    hi = max(step * 2, (top + step - 1) // step * step)
    pl, pr, pt, pb = 34, 6, 22, 40
    ph, slot = height - pt - pb, (width - pl - pr) / max(len(rows), 1)
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">']
    for tick in range(0, hi + 1, step):
        y = pt + ph - ph * tick / hi
        out.append(
            f'<line class="grid" x1="{pl}" y1="{y:.1f}" x2="{width - pr}" y2="{y:.1f}"/><text x="{pl - 7}" y="{y + 4:.1f}" text-anchor="end">{tick}</text>'
        )
    for i, (label, n, tip) in enumerate(rows):
        w = min(slot * 0.62, 46)
        x = pl + slot * i + (slot - w) / 2
        bh = ph * n / hi
        out.append(
            f'<rect class="tool" x="{x:.1f}" y="{pt + ph - bh:.1f}" width="{w:.1f}" height="{bh:.1f}" rx="2.5"><title>{escape(tip)}</title></rect>'
        )
        out.append(f'<text x="{x + w / 2:.1f}" y="{pt + ph + 17}" text-anchor="middle">{escape(label)}</text>')
    out.append(
        f'<line class="axis" x1="{pl}" y1="{pt + ph}" x2="{width - pr}" y2="{pt + ph}"/><text class="unit" x="{pl - 24}" y="11">{escape(unit)}</text></svg>'
    )
    return Markup("".join(out))  # noqa: S704 # nosec B704


def intervals(rows: list[dict[str, Any]], title: str, width: int = 560, label_w: int = 178) -> Markup:
    """Precision or recall with 95% intervals: rows of {label, value, ci, n, cls}. A missing value says so."""
    rh, bw = 30, width - label_w - 140
    base = 8 + len(rows) * rh
    out = [f'<svg class="chart" viewBox="0 0 {width} {base + 36}" role="img" aria-label="{escape(title)}">']
    for i in range(5):
        x = label_w + bw * i / 4
        out.append(
            f'<line class="grid" x1="{x:.1f}" y1="4" x2="{x:.1f}" y2="{base}"/><text x="{x:.1f}" y="{base + 16}" text-anchor="middle">{i * 25}%</text>'
        )
    out.append(f'<line class="axis" x1="{label_w}" y1="4" x2="{label_w}" y2="{base}"/>')
    for i, r in enumerate(rows):
        y = 8 + i * rh + rh / 2
        out.append(f'<text class="lbl" x="{label_w - 10}" y="{y + 4}" text-anchor="end">{escape(r["label"])}</text>')
        if r["value"] is None:
            out.append(f'<text x="{label_w + 8}" y="{y + 4}">no case</text>')
            continue
        x = label_w + bw * r["value"]
        lo, hi = r["ci"] or (r["value"], r["value"])
        out.append(
            f'<line class="whisk {escape(r["cls"])}" x1="{label_w + bw * lo:.1f}" y1="{y}" x2="{label_w + bw * hi:.1f}" y2="{y}"/>'
        )
        out.append(
            f'<circle class="dot {escape(r["cls"])}" cx="{x:.1f}" cy="{y}" r="5"><title>{escape(r["label"])}: {r["value"] * 100:.1f}% ({escape(r["n"])})</title></circle>'
        )
        out.append(
            f'<text class="val" x="{label_w + bw + 12}" y="{y + 4}">{percent(r["value"])} <tspan class="soft">{escape(r["n"])}</tspan></text>'
        )
    out.append("</svg>")
    return Markup("".join(out))  # noqa: S704 # nosec B704


def timeline(points: list[dict[str, Any]], title: str, width: int = 720) -> Markup:
    """The values of one fact over time: {when, value, kind, state} with state now, earlier or offer."""
    dated = sorted((p for p in points if p["when"]), key=lambda p: p["when"])
    if not dated:
        return Markup("")
    lo, hi = dated[0]["when"], dated[-1]["when"]
    span = max((hi - lo).days, 1)
    pl, pr, row = 14, 14, 26
    lanes: list[float] = []
    items = []
    for p in dated:
        x = pl + (width - pl - pr) * ((p["when"] - lo).days / span if hi > lo else 0.5)
        text = str(p["value"])[:34]
        need = 12 + 7.0 * len(text)
        left = x + need > width - pr
        a, b = (x - need, x + 8) if left else (x - 8, x + need)
        lane = next((i for i, end in enumerate(lanes) if a > end + 6), None)
        if lane is None:
            lane = len(lanes)
            lanes.append(0.0)
        lanes[lane] = b
        items.append((x, lane, left, text, p))
    h = 18 + row * len(lanes) + 34
    base = h - 30
    out = [
        f'<svg class="chart tl" viewBox="0 0 {width} {h}" role="img" aria-label="{escape(title)}"><line class="axis" x1="{pl}" y1="{base}" x2="{width - pr}" y2="{base}"/>'
    ]
    for x, lane, left, text, p in items:
        y = base - 16 - lane * row
        out.append(
            f'<line class="stem {p["state"]}" x1="{x:.1f}" y1="{y}" x2="{x:.1f}" y2="{base}"/><circle class="pt {p["state"]}" cx="{x:.1f}" cy="{y}" r="5"><title>{escape(p["kind"])} {p["when"].isoformat()}: {escape(p["value"])}</title></circle>'
        )
        out.append(
            f'<text class="tv {p["state"]}" x="{x + (-11 if left else 11):.1f}" y="{y + 4}" text-anchor="{"end" if left else "start"}">{escape(text)}</text>'
        )
    for d, anchor, x2 in ((lo, "start", pl), (hi, "end", width - pr)) if hi > lo else ((lo, "middle", width / 2),):
        out.append(f'<text x="{x2}" y="{base + 20}" text-anchor="{anchor}">{_day(d)}</text>')
    out.append("</svg>")
    return Markup("".join(out))  # noqa: S704 # nosec B704


def _day(d: date) -> str:
    return f"{d.day} {d:%b %Y}"
