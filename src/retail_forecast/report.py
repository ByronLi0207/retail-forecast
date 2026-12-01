"""Generate the two-page executive handover from the published analysis payload."""

from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

INK = colors.HexColor("#102b28")
MUTED = colors.HexColor("#49625e")
ACCENT = colors.HexColor("#00806b")
SOFT = colors.HexColor("#edf5f1")
RULE = colors.HexColor("#d6e4df")
ORANGE = colors.HexColor("#ad5b28")
LEFT = 45
WIDTH = 522
MODEL_NAMES = {
    "seasonal_naive": "Seasonal naive",
    "exponential_smoothing": "Exponential smoothing",
    "gradient_boosting": "Gradient boosting",
}
SEGMENT_NAMES = {
    "all": "All modeled SKUs",
    "high_volume": "High volume",
    "long_tail": "Long tail",
    "intermittent": "Intermittent",
}


def _line(pdf, x, y, text, size=11, *, bold=False, color=INK, right=False):
    pdf.setFillColor(color)
    pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    draw = pdf.drawRightString if right else pdf.drawString
    draw(x, y, text)


def _paragraph(pdf, y, text, *, x=LEFT, width=WIDTH, size=10.5):
    style = ParagraphStyle("body", fontSize=size, leading=size * 1.34, textColor=INK, alignment=TA_LEFT)
    content = Paragraph(escape(text), style)
    _, height = content.wrap(width, letter[1])
    content.drawOn(pdf, x, y - height)
    return y - height


def _rule(pdf, y):
    pdf.setStrokeColor(RULE)
    pdf.line(LEFT, y, LEFT + WIDTH, y)


def _header(pdf, page, title, subtitle):
    pdf.setFillColor(INK)
    pdf.rect(0, 683, letter[0], 109, fill=1, stroke=0)
    _line(pdf, LEFT, 767, "RETAIL FORECAST  /  EXECUTIVE HANDOVER", 9, bold=True, color=colors.white)
    _line(pdf, LEFT, 723, title, 29, bold=True, color=colors.white)
    _line(pdf, LEFT, 700, subtitle, 10, color=colors.HexColor("#d1e6dc"))
    _rule(pdf, 52)
    _line(pdf, LEFT, 35, "UCI Online Retail II  |  Chen (2012)  |  CC BY 4.0", 8, color=MUTED)
    _line(pdf, LEFT + WIDTH, 35, f"{page} / 2", 8, color=MUTED, right=True)


def _pct(value):
    return "-" if value is None else f"{value:.1%}"


def _money(value):
    return f"GBP {value:,.0f}"


def _number(value):
    return "-" if value is None else f"{value:,.2f}"


def _delta(value, absolute="", decimals=1):
    if abs(value) < 0.5 * 10**-decimals:
        return f"{0:.{decimals}f}{absolute}"
    return f"{value:+,.{decimals}f}{absolute}"


def _cards(pdf, cards):
    width = (WIDTH - 20) / 3
    for index, (label, value, detail) in enumerate(cards):
        x = LEFT + index * (width + 10)
        pdf.setFillColor(SOFT)
        pdf.roundRect(x, 604, width, 60, 6, fill=1, stroke=0)
        _line(pdf, x + 11, 648, label, 8.5, bold=True, color=MUTED)
        _line(pdf, x + 11, 627, value, 18, bold=True)
        _line(pdf, x + 11, 612, detail, 8, color=MUTED)


