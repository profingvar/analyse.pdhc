"""Charts as inline SVG, rendered on the server (#655).

Three rules, all from the brief:

1. **Never a raw scatter.** Two continuous variables get a 2D BINNED heat
   map. A scatter plots one mark per patient, which is a per-patient dataset
   drawn as a picture — and at the edges each mark is an identifiable person.
2. **Suppressed cells render as `<5`**, visibly, not as a gap. A gap reads as
   "no patients"; the two mean opposite things.
3. **Every chart is readable without colour and without sight.** A `<title>`,
   a `<desc>`, and the same figures repeated as a table underneath — so a
   screen reader gets numbers rather than "image".

Nothing here receives patient data. It receives the finalized, suppressed
result, which is already aggregate.
"""
from __future__ import annotations

import html
from typing import Any, Sequence

from .palette import AXIS, GRID, OKABE_ITO, SUPPRESSED_FILL, TEXT, series_style

W, H = 720, 320
PAD_L, PAD_R, PAD_T, PAD_B = 60, 20, 30, 50


def _esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _frame(title: str, desc: str, body: str, *, width=W, height=H,
           caption: str | None = None) -> str:
    """The SVG shell. ``caption`` (Phase 4) is the anonymity line: it goes
    into the ``<desc>`` AND is drawn as text along the bottom, so a chart
    that is downloaded, pasted into a slide or printed still says under
    which threshold its figures were released."""
    if caption:
        desc = f"{desc} {caption}"
        height = height + 18
        body += (f'<text x="4" y="{height - 6}" font-size="10" '
                 f'fill="{TEXT}" class="anonymity">{_esc(caption)}</text>')
    return (
        f'<svg role="img" viewBox="0 0 {width} {height}" width="100%" '
        f'style="max-width:{width}px;height:auto" '
        f'xmlns="http://www.w3.org/2000/svg">'
        f'<title>{_esc(title)}</title><desc>{_esc(desc)}</desc>'
        f'{body}</svg>')


def _nice(v: float) -> str:
    """Axis tick text: few digits, no float noise."""
    if v == 0:
        return "0"
    mag = abs(v)
    if mag >= 100:
        return f"{v:.0f}"
    if mag >= 10:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2f}".rstrip("0").rstrip(".")


def histogram(bins: Sequence[dict[str, Any]], *, title: str,
              y_label: str = "patients", k_min: int = 5,
              caption: str | None = None) -> str:
    """Bar chart of already-binned, already-suppressed counts."""
    if not bins:
        return f'<p class="empty">{_esc(title)}: nothing to show.</p>'

    numeric = [b for b in bins if isinstance(b.get("count"), (int, float))]
    top = max((b["count"] for b in numeric), default=1) or 1
    plot_w = W - PAD_L - PAD_R
    plot_h = H - PAD_T - PAD_B
    bar_w = plot_w / max(len(bins), 1)

    parts = [f'<line x1="{PAD_L}" y1="{PAD_T + plot_h}" x2="{W - PAD_R}" '
             f'y2="{PAD_T + plot_h}" stroke="{AXIS}"/>']
    for i, b in enumerate(bins):
        x = PAD_L + i * bar_w
        count = b.get("count")
        suppressed = not isinstance(count, (int, float))
        h = plot_h * (0 if suppressed else count / top)
        fill = SUPPRESSED_FILL if suppressed else OKABE_ITO[0]
        y = PAD_T + plot_h - (h if not suppressed else plot_h * 0.08)
        height = h if not suppressed else plot_h * 0.08
        parts.append(
            f'<rect x="{x + 2:.1f}" y="{y:.1f}" width="{bar_w - 4:.1f}" '
            f'height="{max(height, 1):.1f}" fill="{fill}" '
            f'stroke="{AXIS}" stroke-width="0.5"/>')
        if suppressed:
            # Visible, not a gap: a gap reads as "no patients".
            parts.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{PAD_T + plot_h - 4:.1f}" '
                f'text-anchor="middle" font-size="11" fill="{TEXT}">'
                f'&lt;{int(k_min)}</text>')
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{H - PAD_B + 16}" '
            f'text-anchor="middle" font-size="10" fill="{TEXT}">'
            f'{_esc(b.get("label", ""))}</text>')
    parts.append(f'<text x="4" y="{PAD_T - 10}" font-size="11" '
                 f'fill="{TEXT}">{_esc(y_label)}</text>')
    desc = ("Bar chart. " + "; ".join(
        f'{b.get("label")}: {b.get("count")}' for b in bins[:12]))
    return _frame(title, desc, "".join(parts), caption=caption)


