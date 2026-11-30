"""Small charts for the web view, drawn as inline SVG on the server. The pages
run no scripts, so every mark carries its value as a title and the same numbers
are always in a table beside it. Colours come from classes in the stylesheet."""

from __future__ import annotations

import math

from markupsafe import Markup, escape


def compact(value) -> str:
    """A money amount short enough for an axis: 1.2M, 340K."""
    x = float(value)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= size:
            text = f"{x / size:.1f}".removesuffix(".0")
            return f"{text}{unit}"
    return f"{x:.0f}"


def _full(value) -> str:
    return f"{int(float(value)):,}"


def _step(top: float, about: int = 5) -> float:
    """A round interval that puts about `about` ticks below `top`."""
    raw = top / about
    power = 10 ** math.floor(math.log10(raw))
    return next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)


def meter(used: float | None, state: str) -> Markup:
    """How much of a limit is used. The tick is the limit when it is passed."""
    if used is None:
        return Markup("")
    width, height = 140, 10
    scale = max(1.0, used)
    filled = max(2.0, width * used / scale) if used > 0 else 0.0
    tick = ""
    if used > 1:
        x = width / scale
        tick = f'<rect class="tick" x="{x - 1:.1f}" y="0" width="2" height="{height}"/>'
    return Markup(
        f'<svg class="meter" viewBox="0 0 {width} {height}" width="{width}" height="{height}"'
        f' role="img" aria-label="{used:.0%} of the limit used">'
        f"<title>{used:.0%} of the limit used</title>"
        f'<rect class="track" width="{width}" height="{height}" rx="3"/>'
        f'<rect class="fill {escape(state)}" width="{filled:.1f}" height="{height}" rx="3"/>'
        f"{tick}</svg>"
    )


def pair(tail, expected, scale: float) -> Markup:
    """Two thin bars for one source: its loss in a bad year over its loss in an
    average one, on the scale shared by every row of the table."""
    width = 200
    out = [
        f'<svg class="pair" viewBox="0 0 {width} 18" width="{width}" height="18" role="img"'
        f' aria-label="tail {_full(tail)}, expected {_full(expected)}">'
    ]
    for cls, y, value, name in (("s1", 2, tail, "Tail"), ("s2", 10, expected, "Expected")):
        w = max(1.0, width * float(value) / scale) if scale > 0 and float(value) > 0 else 0.0
        out.append(
            f'<rect class="{cls}" x="0" y="{y}" width="{w:.1f}" height="6" rx="2">'
            f"<title>{name}: {_full(value)}</title></rect>"
        )
    return Markup("".join(out) + "</svg>")


def split(parts: list[tuple[str, float, str]]) -> Markup:
    """One bar divided between a few named parts, with a gap between them."""
    width, height, gap = 720, 20, 2
    total = sum(v for _, v, _ in parts)
    if total <= 0:
        return Markup("")
    shown = [(n, v, c) for n, v, c in parts if v > 0]
    room = width - gap * (len(shown) - 1)
    x, out = 0.0, []
    for name, value, cls in shown:
        w = room * value / total
        out.append(
            f'<rect class="{cls}" x="{x:.1f}" y="0" width="{w:.1f}" height="{height}" rx="4">'
            f"<title>{escape(name)}: {_full(value)} ({value / total:.0%})</title></rect>"
        )
        x += w + gap
    label = ", ".join(f"{n} {v / total:.0%}" for n, v, _ in shown)
    return Markup(
        f'<svg class="chart split" viewBox="0 0 {width} {height}" role="img"'
        f' aria-label="{escape(label)}">{"".join(out)}</svg>'
    )


def exceedance(curve: list, markers: list[dict]) -> Markup:
    """The chance of losing more than each amount in a year. `markers` are
    amounts to rule on the chart: {value, cls, label}; one too far to the right
    to draw without flattening the curve is left to the key."""
    points = [(float(x), float(p)) for x, p in curve]
    top = points[-1][0] if points else 0.0
    if top <= 0:
        return Markup("")
    width, height, left, right, above, below = 720, 280, 52, 20, 14, 44
    drawn = [m for m in markers if 0 <= float(m["value"]) <= 3 * top]
    x_max = max([top] + [float(m["value"]) for m in drawn]) * 1.04
    plot_w, plot_h = width - left - right, height - above - below

    def sx(x: float) -> float:
        return left + plot_w * x / x_max

    def sy(p: float) -> float:
        return above + plot_h * (1 - p)

    out = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img"'
        ' aria-label="Chance of losing more than each amount in a year">'
    ]
    for p in (0, 0.25, 0.5, 0.75, 1):
        out.append(
            f'<line class="grid" x1="{left}" x2="{width - right}" y1="{sy(p):.1f}" y2="{sy(p):.1f}"/>'
            f'<text class="axis" x="{left - 8}" y="{sy(p) + 4:.1f}" text-anchor="end">{p:.0%}</text>'
        )
    step = _step(x_max)
    for i in range(int(x_max / step) + 1):
        x = sx(i * step)
        out.append(
            f'<text class="axis" x="{x:.1f}" y="{height - below + 18}" text-anchor="middle">'
            f"{compact(i * step)}</text>"
        )
    out.append(
        f'<text class="axis" x="{left + plot_w / 2:.1f}" y="{height - 6}" text-anchor="middle">'
        "Loss in a year</text>"
    )
    line = " ".join(f"{sx(x):.1f},{sy(p):.1f}" for x, p in points)
    floor = sy(0)
    out.append(
        f'<polygon class="area" points="{sx(0):.1f},{floor:.1f} {line} {sx(top):.1f},{floor:.1f}"/>'
        f'<polyline class="curve" points="{line}"><title>Chance of losing more than each amount'
        "</title></polyline>"
    )
    for m in drawn:
        x = sx(float(m["value"]))
        out.append(
            f'<line class="mark {escape(m["cls"])}" x1="{x:.1f}" x2="{x:.1f}" y1="{above}"'
            f' y2="{floor:.1f}"><title>{escape(m["label"])}: {_full(m["value"])}</title></line>'
        )
    return Markup("".join(out) + "</svg>")


def swatch(cls: str, line: bool = False) -> Markup:
    """The mark a key entry stands for."""
    if line:
        return Markup(
            '<svg class="swatch" viewBox="0 0 22 10" width="22" height="10" aria-hidden="true">'
            f'<line class="mark {escape(cls)}" x1="1" x2="21" y1="5" y2="5"/></svg>'
        )
    return Markup(
        '<svg class="swatch" viewBox="0 0 12 10" width="12" height="10" aria-hidden="true">'
        f'<rect class="{escape(cls)}" width="12" height="10" rx="2"/></svg>'
    )