def _tradeoff(pdf, policies, quantile):
    x0, y0, width, height = LEFT + 55, 190, WIDTH - 74, 112
    _line(pdf, LEFT, 326, "Holding cost vs. unmet units", 12, bold=True)
    if any(row["lost_unit_rate"] is None for row in policies):
        _paragraph(pdf, 309, "No held-out sales units were available for the rate comparison.")
        return
    low_x, high_x = min(row["holding_cost"] for row in policies), max(row["holding_cost"] for row in policies)
    low_y, high_y = min(row["lost_unit_rate"] for row in policies), max(row["lost_unit_rate"] for row in policies)
    span_x = max(1, high_x - low_x)
    span_y = max(0.01, high_y - low_y)

    def x(value):
        return x0 + width * (0.07 + 0.84 * (value - low_x) / span_x)

    def y(value):
        return y0 + height * (0.14 + 0.72 * (value - low_y) / span_y)

    for fraction in (0, 0.5, 1):
        guide = low_y + span_y * fraction
        pdf.setStrokeColor(RULE)
        pdf.line(x0, y(guide), x0 + width, y(guide))
        _line(pdf, x0 - 7, y(guide) - 2, _pct(guide), 8, color=MUTED, right=True)
    frontier = sorted((row for row in policies if row["pareto"]), key=lambda row: row["holding_cost"])
    pdf.setStrokeColor(ACCENT)
    pdf.setLineWidth(1)
    for a, b in zip(frontier, frontier[1:]):
        pdf.line(x(a["holding_cost"]), y(a["lost_unit_rate"]), x(b["holding_cost"]), y(b["lost_unit_rate"]))
    for row in policies:
        cx, cy = x(row["holding_cost"]), y(row["lost_unit_rate"])
        baseline = row["policy"] == "baseline"
        focused = row["quantile"] == quantile
        pdf.setFillColor(ORANGE if baseline else ACCENT)
        if baseline:
            pdf.rect(cx - 3, cy - 3, 6, 6, stroke=0, fill=1)
        else:
            pdf.circle(cx, cy, 4.7 if focused else 3.1, stroke=0, fill=1)
        if focused or baseline:
            label = f"Q{round(100 * quantile)}" if focused else "Baseline"
            _line(pdf, cx + 6, cy + 6, label, 8, bold=True, color=MUTED)
    for fraction in (0, 0.5, 1):
        dollars = low_x + span_x * fraction
        pdf.setStrokeColor(RULE)
        pdf.line(x(dollars), y0 + 6, x(dollars), y0 + 10)
        pdf.setFont("Helvetica", 8)
        pdf.setFillColor(MUTED)
        pdf.drawCentredString(x(dollars), 182, _money(dollars))
    pdf.drawCentredString(x0 + width / 2, 168, "Holding cost")