def heatmap(cells: Sequence[Sequence[Any]], rows: Sequence[str],
            cols: Sequence[str], *, title: str) -> str:
    """2D binned heat map — what replaces a scatter plot.

    A scatter plots one mark per patient. That is a per-patient dataset drawn
    as a picture, and at the edges each mark is an identifiable person.
    """
    if not cells:
        return f'<p class="empty">{_esc(title)}: nothing to show.</p>'
    numeric = [v for row in cells for v in row if isinstance(v, (int, float))]
    top = max(numeric, default=1) or 1
    cw = (W - PAD_L - PAD_R) / max(len(cols), 1)
    ch = (H - PAD_T - PAD_B) / max(len(rows), 1)

    parts = []
    for i, row in enumerate(rows):
        for j, col in enumerate(cols):
            v = cells[i][j]
            x, y = PAD_L + j * cw, PAD_T + i * ch
            if isinstance(v, (int, float)):
                # single-hue ramp: lightness carries magnitude, so it survives
                # greyscale printing and colour-blindness alike
                alpha = 0.12 + 0.88 * (v / top)
                fill = f'rgba(0,114,178,{alpha:.3f})'
                label = str(v)
            else:
                fill, label = SUPPRESSED_FILL, "&lt;5"
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{cw - 1:.1f}" '
                f'height="{ch - 1:.1f}" fill="{fill}" stroke="#FFFFFF"/>')
            parts.append(
                f'<text x="{x + cw / 2:.1f}" y="{y + ch / 2 + 4:.1f}" '
                f'text-anchor="middle" font-size="11" fill="{TEXT}">{label}</text>')
        parts.append(f'<text x="4" y="{PAD_T + i * ch + ch / 2 + 4:.1f}" '
                     f'font-size="10" fill="{TEXT}">{_esc(row)}</text>')
    for j, col in enumerate(cols):
        parts.append(f'<text x="{PAD_L + j * cw + cw / 2:.1f}" y="{H - PAD_B + 16}" '
                     f'text-anchor="middle" font-size="10" fill="{TEXT}">'
                     f'{_esc(col)}</text>')
    return _frame(title, f"Heat map of counts, {len(rows)} by {len(cols)}.",
                  "".join(parts))


def curve(series: Sequence[dict[str, Any]], *, title: str,
          x_label: str = "days since index event",
          caption: str | None = None) -> str:
    """Mean per time bin with a confidence band, one line per group."""
    points = [p for s in series for p in s["points"]
              if isinstance(p.get("mean"), (int, float))]
    if not points:
        return f'<p class="empty">{_esc(title)}: nothing to show yet.</p>'
    lo = min(p.get("ci_low", p["mean"]) for p in points)
    hi = max(p.get("ci_high", p["mean"]) for p in points)
    span = (hi - lo) or 1.0
    n_x = max(len(s["points"]) for s in series)
    plot_w, plot_h = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def sx(i): return PAD_L + (plot_w * i / max(n_x - 1, 1))
    def sy(v): return PAD_T + plot_h - plot_h * ((v - lo) / span)

    parts = [f'<line x1="{PAD_L}" y1="{PAD_T + plot_h}" x2="{W - PAD_R}" '
             f'y2="{PAD_T + plot_h}" stroke="{AXIS}"/>',
             f'<line x1="{PAD_L}" y1="{PAD_T}" x2="{PAD_L}" '
             f'y2="{PAD_T + plot_h}" stroke="{AXIS}"/>']
    for k, s in enumerate(series):
        style = series_style(k)
        pts = [(i, p) for i, p in enumerate(s["points"])
               if isinstance(p.get("mean"), (int, float))]
        if not pts:
            continue
        if all(p.get("ci_low") is not None for _, p in pts):
            band = " ".join(f"{sx(i):.1f},{sy(p['ci_high']):.1f}" for i, p in pts)
            band += " " + " ".join(
                f"{sx(i):.1f},{sy(p['ci_low']):.1f}" for i, p in reversed(pts))
            parts.append(f'<polygon points="{band}" fill="{style["colour"]}" '
                         f'opacity="0.15"/>')
        line = " ".join(f"{sx(i):.1f},{sy(p['mean']):.1f}" for i, p in pts)
        parts.append(
            f'<polyline points="{line}" fill="none" stroke="{style["colour"]}" '
            f'stroke-width="2" stroke-dasharray="{style["dash"]}"/>')
        parts.append(
            f'<text x="{W - PAD_R - 4}" y="{PAD_T + 14 + k * 14}" '
            f'text-anchor="end" font-size="11" fill="{style["colour"]}">'
            f'{_esc(s.get("name", ""))}</text>')
    parts.append(f'<text x="{PAD_L}" y="{H - 8}" font-size="11" '
                 f'fill="{TEXT}">{_esc(x_label)}</text>')
    return _frame(title, "Mean per time period with a confidence band.",
                  "".join(parts), caption=caption)


