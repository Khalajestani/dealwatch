"""The two drawings, as inline SVG without a JS library. Colours and type come from style.css, so both themes work."""

from __future__ import annotations

from datetime import datetime
from html import escape

from markupsafe import Markup

DOTS_UP_TO = 24  # checks; with more, only the latest price gets a dot


def price_chart(points: list[tuple[datetime, float]], usual: float | None, show) -> Markup:
    """The best price per check over time, against the usual price. `show` writes a price."""
    width, height, left, right, top, bottom = 350, 150, 4, 74, 22, 24
    values = [v for _, v in points] + ([usual] if usual else [])
    low, high = min(values) * 0.92, max(values) * 1.04
    first, last = points[0][0], points[-1][0]
    span = (last - first).total_seconds()
    end = width - right

    def x(at: datetime) -> float:
        room = end - left - 12
        return round(left + 6 + ((at - first).total_seconds() / span * room if span else room / 2), 1)

    def y(value: float) -> float:
        return round(top + (high - value) / (high - low) * (height - top - bottom), 1)

    now = points[-1][1]
    parts = []
    if usual:
        parts.append(f'<line class="usual" x1="{left}" x2="{end}" y1="{y(usual)}" y2="{y(usual)}"/>')
        if abs(y(now) - y(usual)) >= 16:  # else the two labels would touch
            parts.append(f'<text x="{end + 8}" y="{y(usual) + 4}">usual {escape(show(usual))}</text>')
    path = "".join(f"{'L' if i else 'M'}{x(at)},{y(value)}" for i, (at, value) in enumerate(points))
    parts.append(f'<path d="{path}"/>')
    for i, (at, value) in enumerate(points, start=1):
        if i == len(points) or len(points) <= DOTS_UP_TO:
            size = 5 if i == len(points) else 3.5
            tip = escape(f"{at:%d/%m/%Y}: {show(value)}")
            parts.append(f'<circle cx="{x(at)}" cy="{y(value)}" r="{size}"><title>{tip}</title></circle>')
    parts.append(f'<text class="now" x="{end + 8}" y="{y(now) + 4}">{escape(show(now))}</text>')
    parts.append(f'<text x="{left}" y="{height - 5}">{first:%d/%m}</text>')
    if span:
        parts.append(f'<text x="{end}" y="{height - 5}" text-anchor="end">{last:%d/%m}</text>')
    label = f"Best price per check, now {show(now)}" + (f", usually {show(usual)}" if usual else "")
    return _svg("chart", width, height, label, parts)


def token_bars(rows: list[tuple[datetime, int]]) -> Markup:
    """What each of the latest checks used, in thousands of tokens."""
    width, height, room = 330, 96, 330 / max(len(rows), 5)
    most = max(tokens for _, tokens in rows)
    parts, words = [], []
    for i, (at, tokens) in enumerate(rows):
        tall, middle, text = round(tokens / most * 54, 1), i * room + room / 2, f"{round(tokens / 1000)}k"
        parts.append(f'<rect x="{i * room + 7:.1f}" y="{74 - tall:.1f}" width="{room - 14:.1f}" height="{tall}"/>')
        parts.append(f'<text x="{middle:.1f}" y="{68 - tall:.1f}" text-anchor="middle">{text}</text>')
        parts.append(f'<text x="{middle:.1f}" y="91" text-anchor="middle">{at:%d/%m}</text>')
        words.append(f"{at:%d/%m} {text}")
    return _svg("bars", width, height, "Tokens per check: " + ", ".join(words), parts)


def _svg(name: str, width: int, height: int, label: str, parts: list[str]) -> Markup:
    return Markup(
        f'<svg class="{name}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">'
        + "".join(parts)
        + "</svg>"
    )