def write_report(path: Path, payload: dict, audit: dict) -> None:
    summary = payload["summary"]
    metrics = payload["metrics"]
    policies = payload["policies"]
    baseline = next(row for row in policies if row["policy"] == "baseline")
    chosen = next(row for row in policies if row["quantile"] == summary["service_quantile"])
    current = next(row for row in metrics if row["model"] == summary["model"] and row["segment"] == "all")
    quantile = round(chosen["quantile"] * 100)
    cost_delta = chosen["total_cost"] - baseline["total_cost"]
    rate_change = (
        f"{_delta(100 * (chosen['lost_unit_rate'] - baseline['lost_unit_rate']), ' pp')} vs. baseline"
        if chosen["lost_unit_rate"] is not None else "No observed sales units"
    )

    pdf = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    pdf.setTitle("Retail Forecast | Executive Summary")
    pdf.setAuthor("{{AUTHOR}}")
    dates = f"{summary['test_start']} to {summary['test_end']} (week starts)"
    _header(pdf, 1, "Replenishment results", f"{summary['training_skus']} SKUs  |  Rolling replay  |  {dates}")
    _cards(
        pdf,
        [
            ("SIMULATED COST CHANGE", f"{_delta(cost_delta, decimals=0)} GBP", "Forecast policy minus baseline"),
            ("UNMET UNIT RATE", _pct(chosen["lost_unit_rate"]), rate_change),
            ("WEEKLY INTERVAL COVERAGE", _pct(current["coverage"]), "90% nominal; held-out weeks"),
        ],
    )

    _line(pdf, LEFT, 581, "Decision for the buying team", 12, bold=True)
    _paragraph(
        pdf,
        570,
        f"Use the replay to choose how much stock to carry for a given level of missed sales. "
        f"The default Q{quantile} orders toward a {summary['lead_weeks'] + summary['review_weeks']}-week sales target "
        f"and is one of {len(policies) - 1} forecast settings tested on the same sales and opening stock.",
    )

    _line(pdf, LEFT, 518, "Matched replay comparison", 12, bold=True)
    _line(pdf, LEFT + 386, 496, "Four-week baseline", 9, bold=True, right=True)
    _line(pdf, LEFT + WIDTH, 496, f"Forecast Q{quantile}", 9, bold=True, right=True)
    comparisons = (
        ("SKU-weeks with a stockout", "stockout_rate", _pct),
        ("Unmet sales units", "lost_units", lambda value: f"{value:,}"),
        ("Holding cost", "holding_cost", _money),
        ("Shortage cost", "shortage_cost", _money),
        ("Total modeled cost", "total_cost", _money),
    )
    for index, (title, key, formatter) in enumerate(comparisons):
        y = 473 - 26 * index
        _rule(pdf, y + 13)
        _line(pdf, LEFT, y, title, 10, bold=index == 4)
        _line(pdf, LEFT + 386, y, formatter(baseline[key]), 10, right=True)
        _line(pdf, LEFT + WIDTH, y, formatter(chosen[key]), 10, right=True)
    _tradeoff(pdf, policies, chosen["quantile"])
    _paragraph(
        pdf, 148,
        f"Assumed rates are GBP {summary['holding_cost']:.2f} per unit-week held and GBP "
        f"{summary['shortage_cost']:.2f} per unmet unit. Modeled costs exclude procurement, ordering, "
        "and end-of-window liquidation. The line connects undominated tested settings.",
        size=10,
    )
    _paragraph(
        pdf, 93,
        "The replay values a public sales history under assumed inventory rules. The amounts are scenario results.",
        size=9.5,
    )
    pdf.showPage()

    focus = MODEL_NAMES.get(summary["model"], summary["model"])
    _header(pdf, 2, "Forecast reliability", f"{focus}  |  Selected using the earlier calibration period")
    _line(pdf, LEFT, 650, "Weekly sales, by demand segment", 12, bold=True)
    labels = (("SKU-weeks", 241), ("WAPE", 315), ("MASE", 386), ("Coverage", 457), ("Width (units)", 522))
    for label, offset in labels:
        _line(pdf, LEFT + offset, 625, label, 8.5, bold=True, right=True)
    for index, row in enumerate(row for row in metrics if row["model"] == summary["model"]):
        y = 600 - 25 * index
        _rule(pdf, y + 13)
        _line(pdf, LEFT, y, SEGMENT_NAMES[row["segment"]], 10, bold=row["segment"] == "all")
        values = (f"{row['n']:,}", _pct(row["wape"]), _number(row["mase"]), _pct(row["coverage"]), _number(row["mean_width"]))
        for value, (_, offset) in zip(values, labels):
            _line(pdf, LEFT + offset, y, value, 9.5, right=True)
    _paragraph(
        pdf, 493,
        "Coverage is the proportion of held-out sales values inside the 90% weekly interval. Width is the "
        "average span in units. WAPE weights absolute errors by sales volume and MASE scales errors using "
        "each item's earlier week-to-week variability.",
    )
    policy_coverage = next(
        (row for row in payload["calibration"]["protection_quantile_metrics"]
         if row["segment"] == "all" and row["quantile"] == chosen["quantile"]),
        None,
    )
    if policy_coverage:
        _paragraph(
            pdf, 433,
            f"The {summary['lead_weeks'] + summary['review_weeks']}-week Q{quantile} target covered "
            f"{_pct(policy_coverage['coverage'])} of {policy_coverage['n']:,} settled held-out outcomes. "
            "This diagnostic measures cumulative sales relative to the target.",
        )
    _rule(pdf, 380)

    _line(pdf, LEFT, 356, "Controls before a pilot", 12, bold=True)
    items = [
        ("Data and availability", f"The pipeline retains {audit['clean_sales_rows']:,} positive merchandise sale lines "
         f"and models {audit['full_weeks']} full weeks. Missing availability records leave stockouts and unmet historical "
         "demand unobserved. Four-week zero-sales runs are indicators for follow-up."),
        ("Ordering inputs", "Supply actual on-hand and eligible inbound units, check supplier lead time and case packs, "
         "and approve suggestions in the buying workflow. The sample snapshot assumes on-hand from recent sales."),
        ("Forecast monitoring", "Track weekly coverage and error by segment after launch. Shifts in promotions, the catalog "
         "or supplier timing can change intervals, stockout rates and the cost trade-off."),
    ]
    for index, (label, text) in enumerate(items):
        y = 333 - 65 * index
        _line(pdf, LEFT, y, label, 10, bold=True, color=ACCENT)
        _paragraph(pdf, y - 8, text, size=10)
    _line(pdf, LEFT, 135, "Source and analyst handover", 10.5, bold=True)
    _paragraph(
        pdf, 123,
        "Chen, D. (2012). Online Retail II [Dataset]. UCI Machine Learning Repository. "
        "https://doi.org/10.24432/C5CG6D. Aggregated and modeled under CC BY 4.0. "
        "See the analyst runbook, forecast diagnostics and policy table for implementation and assumptions.",
        size=9.5,
    )
    pdf.showPage()
    pdf.save()
