"""Gráficos del dashboard (Fase 10): SVG armado en el servidor, sin librerías.

Sigue la guía de visualización del proyecto:
- forma por tarea: línea para la tendencia, columnas apiladas para el gasto por tipo, barras
  horizontales en orden de flujo para las etapas, mini-líneas por fila y tarjetas para los totales;
- colores por rol (variables CSS .viz), validados con el validador para la superficie clara
  (#ffffff) y oscura (#232427): azul, naranja y verde agua, en ese orden fijo;
- marcas finas: líneas de 2px, barras de hasta 24px con punta redondeada de 4px, 2px de aire entre
  segmentos, grilla de 1px sólida y recesiva, un solo eje;
- leyenda con 2 series o más, etiqueta solo en el último punto, tooltip en cada marca (static/charts.js,
  con textContent) y una tabla con los mismos datos en cada gráfico.
"""

from datetime import date
from html import escape
from math import ceil, floor, log10

W, H = 640, 240
LEFT, RIGHT, TOP, BOTTOM = 48, 20, 16, 30
PLOT_W, PLOT_H = W - LEFT - RIGHT, H - TOP - BOTTOM


def e(value) -> str:
    return escape("" if value is None else str(value))


def nice_max(value: float, ticks: int = 4) -> tuple[float, float]:
    """Máximo y paso redondos (1, 2, 2,5 o 5 × 10^k) para ticks limpios."""
    if value <= 0:
        return 1.0, 0.25
    raw = value / ticks
    magnitude = 10 ** floor(log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    return step * ceil(value / step), step


def day_label(d: date) -> str:
    return d.strftime("%d/%m")


def _y(value: float, top: float) -> float:
    return TOP + PLOT_H - (value / top) * PLOT_H


def _axes(top: float, step: float, fmt) -> str:
    out = []
    tick = 0.0
    while tick <= top + 1e-9:
        y = _y(tick, top)
        out.append(f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{y:.1f}" y2="{y:.1f}" class="{"axis" if tick == 0 else "grid"}"/>'
                   f'<text x="{LEFT - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">{e(fmt(tick))}</text>')
        tick += step
    return "".join(out)


def _x_labels(dates: list[date], xs: list[float]) -> str:
    picks = sorted({0, len(dates) // 2, len(dates) - 1}) if len(dates) > 2 else list(range(len(dates)))
    def anchor(i: int) -> str:  # los extremos se alinean hacia adentro: no chocan con el eje ni se cortan
        return "start" if i == 0 and len(dates) > 1 else "end" if i == len(dates) - 1 and len(dates) > 1 else "middle"

    return "".join(f'<text x="{xs[i]:.1f}" y="{H - 8}" text-anchor="{anchor(i)}" class="tick">{e(day_label(dates[i]))}</text>'
                   for i in picks)


def _table(caption: str, headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return (f'<details class="viz-table"><summary>Ver los datos en una tabla</summary><table><caption>{e(caption)}</caption>'
            f"<tr>{head}</tr>{body}</table></details>")


def _figure(title: str, subtitle: str, svg: str, table: str, legend: str = "") -> str:
    return (f'<figure class="card viz"><figcaption><h2>{e(title)}</h2><p class="muted">{e(subtitle)}</p></figcaption>'
            f'{legend}<svg viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}" preserveAspectRatio="xMidYMid meet">'
            f"{svg}</svg>{table}</figure>")


def empty(title: str, message: str) -> str:
    return f'<figure class="card viz"><figcaption><h2>{e(title)}</h2></figcaption><p class="muted">{e(message)}</p></figure>'


def line_chart(title: str, subtitle: str, dates: list[date], values: list[float], unit: str, fmt=lambda v: f"{v:g}") -> str:
    if not dates or not any(values):
        return empty(title, "Todavía no hay datos en este período.")
    top, step = nice_max(max(values))
    band = PLOT_W / len(dates)
    xs = [LEFT + band * (i + 0.5) for i in range(len(dates))]
    pts = [(x, _y(v, top)) for x, v in zip(xs, values)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    base = _y(0, top)
    area = f"M{pts[0][0]:.1f},{base:.1f} L" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + f" L{pts[-1][0]:.1f},{base:.1f} Z"
    end_x, end_y = pts[-1]
    hits = "".join(
        f'<rect class="hit" x="{x - band / 2:.1f}" y="{TOP}" width="{band:.1f}" height="{PLOT_H}" tabindex="0" '
        f'data-x="{x:.1f}" data-tip="{e(fmt(v))} {e(unit)}&#10;{e(day_label(d))}" data-keys="1"/>'
        for x, v, d in zip(xs, values, dates))
    svg = (_axes(top, step, fmt)
           + f'<path d="{area}" class="area s1"/><polyline points="{line}" class="line s1"/>'
           + f'<line class="crosshair" x1="0" x2="0" y1="{TOP}" y2="{TOP + PLOT_H}" style="display:none"/>'
           + f'<circle cx="{end_x:.1f}" cy="{end_y:.1f}" r="4" class="dot s1"/>'
           + f'<text x="{end_x - 6:.1f}" y="{end_y - 10:.1f}" text-anchor="end" class="label">{e(fmt(values[-1]))}</text>'
           + _x_labels(dates, xs) + hits)
    table = _table(title, ["Fecha", unit.capitalize()], [[day_label(d), fmt(v)] for d, v in zip(dates, values)])
    return _figure(title, subtitle, svg, table)


def _rounded_top(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    r = min(r, h, w / 2)
    return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + w - r:.1f} "
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")


def stacked_columns(title: str, subtitle: str, dates: list[date], series: list[tuple[str, list[float]]], fmt,
                    reference: float | None = None, reference_label: str = "", tick_fmt=None) -> str:
    totals = [sum(vals[i] for _, vals in series) for i in range(len(dates))]
    if not dates or not any(totals):
        return empty(title, "No hubo gasto de IA en este período.")
    top, step = nice_max(max(totals + ([reference] if reference else [])))
    band = PLOT_W / len(dates)
    width = min(24.0, band * 0.6)
    xs = [LEFT + band * (i + 0.5) for i in range(len(dates))]
    marks, hits = [], []
    for i, (x, d) in enumerate(zip(xs, dates)):
        y_cursor = _y(0, top)
        drawn = [(slot, name, vals[i]) for slot, (name, vals) in enumerate(series, 1) if vals[i] > 0]
        for n, (slot, _, value) in enumerate(drawn):
            h = value / top * PLOT_H
            gap = 2 if n > 0 else 0
            y = y_cursor - h
            visible = max(h - gap, 0.5)
            if n == len(drawn) - 1:
                marks.append(f'<path d="{_rounded_top(x - width / 2, y, width, visible)}" class="bar s{slot}"/>')
            else:
                marks.append(f'<rect x="{x - width / 2:.1f}" y="{y:.1f}" width="{width:.1f}" height="{visible:.1f}" class="bar s{slot}"/>')
            y_cursor = y
        lines = [f"{fmt(totals[i])} en total", day_label(d)] + [f"{name}: {fmt(vals[i])}" for name, vals in series]
        keys = ",".join(["", ""] + [str(s) for s in range(1, len(series) + 1)])
        hits.append(f'<rect class="hit" x="{x - band / 2:.1f}" y="{TOP}" width="{band:.1f}" height="{PLOT_H}" tabindex="0" '
                    f'data-tip="{e(chr(10).join(lines))}" data-keys="{keys}"/>')
    ref = ""
    if reference:
        y = _y(reference, top)
        ref = (f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{y:.1f}" y2="{y:.1f}" class="reference"/>'
               f'<text x="{W - RIGHT}" y="{y - 6:.1f}" text-anchor="end" class="label">{e(reference_label)}</text>')
    legend = '<div class="legend">' + "".join(
        f'<span><i class="swatch s{slot}"></i>{e(name)}</span>' for slot, (name, _) in enumerate(series, 1)) + "</div>"
    svg = _axes(top, step, tick_fmt or fmt) + "".join(marks) + ref + _x_labels(dates, xs) + "".join(hits)
    table = _table(title, ["Fecha"] + [name for name, _ in series] + ["Total"],
                   [[day_label(d)] + [fmt(vals[i]) for _, vals in series] + [fmt(totals[i])] for i, d in enumerate(dates)])
    return _figure(title, subtitle, svg, table, legend)


def hbars(title: str, subtitle: str, rows: list[tuple[str, int]]) -> str:
    """Barras horizontales en HTML, en el orden dado (etapas del flujo): nombre, barra de un solo color y
    número en la punta. En HTML y no en SVG para que el texto no se achique en columnas angostas."""
    if not any(v for _, v in rows):
        return empty(title, "Todavía no hay productos.")
    peak = max(v for _, v in rows)
    items = "".join(
        f'<div class="hrow"><span class="hname">{e(name)}</span><span class="htrack">'
        + (f'<i class="hbar" style="width:{value / peak * 100:.1f}%" tabindex="0" '
           f'data-tip="{e(value)} producto(s)&#10;{e(name)}" data-keys="1"></i>' if value else "")
        + f'<b class="hval">{e(value)}</b></span></div>'
        for name, value in rows)
    table = _table(title, ["Etapa", "Productos"], [[n, str(v)] for n, v in rows])
    return (f'<figure class="card viz"><figcaption><h2>{e(title)}</h2><p class="muted">{e(subtitle)}</p></figcaption>'
            f'<div class="hbars" role="img" aria-label="{e(title)}">{items}</div>{table}</figure>')


def sparkline(values: list[int], label: str) -> str:
    if not values or not any(values):
        return '<span class="muted">sin visitas</span>'
    w, h, pad = 120, 28, 4
    top = max(values) or 1
    step = (w - 2 * pad) / max(len(values) - 1, 1)
    pts = [(pad + i * step, h - pad - v / top * (h - 2 * pad)) for i, v in enumerate(values)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    x, y = pts[-1]
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="{e(label)}">'
            f'<polyline points="{line}" class="line deemph"/><circle cx="{x:.1f}" cy="{y:.1f}" r="3" class="dot s1"/></svg>')
