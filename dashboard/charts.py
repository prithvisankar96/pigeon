from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from app.timeutil import IST, fmt_inr, to_ist

# Fixed per platform, never by rank, so a filter doesn't repaint the rest. Validated for colour
# blindness in this order; three are light on white, so lines are also labelled and tabled.
COLORS = {"amazon": "#257de0", "flipkart": "#f47230", "blinkit": "#00b894", "zepto": "#f2a600"}
INK, MUTED, GRID = "#191919", "#666666", "#ececec"


def _layout(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=150, t=36, b=8), plot_bgcolor="white", paper_bgcolor="white",
        font=dict(color=INK, size=13), hovermode="x unified", hoverlabel=dict(bgcolor="white"),
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, title=None))
    fig.update_xaxes(showgrid=False, linecolor="#c9c9c9", tickfont=dict(color=MUTED), title=None,
                     hoverformat="%d %b %H:%M IST")
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont=dict(color=MUTED), title=None)
    return fig


def _ist(series: pd.Series) -> pd.Series:
    # Plotly has no time zone support: hand it IST wall-clock times.
    return series.dt.tz_convert(IST).dt.tz_localize(None)


def price_chart(series: pd.DataFrame, names: dict[str, str], drops: list, leader_events: set[int],
                height: int = 420) -> go.Figure:
    """`series`: platform, observed_at, selling_price. A price holds until a later check shows another."""
    fig = go.Figure()
    ends: dict[float, list[str]] = {}
    for platform in [p for p in COLORS if p in set(series.platform)]:
        rows = series[series.platform == platform].sort_values("observed_at")
        fig.add_scatter(x=_ist(rows.observed_at), y=rows.selling_price, name=names[platform], mode="lines",
                        line=dict(color=COLORS[platform], width=2, shape="hv"),
                        hovertemplate="₹%{y:,.0f}")
        ends.setdefault(float(rows.selling_price.iloc[-1]), []).append(names[platform])
    if not series.empty:
        left, right = (to_ist(t.to_pydatetime()).replace(tzinfo=None)
                       for t in (series.observed_at.min(), series.observed_at.max()))
        fig.update_xaxes(range=[left, right])  # end labels sit in the margin, not on the plot
        low, high = series.selling_price.min(), series.selling_price.max()
        previous = None
        for price in sorted(ends):  # platforms at one price share a label; near ones are nudged apart
            shift = 0
            if previous is not None and high > low and (price - previous) / (high - low) < 0.07:
                shift = 16
            previous = price
            fig.add_annotation(x=right, y=price, text=f"{', '.join(ends[price])} {fmt_inr(price)}", showarrow=False,
                               xanchor="left", xshift=8, yshift=shift, font=dict(color=INK, size=12))
    for event in drops:
        platform = event.listing.platform_code
        x = to_ist(event.first_seen_new_at).replace(tzinfo=None)
        y = float(event.new_price)
        fig.add_scatter(x=[x], y=[y], mode="markers", showlegend=False, name=f"{names[platform]} drop",
                        marker=dict(symbol="triangle-down", size=12, color=COLORS[platform],
                                    line=dict(color="white", width=2)),
                        hovertemplate=f"{fmt_inr(event.old_price)} → {fmt_inr(event.new_price)}, {event.location.city}"
                                      "<extra>%{fullData.name}</extra>")
        if event.id in leader_events:
            fig.add_annotation(x=x, y=y, text=f"Seen first: {names[platform]}", showarrow=True, arrowhead=0,
                               arrowcolor=MUTED, ax=0, ay=34, bgcolor="#191919", borderpad=4,
                               font=dict(color="white", size=11))
    _layout(fig, height)
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f")
    return fig


def success_chart(runs: pd.DataFrame, names: dict[str, str], threshold: float, height: int = 300) -> go.Figure:
    fig = go.Figure()
    for platform in [p for p in COLORS if p in set(runs.platform)]:
        rows = runs[runs.platform == platform]
        fig.add_scatter(x=_ist(rows.started_at), y=rows.success_pct, name=names[platform], mode="lines+markers",
                        line=dict(color=COLORS[platform], width=2), marker=dict(size=8, line=dict(color="white", width=2)),
                        customdata=rows[["succeeded", "attempted"]], hovertemplate="%{y:.0f}% (%{customdata[0]} of %{customdata[1]})")
    fig.add_hline(y=threshold, line=dict(color=MUTED, width=1), annotation_text=f"Alert below {threshold}%",
                  annotation_position="bottom right", annotation_font=dict(color=MUTED, size=11))
    _layout(fig, height)
    fig.update_layout(margin=dict(r=16))
    fig.update_yaxes(range=[0, 104], ticksuffix="%")
    return fig