def regression(fit: dict[str, Any], *, title: str, x_label: str,
               y_label: str, caption: str | None = None) -> str:
    """F5: the fitted OLS line and its confidence band — and nothing else.

    There are NO points. A scatter plots one mark per patient, and at the
    edges each mark is an identifiable person (rule 1 above). What is drawn
    is computed from sums alone: the line ŷ = a + b·x and the band
    ŷ ± t·s·√(1/n + (x − x̄)²/Sxx) at the run's confidence level, over the
    coarsened 5th–95th percentile range of x the nodes released.
    """
    band = [p for p in (fit.get("band") or [])
            if all(isinstance(p.get(k), (int, float))
                   for k in ("x", "y_hat", "ci_low", "ci_high"))]
    if len(band) < 2:
        return f'<p class="empty">{_esc(title)}: no range to draw the line over.</p>'
    x_lo, x_hi = band[0]["x"], band[-1]["x"]
    y_lo = min(p["ci_low"] for p in band)
    y_hi = max(p["ci_high"] for p in band)
    pad = (y_hi - y_lo) * 0.08 or 1.0
    y_lo, y_hi = y_lo - pad, y_hi + pad
    plot_w, plot_h = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def sx(v): return PAD_L + plot_w * (v - x_lo) / ((x_hi - x_lo) or 1.0)
    def sy(v): return PAD_T + plot_h - plot_h * (v - y_lo) / ((y_hi - y_lo) or 1.0)

    colour = OKABE_ITO[0]
    level = fit.get("ci_level")
    pct = f"{round(level * 100)}%" if isinstance(level, (int, float)) else "CI"
    parts = [f'<line x1="{PAD_L}" y1="{PAD_T + plot_h}" x2="{W - PAD_R}" '
             f'y2="{PAD_T + plot_h}" stroke="{AXIS}"/>',
             f'<line x1="{PAD_L}" y1="{PAD_T}" x2="{PAD_L}" '
             f'y2="{PAD_T + plot_h}" stroke="{AXIS}"/>']
    for i in range(5):
        xv = x_lo + (x_hi - x_lo) * i / 4
        yv = y_lo + (y_hi - y_lo) * i / 4
        parts.append(f'<text x="{sx(xv):.1f}" y="{PAD_T + plot_h + 14}" '
                     f'text-anchor="middle" font-size="10" fill="{TEXT}">'
                     f'{_nice(xv)}</text>')
        parts.append(f'<line x1="{PAD_L}" y1="{sy(yv):.1f}" x2="{W - PAD_R}" '
                     f'y2="{sy(yv):.1f}" stroke="{GRID}" stroke-width="0.5"/>')
        parts.append(f'<text x="{PAD_L - 4}" y="{sy(yv) + 3:.1f}" '
                     f'text-anchor="end" font-size="10" fill="{TEXT}">'
                     f'{_nice(yv)}</text>')
    poly = " ".join(f"{sx(p['x']):.1f},{sy(p['ci_high']):.1f}" for p in band)
    poly += " " + " ".join(f"{sx(p['x']):.1f},{sy(p['ci_low']):.1f}"
                           for p in reversed(band))
    parts.append(f'<polygon class="ci-band" points="{poly}" fill="{colour}" '
                 f'opacity="0.18"><title>{pct} confidence band</title>'
                 f'</polygon>')
    line = " ".join(f"{sx(p['x']):.1f},{sy(p['y_hat']):.1f}" for p in band)
    parts.append(f'<polyline class="ols-line" points="{line}" fill="none" '
                 f'stroke="{colour}" stroke-width="2.5"/>')
    parts.append(f'<text x="{W - PAD_R - 4}" y="{PAD_T + 12}" '
                 f'text-anchor="end" font-size="11" fill="{TEXT}">'
                 f'Fitted line, shaded: {pct} confidence band</text>')
    parts.append(f'<text x="{PAD_L}" y="{H - 8}" font-size="11" '
                 f'fill="{TEXT}">{_esc(x_label)}</text>')
    parts.append(f'<text x="4" y="{PAD_T - 10}" font-size="11" '
                 f'fill="{TEXT}">{_esc(y_label)}</text>')
    desc = (f"Fitted regression line of {y_label} on {x_label} with a {pct} "
            f"confidence band, over a rounded 5th to 95th percentile range "
            f"of {x_label}. No individual patients are plotted. "
            f"Slope {_nice(fit.get('slope') or 0)}, "
            f"intercept {_nice(fit.get('intercept') or 0)}, n {fit.get('n')}.")
    return _frame(title, desc, "".join(parts), caption=caption)


