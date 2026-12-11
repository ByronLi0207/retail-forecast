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
BLUE = colors.HexColor("#58749c")
LEFT = 45
WIDTH = 522
MODEL_NAMES = {
    "seasonal_naive": "Seasonal naive",
    "exponential_smoothing": "Exponential smoothing",
    "gradient_boosting": "Gradient boosting",
    "trailing_mean": "Trailing four-week mean",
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


def _header(pdf, page, title, subtitle, source):
    pdf.setFillColor(INK)
    pdf.rect(0, 683, letter[0], 109, fill=1, stroke=0)
    _line(pdf, LEFT, 767, "Retail forecast", 9, bold=True, color=colors.white)
    _line(pdf, LEFT, 723, title, 29, bold=True, color=colors.white)
    _line(pdf, LEFT, 700, subtitle, 10, color=colors.HexColor("#d1e6dc"))
    _rule(pdf, 52)
    _line(pdf, LEFT, 35, source, 8, color=MUTED)
    _line(pdf, LEFT + WIDTH, 35, f"{page} / 2", 8, color=MUTED, right=True)


def _pct(value):
    return "-" if value is None else f"{value:.1%}"


def _money(value):
    return f"GBP {value:,.0f}"


def _number(value):
    return "-" if value is None else f"{value:,.2f}"


def _whole(value):
    return "-" if value is None else f"{value:,}"


def _policy_name(row):
    if row["policy"] == "baseline":
        return "Unbuffered mean"
    method = "Forecast" if row["policy"] == "forecast" else "Buffered"
    return f"{method} Q{100 * row['quantile']:g}"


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


def _tradeoff(pdf, policies, highlighted):
    x0, y0, width, height = LEFT + 55, 190, WIDTH - 74, 112
    _line(pdf, LEFT, 326, "Holding cost vs. simulated unmet sales units", 12, bold=True)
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
        buffered = row["policy"] == "buffered_baseline"
        focused = any(row is choice for choice in highlighted)
        pdf.setFillColor(ORANGE if baseline else BLUE if buffered else ACCENT)
        if baseline or buffered:
            pdf.rect(cx - 3, cy - 3, 6, 6, stroke=0, fill=1)
        else:
            pdf.circle(cx, cy, 3.1, stroke=0, fill=1)
        if focused:
            pdf.setStrokeColor(INK)
            pdf.circle(cx, cy, 5.2, stroke=1, fill=0)
    for fraction in (0, 0.5, 1):
        dollars = low_x + span_x * fraction
        pdf.setStrokeColor(RULE)
        pdf.line(x(dollars), y0 + 6, x(dollars), y0 + 10)
        pdf.setFont("Helvetica", 8)
        pdf.setFillColor(MUTED)
        pdf.drawCentredString(x(dollars), 182, _money(dollars))
    pdf.drawCentredString(x0 + width / 2, 168, "Holding cost")
    _line(pdf, LEFT + 110, 311, "Forecast", 8, bold=True, color=ACCENT)
    _line(pdf, LEFT + 172, 311, "Buffered four-week mean", 8, bold=True, color=BLUE)
    _line(pdf, LEFT + 301, 311, "Unbuffered mean", 8, bold=True, color=ORANGE)


def write_report(path: Path, payload: dict, audit: dict) -> None:
    summary = payload["summary"]
    metrics = payload["metrics"]
    policies = payload["policies"]
    baseline = next(row for row in policies if row["policy"] == "baseline")
    planning_policy = summary.get("planning_policy", "forecast")
    quantile = summary["service_quantile"]
    matched = {
        row["policy"]: row for row in policies
        if row["quantile"] == quantile and row["policy"] in {"forecast", "buffered_baseline"}
    }
    forecast, buffered = matched["forecast"], matched["buffered_baseline"]
    chosen = matched[planning_policy]
    comparator = buffered if chosen is forecast else forecast
    cheapest = min(policies, key=lambda row: row["total_cost"])
    forecast90 = next(row for row in policies if row["policy"] == "forecast" and row["quantile"] == 0.90)
    planning_model = summary.get("planning_model") or summary["model"]
    switched_model = planning_policy == "forecast" and planning_model != summary["model"]
    comparison_model = summary["model"] if planning_model == "trailing_mean" else "trailing_mean"
    benchmark = next(
        (row for row in metrics if row["model"] == comparison_model and row["segment"] == "all"),
        None,
    )
    comparison_note = ""
    if benchmark and comparison_model != planning_model:
        label = MODEL_NAMES.get(comparison_model, comparison_model)
        comparison_note = f" {label} scored {_pct(benchmark['wape'])} WAPE on these weeks."
    mixed_leads = summary.get("sku_lead_times")
    protection_label = (
        "SKU-specific" if mixed_leads else f"{summary['lead_weeks'] + summary['review_weeks']}-week"
    )
    public_source = summary.get("dataset_url") == "https://doi.org/10.24432/C5CG6D" or (
        "dataset_url" not in summary and summary["dataset"] in {"Online Retail II", "UCI Online Retail II"}
    )
    source = "UCI Online Retail II  |  Chen (2012)  |  CC BY 4.0" if public_source else summary["dataset"]

    pdf = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    pdf.setTitle("Retail forecast summary")
    dates = f"{summary['test_start']} to {summary['test_end']} (week starts)"
    cohort = f"{summary['training_skus']:,} modeled SKUs"
    if summary.get("clean_skus") is not None:
        cohort = f"{summary['training_skus']:,} of {summary['clean_skus']:,} cleaned SKUs"
    _header(pdf, 1, "Replenishment results", f"{cohort}  |  Retrospective replay  |  {dates}", source)
    demo = public_source and summary.get("run_mode") == "historical" and chosen is forecast and quantile == 0.85
    label = "CALIBRATION REPLAY" if switched_model else ("DEMO DEFAULT" if demo else "CONFIGURED")
    configured_label = f"{_policy_name(chosen).upper()} / {label}"
    decisions = (
        (configured_label, chosen),
        (_policy_name(comparator).upper(), comparator),
        ("CHEAPEST TESTED", cheapest),
    )
    _cards(
        pdf,
        [
            (
                role,
                _money(row["total_cost"]),
                f"{_policy_name(row)}  |  {_pct(row['lost_unit_rate'])} unmet"
                if role == "CHEAPEST TESTED" else f"{_pct(row['lost_unit_rate'])} simulated unmet sales units",
            )
            for role, row in decisions
        ]
    )

    _line(pdf, LEFT, 581, "Decision for the buying team", 12, bold=True)
    delta = forecast["total_cost"] - buffered["total_cost"]
    rates = forecast["lost_unit_rate"], buffered["lost_unit_rate"]
    change = (
        f" The simulated unmet sales rate difference is {_delta((rates[0] - rates[1]) * 100, ' pp')}."
        if None not in rates else ""
    )
    plan_note = (
        f"The current {protection_label} plan uses {MODEL_NAMES.get(planning_model, planning_model)} after the WAPE comparison."
        if switched_model else f"{_policy_name(chosen)} is configured for the {protection_label} purchase plan."
    )
    _paragraph(
        pdf,
        570,
        f"At matched Q{100 * quantile:g}, forecast minus buffered cost is {_delta(delta, decimals=0)} GBP.{change} {plan_note}",
    )

    _line(pdf, LEFT, 518, "Matched policy replay", 12, bold=True)
    compared = [chosen, comparator]
    for row in (cheapest, forecast90, baseline):
        if row not in compared and len(compared) < 4:
            compared.append(row)
    columns = [
        (_policy_name(row), offset, row)
        for row, offset in zip(compared, (236, 325, 422, WIDTH))
    ]
    for label, offset, _ in columns:
        _line(pdf, LEFT + offset, 496, label, 9, bold=True, right=True)
    comparisons = (
        ("SKU-weeks with a stockout", "stockout_rate", _pct),
        ("Simulated unmet sales units", "lost_units", _whole),
        ("Holding cost", "holding_cost", _money),
        ("Shortage cost", "shortage_cost", _money),
        ("Total modeled cost", "total_cost", _money),
        ("Ending on-hand units", "ending_on_hand_units", _whole),
    )
    for index, (title, key, formatter) in enumerate(comparisons):
        y = 473 - 26 * index
        _rule(pdf, y + 13)
        _line(pdf, LEFT, y, title, 10, bold=key == "total_cost")
        for _, offset, row in columns:
            _line(pdf, LEFT + offset, y, formatter(row[key]), 10, right=True)
    _tradeoff(pdf, policies, (chosen, comparator, cheapest))
    _paragraph(
        pdf, 148,
        f"Assumed rates are GBP {summary['holding_cost']:.2f} per unit-week held and GBP "
        f"{summary['shortage_cost']:.2f} per unmet unit. Modeled costs exclude procurement, ordering, "
        "and end-of-window liquidation. Policies share observed sales and opening stock. Rings mark the policies above.",
        size=10,
    )
    sensitivity = payload.get("cost_sensitivity") or summary.get("cost_sensitivity", [])
    low = next((row for row in sensitivity if row["scenario"] == "low_shortage_cost"), None)
    if low:
        low_policy = _policy_name({"policy": low["lowest_cost_policy"], "quantile": low["lowest_cost_quantile"]})
        _paragraph(
            pdf, 93,
            f"Shortage cost of GBP {low['shortage_cost_per_unit']:.2f} per unit favors {low_policy} "
            f"({_money(low['lowest_total_cost'])}). GBP {summary['shortage_cost']:.2f} favors "
            f"{_policy_name(cheapest)} ({_money(cheapest['total_cost'])}).",
            size=9.5,
        )
    pdf.showPage()

    focus = MODEL_NAMES.get(planning_model, planning_model)
    _header(pdf, 2, "Forecast reliability", f"{focus}  |  Configured planning model", source)
    _line(pdf, LEFT, 650, "Weekly observed sales, by segment", 12, bold=True)
    labels = (
        ("SKU-weeks", 172), ("WAPE", 222), ("MASE", 271), ("Coverage", 327),
        ("Upper misses", 390), ("Valid bounds", 457), ("Width (units)", 522),
    )
    for label, offset in labels:
        _line(pdf, LEFT + offset, 625, label, 8.5, bold=True, right=True)
    for index, row in enumerate(row for row in metrics if row["model"] == planning_model):
        y = 600 - 25 * index
        _rule(pdf, y + 13)
        _line(pdf, LEFT, y, SEGMENT_NAMES[row["segment"]], 10, bold=row["segment"] == "all")
        values = (
            _whole(row["n"]), _pct(row["wape"]), _number(row["mase"]), _pct(row["coverage"]),
            _pct(row.get("above_upper")), _whole(row.get("n_intervals")), _number(row["mean_width"]),
        )
        for value, (_, offset) in zip(values, labels):
            _line(pdf, LEFT + offset, y, value, 9.5, right=True)
    _paragraph(
        pdf, 493,
        "WAPE is total absolute error divided by total observed units. MASE scales errors using each SKU's "
        f"historical naive error. Coverage and above-upper misses use the SKU-weeks with valid "
        f"{summary['interval_level']:.0%} bounds. Mean width is in units.{comparison_note}",
    )
    protection_key = ("buffered_baseline_quantile_metrics" if planning_policy == "buffered_baseline"
                      else "protection_quantile_metrics")
    policy_coverage = next(
        (row for row in payload.get("calibration", {}).get(protection_key, ())
         if row["segment"] == "all" and row["quantile"] == chosen["quantile"]),
        None,
    )
    if policy_coverage:
        target = "replayed" if switched_model else "configured"
        _paragraph(
            pdf, 433,
            f"The {target} {protection_label} {_policy_name(chosen)} target covered "
            f"{_pct(policy_coverage['coverage'])} of {policy_coverage['n']:,} settled held-out outcomes. "
            "This diagnostic measures cumulative sales relative to the target.",
        )
    _rule(pdf, 380)

    _line(pdf, LEFT, 356, "Controls before a pilot", 12, bold=True)
    data_note = (
        f"The pipeline retains {audit['clean_sales_rows']:,} positive merchandise sale lines "
        if public_source else f"The input contains {audit['weekly_csv_rows']:,} weekly sales rows "
    )
    review = summary.get("review_skus", 0)
    review_weeks = summary.get("review_zero_weeks", 8)
    cutoff = summary.get("protection_end_exclusive")
    review_date = summary.get("forecast_week")
    receipt_rule = (
        f"Count receipts due strictly after the {review_date} review and before {cutoff}."
        if review_date and cutoff else f"Count only eligible receipts in the {protection_label} protection window."
    )
    if mixed_leads:
        receipt_rule = f"Count receipts due after the {review_date} review and before each SKU's protection cutoff."
    availability_note = (
        "Availability screening used the full calendar retrospectively."
        if audit.get("availability_screen") == "retrospective_full_calendar"
        else "Missing availability records leave historical stockouts unobserved."
    )
    approval_note = (
        "Offline quantities are advisory. Export approval from the latest live snapshot before buyer sign-off."
        if summary.get("run_mode") == "live"
        else "Historical scenario quantities are for analysis. Held proposals are indicative."
    )
    risk_count = summary.get("pre_arrival_risk_skus", 0)
    risk_note = ""
    if risk_count:
        risk_subject = "SKU shows" if risk_count == 1 else "SKUs show"
        risk_note = f" {risk_count:,} {risk_subject} a projected shortage before a dated receipt."
    review_note = (
        f"{review:,} SKUs triggered activity review after at least {review_weeks} trailing zero-sales weeks."
        if summary.get("run_mode") == "live"
        else f"{review:,} SKU proposals require review for at least {review_weeks} trailing zero-sales weeks."
    )
    items = [
        ("Data and activity review", data_note + f"and covers {audit['full_weeks']} full weeks. "
         f"{availability_note} {review_note}"),
        ("Order approval and receipt cutoffs", f"{approval_note} {receipt_rule}{risk_note} "
         "Check actual stock and supplier terms before ordering."),
        ("Forecast monitoring", "Track weekly coverage and error by segment after launch. Shifts in promotions, the catalog "
         "or supplier timing can change intervals, stockout rates and the cost trade-off."),
    ]
    for index, (label, text) in enumerate(items):
        y = 333 - 65 * index
        _line(pdf, LEFT, y, label, 10, bold=True, color=ACCENT)
        _paragraph(pdf, y - 8, text, size=10)
    _line(pdf, LEFT, 135, "Source and analyst handover", 10.5, bold=True)
    attribution = (
        "Chen, D. (2012). Online Retail II [Dataset]. UCI Machine Learning Repository. "
        "https://doi.org/10.24432/C5CG6D. Aggregated and modeled under CC BY 4.0. "
        if public_source else "Source: weekly sales provided by the analyst. The input checksum is in the run audit. "
    )
    _paragraph(
        pdf, 123,
        attribution + "See the analyst runbook, forecast diagnostics and policy table for implementation and assumptions.",
        size=9.5,
    )
    pdf.showPage()
    pdf.save()
