"""Server-side SVG geometry for the speed chart on the overview page."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

W, H = 640, 220          # plot area in SVG units
LEFT, TOP = 34, 10       # space for the Y axis labels
Y_MAX = 100.0


@dataclass
class SpeedChart:
    width: int
    height: int
    line: str
    area: str
    threshold_y: float
    grid: list[tuple[float, int]]
    xlabels: list[tuple[float, str]]
    degraded: list[tuple[float, float]]
    switch_x: float | None
    left: int = LEFT
    top: int = TOP
    plot_w: int = W
    plot_h: int = H


def build(series: list[tuple[datetime, float]], threshold: float, switch_at: datetime | None,
          switch_label: str = "") -> SpeedChart:
    t0, t1 = series[0][0], series[-1][0]
    span = (t1 - t0).total_seconds() or 1.0

    def x(t: datetime) -> float:
        return round(LEFT + (t - t0).total_seconds() / span * W, 1)

    def y(v: float) -> float:
        return round(TOP + H - min(v, Y_MAX) / Y_MAX * H, 1)

    pts = [(x(t), y(v)) for t, v in series]
    line = "M" + " L".join(f"{px},{py}" for px, py in pts)
    area = line + f" L{pts[-1][0]},{TOP + H} L{pts[0][0]},{TOP + H} Z"

    # Degraded zones: consecutive points below the threshold.
    degraded: list[tuple[float, float]] = []
    start = None
    for (t, v), (px, _) in zip(series, pts):
        if v < threshold and start is None:
            start = px
        elif v >= threshold and start is not None:
            degraded.append((start, px - start))
            start = None
    if start is not None:
        degraded.append((start, pts[-1][0] - start))

    xlabels = []
    hours = span / 3600
    fmt = "%H:%M" if hours <= 48 else "%d.%m"
    for i in range(5):
        t = t0 + timedelta(seconds=span * i / 4)
        xlabels.append((x(t), t.strftime(fmt)))

    switch_x = x(switch_at) if switch_at and t0 <= switch_at <= t1 else None
    return SpeedChart(
        width=LEFT + W + 10, height=TOP + H + 30, line=line, area=area,
        threshold_y=y(threshold), grid=[(y(v), v) for v in (0, 25, 50, 75, 100)],
        xlabels=xlabels, degraded=degraded, switch_x=switch_x,
    )