def intervals(rows: Sequence[dict[str, Any]], *, title: str,
              level: float | None, zero_line: bool = False,
              caption: str | None = None) -> str:
    """Estimates with their confidence intervals, one row each (F7, F10).

    ``rows``: ``{"label", "estimate", "low", "high"}``. A row whose estimate
    was withheld is drawn as a labelled empty row, not left out.
    """
    if not rows:
        return f'<p class="empty">{_esc(title)}: nothing to show.</p>'
    vals = [v for r in rows for v in (r.get("estimate"), r.get("low"),
                                      r.get("high"))
            if isinstance(v, (int, float))]
    if zero_line:
        vals.append(0.0)
    if not vals:
        return f'<p class="empty">{_esc(title)}: nothing to show.</p>'
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.1 or 1.0
    lo, hi = lo - pad, hi + pad
    row_h = 34
    height = PAD_T + row_h * len(rows) + 40
    left = 170
    plot_w = W - left - PAD_R

    def sx(v): return left + plot_w * (v - lo) / (hi - lo)

    pct = f"{round(level * 100)}%" if isinstance(level, (int, float)) else ""
    parts = []
    if zero_line:
        parts.append(f'<line x1="{sx(0):.1f}" y1="{PAD_T - 6}" '
                     f'x2="{sx(0):.1f}" y2="{PAD_T + row_h * len(rows)}" '
                     f'stroke="{AXIS}" stroke-dasharray="3 3"/>')
    for i, r in enumerate(rows):
        y = PAD_T + row_h * i + row_h / 2
        parts.append(f'<text x="4" y="{y + 4:.1f}" font-size="11" '
                     f'fill="{TEXT}">{_esc(r.get("label", ""))}</text>')
        est = r.get("estimate")
        if not isinstance(est, (int, float)):
            parts.append(f'<text x="{left}" y="{y + 4:.1f}" font-size="11" '
                         f'fill="{TEXT}">{_esc(r.get("note") or "not shown")}'
                         f'</text>')
            continue
        style = series_style(i)
        if isinstance(r.get("low"), (int, float)) and \
                isinstance(r.get("high"), (int, float)):
            parts.append(f'<line class="ci" x1="{sx(r["low"]):.1f}" y1="{y:.1f}" '
                         f'x2="{sx(r["high"]):.1f}" y2="{y:.1f}" '
                         f'stroke="{style["colour"]}" stroke-width="2"/>')
            for end in (r["low"], r["high"]):
                parts.append(f'<line x1="{sx(end):.1f}" y1="{y - 6:.1f}" '
                             f'x2="{sx(end):.1f}" y2="{y + 6:.1f}" '
                             f'stroke="{style["colour"]}" stroke-width="2"/>')
        parts.append(f'<rect x="{sx(est) - 5:.1f}" y="{y - 5:.1f}" width="10" '
                     f'height="10" fill="{style["colour"]}"/>')
    base = PAD_T + row_h * len(rows) + 4
    parts.append(f'<line x1="{left}" y1="{base}" x2="{W - PAD_R}" y2="{base}" '
                 f'stroke="{AXIS}"/>')
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        parts.append(f'<text x="{sx(v):.1f}" y="{base + 14}" font-size="10" '
                     f'text-anchor="middle" fill="{TEXT}">{_nice(v)}</text>')
    desc = (f"Estimates with {pct} confidence intervals. " + "; ".join(
        f'{r.get("label")}: {r.get("estimate")}' for r in rows[:12]))
    return _frame(title, desc, "".join(parts), height=height, caption=caption)


def data_table(headers: Sequence[str], rows: Sequence[Sequence[Any]],
               *, caption: str) -> str:
    """The same figures as a table, always rendered with the chart.

    This is the accessibility requirement and the "how to read this"
    requirement at once: a screen reader gets numbers rather than "image",
    and a sighted reader who distrusts a picture can check it.
    """
    head = "".join(f"<th scope=\"col\">{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>"
        for r in rows)
    return (f'<table class="figures"><caption>{_esc(caption)}</caption>'
            f'<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>')
