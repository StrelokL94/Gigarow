"""Chart dialog (bar, line, pie, scatter) built with Qt Charts."""
from __future__ import annotations

import math

from PySide6.QtCharts import (QBarCategoryAxis, QBarSeries, QBarSet, QChart, QChartView, QLineSeries,
                              QPieSeries, QScatterSeries, QValueAxis, QCategoryAxis)
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout)

from engine import AGG_FUNCS, ROWS_COL, is_numeric
from i18n import ct, tr

KINDS = ["Bar", "Line", "Pie", "Scatter"]


class ChartDialog(QDialog):
    def __init__(self, main, doc, x=None):
        super().__init__(main)
        self.main, self.doc = main, doc
        self.setWindowTitle("Chart")
        self.resize(1000, 650)
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems(KINDS)
        self.x = QComboBox()
        self.x.addItems(doc.columns)
        if x:
            self.x.setCurrentText(x)
        self.y = QComboBox()
        self.y.addItems([ROWS_COL] + doc.columns)
        num = [c for c in doc.columns if is_numeric(doc.schema[c]) and c != x and not c.lower().endswith("id")]
        if num:
            self.y.setCurrentText(num[-1])
        else:
            self.y.setCurrentText(ROWS_COL)
        self.agg = QComboBox()
        self.agg.addItems([a for a in AGG_FUNCS if a not in ("First", "Last")])
        draw = QPushButton("Draw")
        draw.clicked.connect(self.draw)
        save = QPushButton("Save PNG…")
        save.clicked.connect(self.save_png)
        for label, w in (("Type", self.kind), ("X / categories", self.x), ("Values", self.y), ("as", self.agg)):
            bar.addWidget(QLabel(label))
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(draw)
        bar.addWidget(save)
        lay.addLayout(bar)
        self.view = QChartView()
        self.view.setRenderHint(QPainter.Antialiasing)
        lay.addWidget(self.view, 1)
        self.note = QLabel("Only rows passing the current filter are used.")
        lay.addWidget(self.note)

    def draw(self):
        kind, x, y, agg = ct(self.kind), ct(self.x), ct(self.y), ct(self.agg)
        if kind == "Scatter" and y == ROWS_COL:
            self.note.setText(tr("A scatter chart needs a numeric Values column."))
            return
        self.main.run_task("Preparing chart…", lambda: self.doc.chart_data(x, y, agg, kind),
                           lambda res: self._render(kind, x, y, agg, *res))

    def _render(self, kind, x, y, agg, xs, ys, note):
        chart = QChart()
        ytitle = tr("Rows") if y == ROWS_COL else (y if kind == "Scatter" else f"{tr(agg)} {tr('of')} {y}")
        chart.setTitle(f"{ytitle} {tr('by')} {x}")
        chart.setAnimationOptions(QChart.NoAnimation)
        ys = [float(v) if v is not None and math.isfinite(v) else None for v in ys]
        if kind != "Scatter":
            ys, ytitle = self._scale(ys, ytitle)
        if kind == "Pie":
            s = QPieSeries()
            for label, v in zip(xs, ys):
                if v and v > 0:
                    s.append(f"{label or '(empty)'}", v)
            for sl in s.slices():
                sl.setLabelVisible(s.count() <= 12)
            chart.addSeries(s)
            chart.legend().setAlignment(Qt.AlignRight)
        elif kind == "Bar":
            bs = QBarSet(ytitle)
            bs.append([v or 0.0 for v in ys])
            known = [v for v in ys if v is not None]
            s = QBarSeries()
            s.append(bs)
            chart.addSeries(s)
            ax = QBarCategoryAxis()
            names = []
            for v in xs:                                 # (the axis skips a name it has already: the bars would shift)
                v = str(v) or "(empty)"
                while v in names:
                    v += "\u200b"
                names.append(v)
            ax.append(names)
            ax.setLabelsAngle(-45 if len(xs) > 8 else 0)
            chart.addAxis(ax, Qt.AlignBottom)
            s.attachAxis(ax)
            ay = self._value_axis(ytitle, min([0.0, *known]), max([0.0, *known]))
            chart.addAxis(ay, Qt.AlignLeft)
            s.attachAxis(ay)
            chart.legend().hide()
        elif kind == "Line":
            lines = []                                   # a new piece after every gap (no value is not 0)
            for i, v in enumerate(ys):
                if v is not None:
                    if not lines or ys[i - 1] is None:
                        lines.append(QLineSeries())
                    lines[-1].append(i, v)
            for s in lines:
                chart.addSeries(s)
                s.setPen(lines[0].pen())
                s.setPointsVisible(s.count() == 1)
            ax = QCategoryAxis()
            step = max(1, len(xs) // 6)
            for i in range(0, len(xs), step):
                ax.append(str(xs[i])[:12], i)
            ax.setLabelsPosition(QCategoryAxis.AxisLabelsPositionOnValue)
            ax.setRange(0, max(1, len(xs) - 1))
            chart.addAxis(ax, Qt.AlignBottom)
            known = [v for v in ys if v is not None]
            ay = self._value_axis(ytitle, min(known, default=0), max(known, default=1))
            chart.addAxis(ay, Qt.AlignLeft)
            for s in lines:
                s.attachAxis(ax)
                s.attachAxis(ay)
            chart.legend().hide()
        else:
            s = QScatterSeries()
            s.setMarkerSize(5)
            for a, b in zip(xs, ys):
                s.append(float(a), b)
            chart.addSeries(s)
            chart.createDefaultAxes()
            chart.axes(Qt.Horizontal)[0].setTitleText(x)
            chart.axes(Qt.Vertical)[0].setTitleText(y)
            chart.legend().hide()
        self.view.setChart(chart)
        self.note.setText(tr(note) if note else tr("Only rows passing the current filter are used."))

    @staticmethod
    def _scale(ys, title):
        top = max((abs(v) for v in ys if v is not None), default=0)
        for div, word in ((1e9, "billions"), (1e6, "millions"), (1e3, "thousands")):
            if top >= div * 10:
                return [v if v is None else v / div for v in ys], f"{title} ({word})"
        return ys, title

    @staticmethod
    def _value_axis(title, lo, hi):
        ay = QValueAxis()
        ay.setTitleText(title)
        if hi <= lo:
            hi = lo + 1
        ay.setRange(lo, hi)
        ay.applyNiceNumbers()
        ay.setLabelFormat(f"%.{0 if hi - lo >= 10 else min(12, max(2, 1 - math.floor(math.log10(hi - lo))))}f")
        return ay

    def save_png(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Save chart"), "chart.png", tr("PNG image (*.png)"))
        if path:
            self.view.grab().save(path, "PNG")
