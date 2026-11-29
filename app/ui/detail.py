"""Opportunity detail panel: full calculation, chart, reagents, risks, link."""

from __future__ import annotations

from datetime import datetime
from html import escape

from PySide6.QtCharts import QChart, QChartView, QDateTimeAxis, QLineSeries, QValueAxis
from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QSplitter, QTextBrowser, QVBoxLayout, QWidget

from app.engine.opportunity import Opportunity
from app.models.market import MarketData
from app.models.money import fmt
from app.ui.models import hours_text, local_time


def opportunity_html(o: Opportunity, data: MarketData | None) -> str:
    def money_cell(c: int) -> str:
        color = "#c62828" if c < 0 else "#222"
        return f'<td align="right" style="color:{color}">{escape(fmt(c))}</td>'

    rows = "".join(
        f"<tr><td>{escape(l.label)}</td>{money_cell(l.copper)}"
        f"<td>{'Guaranteed' if l.guaranteed else 'Estimate'}</td><td><i>{escape(l.note)}</i></td></tr>"
        for l in o.lines
    )
    parts = [
        f"<h2>{escape(o.name)} <small>({o.kind.value})</small></h2>",
        f"<p><b>Net profit {escape(fmt(o.net_profit))}</b> · ROI {o.roi:.1%} · invest "
        f"{escape(fmt(o.total_investment))} · risk <b>{o.risk.value}</b> · sell in ~{hours_text(o.hold_hours)}</p>",
    ]
    if o.max_buy_price is not None:
        what = "per unit" if o.kind.value == "Flip" else "reagent cost per craft"
        parts.append(f"<p>Recommended: <b>{o.quantity}</b> "
                     f"{'units' if o.kind.value == 'Flip' else 'crafts'}. Highest {what} that still meets the "
                     f"minimum ROI: <b>{escape(fmt(o.max_buy_price))}</b>.</p>")
    parts.append("<h3>Calculation</h3><table cellspacing=0 cellpadding=3 border=1 width=100%>"
                 "<tr><th>Step</th><th>Amount</th><th>Type</th><th>Note</th></tr>" + rows + "</table>")
    if o.reagents:
        rr = "".join(
            f"<tr><td>{escape(r.name)}</td><td align=right>{r.qty_per_craft}</td><td align=right>{r.total_qty}</td>"
            f"<td align=right>{escape(fmt(r.unit_price))}</td><td align=right>{escape(fmt(r.total))}</td>"
            f"<td align=right>{r.visible_supply if r.visible_supply is not None else 'n/a'}</td></tr>"
            for r in o.reagents)
        parts.append("<h3>Reagents</h3><table cellspacing=0 cellpadding=3 border=1 width=100%><tr><th>Reagent</th>"
                     "<th>Per craft</th><th>Total</th><th>Unit price</th><th>Cost</th><th>Listed</th></tr>"
                     + rr + "</table>")
    parts.append(f"<h3>Market</h3><p>Sales/day {o.sales_per_day:,.1f} · visible supply {o.visible_supply:,}"
                 f" · data time {local_time(o.data_time)}</p>")
    for title, items in (("Why it's actionable", o.reasons), ("Risks", o.risks), ("Assumptions", o.assumptions)):
        if items:
            parts.append(f"<h3>{title}</h3><ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>")
    if o.recipe_known is False:
        parts.append("<p><b>Recipe not marked as known.</b> Mark it in the Recipes tab once you've learned it.</p>")
    if o.url:
        parts.append(f'<p><a href="{escape(o.url)}" rel="nofollow">Open on AHledger</a> · Prices from AHledger</p>')
    return "".join(parts)


class DetailPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(True)
        self.chart_view = QChartView()
        self.chart_view.setRenderHint(QPainter.Antialiasing)
        self.chart_view.setMinimumHeight(220)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.chart_view)
        split.addWidget(self.text)
        split.setSizes([240, 500])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        self.clear()

    def clear(self) -> None:
        self.text.setHtml("<p style='color:#777'>Select an opportunity to see the full calculation.</p>")
        self.chart_view.setChart(QChart())

    def show_opportunity(self, o: Opportunity, data: MarketData | None, archive=None) -> None:
        self.text.setHtml(opportunity_html(o, data))
        self.chart_view.setChart(self.build_chart(o, data, archive or []))

    @staticmethod
    def build_chart(o: Opportunity, data: MarketData | None, archive=()) -> QChart:
        """AHledger's 7-day hourly prices plus, when available, the player's own
        daily lows from the permanent archive (any length of history)."""
        chart = QChart()
        what = o.name if o.kind.value == "Flip" else "Output item"
        points: dict[str, list[tuple[int, int]]] = {}

        def ms(dt) -> int:
            return QDateTime.fromSecsSinceEpoch(int(dt.timestamp())).toMSecsSinceEpoch()

        hist = data.history.get(o.item_id) if data else None
        for p in (hist.series if hist else ()):
            for name, v in (("Median", p.median), ("Cheapest", p.min), ("25th percentile", p.p25)):
                if v is not None:
                    points.setdefault(name, []).append((ms(p.t), v))
        for day, low, _high, _qty in archive:
            if low is not None:
                d = datetime.fromisoformat(day).replace(hour=12)
                points.setdefault("Your daily low (archive)", []).append((ms(d), low))
        if not points:
            chart.setTitle("No price history available")
            return chart
        all_t = [t for pts in points.values() for t, _ in pts]
        points["Conservative resale"] = [(min(all_t), o.resale_price), (max(all_t), o.resale_price)]
        peak = max(v for pts in points.values() for _, v in pts)
        unit, unit_name = (10_000, "gold") if peak >= 10_000 else (100, "silver")
        days = (max(all_t) - min(all_t)) / 86_400_000
        chart.setTitle(f"{what}: price history, {days:.0f} days ({unit_name})")
        x = QDateTimeAxis()
        x.setFormat("dd MMM" if days < 300 else "MMM yyyy")
        y = QValueAxis()
        y.setLabelFormat("%.2f")
        vals = [v / unit for pts in points.values() for _, v in pts]
        lo, hi = min(vals), max(vals)
        pad = (hi - lo) * 0.1 or hi * 0.1 or 0.01
        y.setRange(max(0, lo - pad), hi + pad)
        chart.addAxis(x, Qt.AlignBottom)
        chart.addAxis(y, Qt.AlignLeft)
        for name, pts in points.items():
            s = QLineSeries()
            s.setName(name)
            for t, v in sorted(pts):
                s.append(t, v / unit)
            chart.addSeries(s)
            s.attachAxis(x)
            s.attachAxis(y)
        chart.legend().setAlignment(Qt.AlignBottom)
        return chart
