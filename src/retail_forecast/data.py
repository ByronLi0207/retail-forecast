"""Validate sales inputs and build a weekly panel with an auditable cohort."""

import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
from pathlib import Path
import unicodedata

import numpy as np
import pandas as pd

FIELDS = ["Invoice", "StockCode", "Description", "Quantity", "InvoiceDate", "Price"]
RENAME = dict(zip(FIELDS, ("invoice", "sku", "description", "units", "date", "price")))
MAX_PRICE_GBP = 1_000
MAX_ON_HAND_UNITS = 999_999_999
MAX_INBOUND_UNITS = 4 * MAX_ON_HAND_UNITS
SEGMENTS = ("high_volume", "long_tail", "intermittent")


@dataclass
class PreparedData:
    panel: pd.DataFrame
    catalog: pd.DataFrame
    audit: dict
    exclusions: pd.DataFrame


def read_workbook(path: Path) -> pd.DataFrame:
    """Load both published sheets while excluding all customer fields."""
    sheets = pd.read_excel(
        path,
        sheet_name=None,
        engine="calamine",
        usecols=FIELDS,
        dtype={"Invoice": "string", "StockCode": "string", "Description": "string"},
    )
    early, late = sheets["Year 2009-2010"], sheets["Year 2010-2011"]
    first_overlap = late["InvoiceDate"].min()
    last_overlap = early["InvoiceDate"].max()
    early_copy = early["InvoiceDate"].ge(first_overlap)
    late_copy = late["InvoiceDate"].le(last_overlap)
    early_overlap = early.loc[early_copy].sort_values(FIELDS).reset_index(drop=True)
    late_overlap = late.loc[late_copy].sort_values(FIELDS).reset_index(drop=True)
    if not early_overlap.equals(late_overlap):
        raise ValueError("The workbook sheets disagree on their published date overlap.")
    joined = pd.concat([early.loc[~early_copy], late], ignore_index=True).rename(columns=RENAME)
    joined.attrs["overlap_rows_removed"] = len(early_overlap)
    return joined


def clean_invoice_lines(raw: pd.DataFrame) -> tuple:
    """Remove non-sales rows using ordered, mutually exclusive rejection reasons."""
    date = pd.to_datetime(raw["date"], errors="coerce")
    invoice = raw["invoice"].astype("string").str.strip().str.upper()
    sku = raw["sku"].astype("string").str.strip().str.upper()
    units = pd.to_numeric(raw["units"], errors="coerce")
    price = pd.to_numeric(raw["price"], errors="coerce")
    rules = {
        "invalid_date": date.isna(),
        "cancellation_or_return": invoice.str.startswith("C", na=False) | units.lt(0),
        "non_merchandise_code": ~(
            invoice.str.fullmatch(r"[0-9]{6}", na=False)
            & sku.str.fullmatch(r"[0-9]{5}[A-Z]{0,4}", na=False)
        ),
        "invalid_quantity": ~np.isfinite(units) | units.le(0) | units.mod(1).ne(0),
        "invalid_price": ~np.isfinite(price) | price.le(0) | price.gt(MAX_PRICE_GBP),
    }
    reject = pd.Series(False, index=raw.index)
    overlap = raw.attrs.get("overlap_rows_removed", 0)
    audit = {"raw_rows": len(raw) + overlap, "overlap_rows_removed": overlap, "rows_after_sheet_overlap": len(raw)}
    for reason, mask in rules.items():
        matched = mask.fillna(True) & ~reject
        audit[reason] = int(matched.sum())
        reject |= matched
    keep = ~reject
    sales = pd.DataFrame(
        {
            "sku": sku[keep],
            "description": raw.loc[keep, "description"],
            "units": units[keep].astype("int64"),
            "date": date[keep],
        }
    )
    audit["clean_sales_rows"] = len(sales)
    return sales, audit


def _description(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    if any(character in text for character in ("@", "/", "\\")):
        return ""
    return " ".join(text.split()).title()[:100]


def read_csv_fields(
    path: Path, fields: tuple[str, ...], label: str, *, optional_fields: tuple[str, ...] = (),
    preserve_sku: bool = False, compact_headers: bool = False, skip_empty_records: bool = False,
    header_aliases: dict[str, str] | None = None, expected_columns: str | None = None,
) -> pd.DataFrame:
    """Read the declared columns and keep physical line locations for validation."""
    def header_key(name: str) -> str:
        name = name.strip().lower()
        return "".join(name.split()) if compact_headers else name

    content = path.read_bytes()
    location = f"{label} CSV ({path.name})"
    required = {header_key(name): name for name in fields}
    expected_columns = expected_columns or ", ".join(fields)
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        prefix = exc.object[:exc.start].replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        line = prefix.count(b"\n") + 1
        column = len(prefix.rsplit(b"\n", 1)[-1].decode("utf-8")) + 1
        raise ValueError(f"{location}, line {line}, character column {column}: use UTF-8 encoding.") from exc

    header = None
    positions = []
    unnamed_positions = []
    rows = []
    lines = []
    source = StringIO(decoded, newline="")
    reader = csv.reader(source, strict=True, skipinitialspace=True)
    while True:
        line = reader.line_num + 1
        start = source.tell()
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            raise ValueError(f"{location}, line {line}: invalid CSV record ({exc}).") from exc
        if not row or (len(row) == 1 and not decoded[start:source.tell()].strip()):
            continue
        if skip_empty_records and not any(value.strip() for value in row):
            continue
        if header is None:
            header_line = line
            header = [header_key(name) for name in row]
            if header_aliases:
                exact_headers = set(header)
                for position, name in enumerate(header):
                    target = header_aliases.get(" ".join(name.split()))
                    if target is not None and target not in exact_headers:
                        header[position] = target
            seen = {}
            for position, name in enumerate(header):
                if name and name in seen:
                    if header_aliases and name not in exact_headers:
                        first = seen[name]
                        raise ValueError(
                            f"{location}, line {line}, column {position + 1} ({row[position].strip()!r}): "
                            f"Both this header and column {first + 1} ({row[first].strip()!r}) map to {name!r}. "
                            f"Keep only one alias or add a single {name!r} header."
                        )
                    raise ValueError(f"{location}, line {line}, column {name!r}: duplicate header.")
                seen[name] = position
            missing = [name for key, name in required.items() if key not in header]
            if missing:
                raise ValueError(
                    f"{location}, line {line}: missing required columns: {', '.join(missing)}. "
                    f"Add them to the comma-separated header. Expected columns: {expected_columns}."
                )
            positions = [position for position, name in enumerate(header) if name in required or name in optional_fields]
            unnamed_positions = [position for position, name in enumerate(header) if not name]
            if header_aliases:
                source_columns = {header[position]: row[position].strip() for position in positions}
            continue
        if len(row) != len(header):
            column = repr(header[len(row)]) if len(row) < len(header) else len(header) + 1
            detail = " Put numbers with thousands separators in double quotes." if len(row) > len(header) else ""
            raise ValueError(
                f"{location}, line {line}, column {column}: record {len(rows) + 2} "
                f"must have {len(header)} fields, found {len(row)}.{detail}"
            )
        for position in unnamed_positions:
            if row[position].strip():
                raise ValueError(
                    f"{location}, line {line}, column {position + 1}: value under an unnamed header. "
                    "Name the column if it is intentional. Put numbers with thousands separators in double quotes."
                )
        rows.append([row[position] for position in positions])
        lines.append(line)
    if header is None:
        raise ValueError(
            f"{location}, line 1: missing CSV header. Add a comma-separated header row. "
            f"Expected columns: {expected_columns}."
        )

    frame = pd.DataFrame(rows, columns=[header[position] for position in positions], dtype="string")
    # Pandas copies attrs during column operations. Keep the line numbers in an array-backed index.
    frame.attrs.update(
        sha256=sha256(content).hexdigest(), _csv_context=(location, pd.Index(lines, dtype="int64")),
        _csv_header_line=header_line,
    )
    if header_aliases:
        frame.attrs["source_columns"] = source_columns
    if "sku" in frame:
        codes = frame["sku"].str.strip()
        _validate_csv_column(
            frame["sku"], ~codes.str.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}"),
            "Use 1 to 40 ASCII letters, digits, dots, underscores or hyphens for a SKU beginning with a letter or digit.",
        )
        frame["sku"] = codes.str.upper()
        if preserve_sku:
            frame["source_sku"] = codes
    return frame


def _validate_csv_column(values: pd.Series, invalid: pd.Series, problem: str) -> None:
    if invalid.any():
        context = values.attrs.get("_csv_context")
        if context is None:
            raise ValueError(f"{values.name}: {problem}")
        location, lines = context
        column = values.name
        source_column = values.attrs.get("source_columns", {}).get(column)
        if source_column and source_column.lower() != column:
            column = source_column
        raise ValueError(f"{location}, line {lines[invalid.idxmax()]}, column {column!r}: {problem}")


def _finish_csv(frame: pd.DataFrame) -> pd.DataFrame:
    frame.attrs.pop("_csv_context")
    frame.attrs.pop("_csv_header_line")
    return frame


COMMON_DATE_HINT = (
    "Use YYYY-MM-DD, YYYY/MM/DD or US MM/DD/YYYY (month/day/year). Convert day-first dates to YYYY-MM-DD."
)
DAY_FIRST_DATE_HINT = "Use YYYY-MM-DD, YYYY/MM/DD or DD/MM/YYYY (day/month/year)."
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WEEK_ANCHORS = tuple(day[:3].lower() for day in WEEKDAYS)


def _calendar_dates(values: pd.Series, *, common_dates: bool = False, day_first: bool = False) -> pd.Series:
    text = values.str.strip()
    dates = pd.to_datetime(text, format="%Y-%m-%d", errors="coerce")
    if common_dates:
        dates = dates.where(text.str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"))
        for pattern, date_format in (
            (r"[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}", "%Y/%m/%d"),
            (r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}", "%d/%m/%Y" if day_first else "%m/%d/%Y"),
        ):
            dates = dates.fillna(pd.to_datetime(text.where(text.str.fullmatch(pattern)), format=date_format, errors="coerce"))
    return dates


def _monday_dates(
    values: pd.Series, *, common_dates: bool = False, week_anchor: str = "mon", day_first: bool = False,
) -> pd.Series:
    """Validate weekday labels and return Mondays in the same calendar weeks."""
    if week_anchor not in WEEK_ANCHORS:
        raise ValueError(f"Choose a sales week anchor from {', '.join(WEEK_ANCHORS)}.")
    weekday = WEEK_ANCHORS.index(week_anchor)
    day = WEEKDAYS[weekday]
    dates = _calendar_dates(values, common_dates=common_dates, day_first=day_first)
    invalid = dates.dt.dayofweek.ne(weekday)
    if common_dates:
        date_hint = DAY_FIRST_DATE_HINT if day_first else COMMON_DATE_HINT
        hint = f"Use a {day}. {date_hint}"
        if invalid.any() and pd.isna(dates.at[invalid.idxmax()]):
            earliest = pd.Timestamp.min.ceil("D").date()
            latest = pd.Timestamp.max.floor("D").date()
            hint += f" Supported calendar dates run from {earliest} through {latest}. Check the year in the source export."
    else:
        hint = f"Use a {day} in YYYY-MM-DD format."
        invalid |= ~values.str.strip().str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
    _validate_csv_column(values, invalid, hint)
    if weekday:
        offset = pd.Timedelta(days=weekday)
        _validate_csv_column(
            values, dates.lt(pd.Timestamp.min.ceil("D") + offset),
            "This date is too early to map to a supported Monday. Check the year in the source export.",
        )
        dates = dates - offset
    return dates


def _unit_counts(values: pd.Series) -> pd.Series:
    text = values.str.strip()
    valid = text.str.fullmatch(r"(?:[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})")
    _validate_csv_column(
        values, ~valid, "Use nonnegative whole units of at most nine digits, with correctly grouped thousands. "
        "Fill in blank counts with confirmed values.",
    )
    return text.str.replace(",", "", regex=False).astype("int64")


def read_availability(path: Path, *, common_dates: bool = False) -> pd.DataFrame:
    """Read confirmed unavailable SKU-weeks. A row asserts an incomplete sales opportunity."""
    frame = read_csv_fields(path, ("sku", "week"), "Availability")
    return _finish_csv(frame.assign(week=_monday_dates(frame["week"], common_dates=common_dates)).drop_duplicates())


def read_weekly_availability(path: Path, *, common_dates: bool = False) -> pd.DataFrame:
    """Read explicit availability evidence for individual SKU-weeks."""
    frame = read_csv_fields(path, ("sku", "week", "status"), "Weekly availability")
    frame["week"] = _monday_dates(frame["week"], common_dates=common_dates)
    frame["status"] = frame["status"].str.strip().str.lower()
    if not frame["status"].isin(("available", "unavailable")).all():
        raise ValueError("Weekly availability status must be available or unavailable.")
    if frame.duplicated(["sku", "week"]).any():
        raise ValueError("Weekly availability needs one status per SKU and week.")
    return _finish_csv(frame)


def read_activity_dispositions(path: Path, *, common_dates: bool = False) -> pd.DataFrame:
    """Read the buyer's decision for each zero-sales activity review."""
    fields = ("sku", "as_of", "decision", "reason")
    frame = read_csv_fields(path, fields, "Activity dispositions")
    frame["as_of"] = _monday_dates(frame["as_of"], common_dates=common_dates).dt.strftime("%Y-%m-%d")
    frame["decision"] = frame["decision"].str.strip().str.lower()
    frame["reason"] = frame["reason"].str.strip()
    if frame["sku"].duplicated().any():
        raise ValueError("Activity dispositions need one decision per SKU.")
    if not frame["decision"].isin(("confirm_active", "keep_on_hold")).all() or frame["reason"].eq("").any():
        raise ValueError("Activity dispositions require confirm_active or keep_on_hold and a nonblank reason.")
    return _finish_csv(frame)


def read_inventory(path: Path, *, retain_locations: bool = False, common_dates: bool = False) -> pd.DataFrame:
    frame = read_csv_fields(path, ("sku", "as_of", "on_hand"), "Inventory")
    _validate_csv_column(frame["sku"], frame["sku"].duplicated(), "Inventory CSV needs unique SKUs.")
    frame = frame.assign(as_of=_monday_dates(frame["as_of"], common_dates=common_dates), on_hand=_unit_counts(frame["on_hand"]))
    return frame if retain_locations else _finish_csv(frame)


def read_inbound(path: Path, *, retain_locations: bool = False, common_dates: bool = False) -> pd.DataFrame:
    frame = read_csv_fields(
        path, ("sku", "units"), "Inbound", optional_fields=("due_week", "expected_date", "expecteddate"),
        compact_headers=True, skip_empty_records=True,
    )
    date_columns = [name for name in ("due_week", "expected_date", "expecteddate") if name in frame]
    if len(date_columns) != 1:
        location, _ = frame.attrs["_csv_context"]
        line = frame.attrs["_csv_header_line"]
        raise ValueError(f"{location}, line {line}, column 'due_week': supply either due_week or expected_date.")
    column = date_columns[0]
    if column != "due_week":
        dates = _calendar_dates(frame[column], common_dates=True)
        _validate_csv_column(frame[column], dates.isna(), "Use YYYY-MM-DD, YYYY/MM/DD or MM/DD/YYYY.")
        duplicate_hint = "Use one row per SKU and expected date. Sum receipts due on the same date."
    else:
        dates = _monday_dates(frame[column], common_dates=common_dates)
        duplicate_hint = "Inbound CSV needs one row per SKU and due week. Sum receipts due in the same week."
    frame[column] = dates
    frame["units"] = _unit_counts(frame["units"])
    _validate_csv_column(
        frame[column], frame.duplicated(["sku", column]), duplicate_hint,
    )
    if column == "expecteddate":
        frame = frame.rename(columns={column: "expected_date"})
    return frame if retain_locations else _finish_csv(frame)


def read_ordering_constraints(path: Path, *, retain_locations: bool = False) -> pd.DataFrame:
    """Read supplier pack sizes and minimum order quantities in units."""
    fields = ("sku", "pack_size", "minimum_order_quantity")
    frame = read_csv_fields(path, fields, "Ordering constraints")
    _validate_csv_column(frame["sku"], frame["sku"].duplicated(), "Use one ordering rule per SKU.")
    packs = _unit_counts(frame["pack_size"])
    _validate_csv_column(frame["pack_size"], packs.eq(0), "Pack size must be at least 1 unit.")
    minimums = _unit_counts(frame["minimum_order_quantity"])
    frame = frame.assign(pack_size=packs, minimum_order_quantity=minimums)
    return frame if retain_locations else _finish_csv(frame)


def read_sku_lead_times(path: Path) -> pd.DataFrame:
    """Read one whole-week lead time and optional source keys per SKU."""
    frame = read_csv_fields(
        path, ("sku", "lead_weeks"), "SKU lead times", optional_fields=("storecode", "itemno"), preserve_sku=True,
    )
    _validate_csv_column(frame["sku"], frame["sku"].duplicated(), "Use one lead time per SKU.")
    weeks = frame["lead_weeks"].str.strip()
    _validate_csv_column(frame["lead_weeks"], ~weeks.str.fullmatch("[1-4]"), "Use a whole lead time from one to four weeks.")
    frame["lead_weeks"] = weeks.astype("int64")
    for column in ("storecode", "itemno"):
        if column in frame:
            ids = frame[column].str.strip()
            _validate_csv_column(
                frame[column], ~ids.str.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9._-]{0,39})?"),
                "Use an identifier with up to 40 letters, digits, dots, underscores or hyphens, starting with a letter or digit.",
            )
            frame[column] = ids
    return frame


def read_weekly_sales(
    path: Path, *, common_dates: bool = False, week_anchor: str = "mon", require_forecast_week: bool = False,
) -> pd.DataFrame:
    """Read a complete Monday-starting SKU panel, with explicit zero-sale weeks."""
    frame = read_csv_fields(
        path, ("sku", "week", "units"), "Weekly sales",
        header_aliases={
            "item #": "sku", "item no": "sku", "itemno": "sku", "item number": "sku",
            "week ending": "week", "week start": "week", "weekstart": "week",
            "qty sold": "units", "quantity sold": "units", "netsalesea": "units",
        },
    )
    if frame.empty:
        location, _ = frame.attrs["_csv_context"]
        line = frame.attrs["_csv_header_line"]
        sku_column = frame.attrs["source_columns"]["sku"]
        raise ValueError(
            f"{location}, line {line}, column {sku_column!r}: Add weekly sales data rows below this header."
        )
    sales = frame.assign(
        week=_monday_dates(frame["week"], common_dates=common_dates, week_anchor=week_anchor),
        units=_unit_counts(frame["units"]),
    )
    weekday = WEEK_ANCHORS.index(week_anchor)
    day = WEEKDAYS[weekday]
    offset = pd.Timedelta(days=weekday)
    if require_forecast_week:
        latest_week = pd.Timestamp.max.floor("D") - pd.Timedelta(weeks=1)
        latest_week -= pd.Timedelta(days=latest_week.dayofweek)
        latest_label = (latest_week + offset).date()
        _validate_csv_column(
            sales["week"], sales["week"].gt(latest_week),
            f"Use a {day} no later than {latest_label} so the forecast review week is in range. "
            "Check the year in the source export.",
        )
    _validate_csv_column(
        sales["week"], sales.duplicated(["sku", "week"]),
        f"Weekly sales CSV contains a duplicate SKU and week. Keep one row per SKU and {day} label. "
        "Combine sales totals if the rows represent separate locations.",
    )
    weeks = pd.DatetimeIndex(sales["week"].unique()).sort_values()
    missing_weeks = pd.date_range(weeks[0], weeks[-1], freq="W-MON").difference(weeks)
    if len(missing_weeks):
        missing_week = missing_weeks[0]
        next_week = weeks[weeks.searchsorted(missing_week)]
        _validate_csv_column(
            sales["week"], sales["week"].eq(next_week),
            f"Week {(missing_week + offset).date()} is missing before this date. "
            f"Add a row for every SKU with that {day} label.",
        )
    if len(sales) != len(weeks) * sales["sku"].nunique():
        week_counts = sales.groupby("sku", sort=False)["week"].size()
        sku = week_counts.index[week_counts.lt(len(weeks))][0]
        same_sku = sales["sku"].eq(sku)
        missing_week = weeks.difference(sales.loc[same_sku, "week"])[0]
        _validate_csv_column(
            sales["week"], same_sku,
            f"SKU {sku} is missing week {(missing_week + offset).date()}. Add that row with the {day} label. "
            "Enter 0 only if there were no sales.",
        )
    return _finish_csv(sales)


def _pick_cohort(initial: pd.DataFrame, weeks: pd.DatetimeIndex, limit: int) -> tuple:
    history = initial.groupby("sku", sort=True, observed=True).agg(
        units_in_selection=("units", "sum"), sale_weeks=("week", "size"), first_sale=("week", "min")
    )
    rank = history.loc[(history["sale_weeks"] >= 6) & (history["first_sale"] <= weeks[7])].reset_index()
    rank = rank.sort_values(["units_in_selection", "sku"], ascending=[False, True]).reset_index(drop=True)
    intermittent = rank["sale_weeks"] * 2 <= len(weeks)
    regular = rank.loc[~intermittent]
    high_volume = regular.index[:int(np.ceil(len(regular) / 5))]
    rank["segment"] = "long_tail"
    rank.loc[high_volume, "segment"] = "high_volume"
    rank.loc[intermittent, "segment"] = "intermittent"
    chosen = []
    for segment in SEGMENTS:
        candidates = rank.loc[rank["segment"] == segment]
        if segment == "high_volume" or len(candidates) <= limit:
            chosen.append(candidates.head(limit))
        else:
            sample_indices = np.linspace(0, len(candidates) - 1, limit, dtype=int)
            chosen.append(candidates.iloc[sample_indices])
    return pd.concat(chosen).sort_index(), history, rank.set_index("sku")["segment"]


def prepare_data(
    raw: pd.DataFrame,
    *,
    calibration_weeks: int = 16,
    test_weeks: int = 16,
    skus_per_segment: int = 80,
    availability: pd.DataFrame = None,
) -> PreparedData:
    """Freeze the cohort from the initial period, then build a common weekly grid."""
    dates = pd.to_datetime(raw["date"], errors="coerce").dropna()
    if dates.empty:
        raise ValueError("The input contains no valid dates.")
    first = dates.min().normalize()
    last = dates.max().normalize()
    starts = pd.date_range(first, last - pd.Timedelta(days=6), freq="W-MON")
    sales, audit = clean_invoice_lines(raw)
    sales["week"] = sales["date"].dt.to_period("W-SUN").dt.start_time
    full = sales.loc[sales["week"].isin(starts)]
    weekly = full.groupby(["sku", "week"], observed=True)["units"].sum().reset_index()
    audit.update(full_week_sales_rows=len(full), partial_week_sales_rows=len(sales) - len(full))
    return _build_panel(weekly, full, starts, audit, calibration_weeks, test_weeks, skus_per_segment, availability)


def prepare_weekly_sales(
    sales: pd.DataFrame,
    *,
    calibration_weeks: int = 16,
    test_weeks: int = 16,
    skus_per_segment: int = 80,
    availability: pd.DataFrame = None,
) -> PreparedData:
    """Apply the same training-only cohort and calendar rules to validated weekly input."""
    starts = pd.DatetimeIndex(sales["week"].unique()).sort_values()
    audit = {"weekly_csv_rows": len(sales), "full_week_sales_rows": len(sales), "partial_week_sales_rows": 0}
    return _build_panel(sales, None, starts, audit, calibration_weeks, test_weeks, skus_per_segment, availability)


def _build_panel(weekly, sale_lines, starts, audit, calibration_weeks, test_weeks, skus_per_segment, availability):
    if calibration_weeks < 4 or test_weeks < 4 or skus_per_segment < 1:
        raise ValueError("Use at least four calibration and test weeks and one SKU per segment.")
    cutoff = len(starts) - calibration_weeks - test_weeks
    if cutoff < 16:
        required_weeks = 16 + calibration_weeks + test_weeks
        raise ValueError(
            f"Sales history contains {len(starts)} full weeks. This run needs at least {required_weeks} "
            f"weeks (16 training, {calibration_weeks} calibration, {test_weeks} test). "
            "Add earlier complete weeks and rerun."
        )
    initial = weekly.loc[(weekly["week"] < starts[cutoff]) & weekly["units"].gt(0)]
    cohort, training_history, segments = _pick_cohort(initial, starts[:cutoff], skus_per_segment)
    availability_rows = 0
    quarantined = set()
    if availability is not None:
        known_skus = set(weekly["sku"])
        unknown = sorted(set(availability["sku"]) - known_skus)
        if unknown:
            raise ValueError(f"Availability contains {len(unknown)} unknown SKU codes: {', '.join(unknown[:10])}.")
        outside = availability.loc[~availability["week"].isin(starts), "week"].drop_duplicates().sort_values()
        if not outside.empty:
            dates = ", ".join(outside.head(10).dt.strftime("%Y-%m-%d"))
            raise ValueError(f"Availability contains {len(outside)} weeks outside the full sales calendar: {dates}.")
        availability_rows = len(availability)
        excluded = cohort["sku"].isin(availability["sku"])
        quarantined = set(cohort.loc[excluded, "sku"])
        cohort = cohort.loc[~excluded]
    if cohort.empty:
        if quarantined:
            raise ValueError(
                "Availability screening excluded every selected SKU. "
                "Check the unavailable SKU-weeks or supply sales history for more eligible items."
            )
        raise ValueError(
            "No SKU has enough positive sales history. Supply sales history for at least one SKU "
            "with a sale in the first eight training weeks and at least six weeks with positive sales during training."
        )

    catalog = cohort.assign(
        description="" if sale_lines is None else cohort["sku"].map(
            _training_descriptions(sale_lines, starts[cutoff], cohort["sku"])
        ).fillna("")
    ).reset_index(drop=True)

    exclusions = pd.DataFrame({"sku": sorted(set(weekly["sku"]) - set(cohort["sku"]))})
    exclusions["training_sale_weeks"] = exclusions["sku"].map(training_history["sale_weeks"]).fillna(0).astype(int)
    exclusions["segment"] = exclusions["sku"].map(segments)
    exclusions["reason"] = "segment_cap"
    exclusions.loc[exclusions["segment"].isna(), "reason"] = "late_first_sale"
    exclusions.loc[exclusions["training_sale_weeks"].lt(6), "reason"] = "insufficient_positive_history"
    exclusions.loc[exclusions["sku"].isin(quarantined), "reason"] = "confirmed_unavailability"
    exclusions = exclusions[["sku", "reason", "training_sale_weeks", "segment"]]

    index = pd.MultiIndex.from_product([catalog["sku"], starts], names=["sku", "week"])
    panel = weekly.set_index(["sku", "week"])[["units"]].reindex(index, fill_value=0).reset_index()
    panel["segment"] = panel["sku"].map(catalog.set_index("sku")["segment"])
    zero = panel["units"].eq(0)
    run = (~zero).groupby(panel["sku"]).cumsum()
    panel["zero_sales_run_weeks"] = zero.groupby([panel["sku"], run]).cumsum().astype(int)
    audit.update(
        first_full_week=starts[0].date().isoformat(),
        last_full_week=starts[-1].date().isoformat(),
        selection_end=starts[cutoff - 1].date().isoformat(),
        full_weeks=len(starts),
        clean_merchandise_skus=int(weekly["sku"].nunique()),
        modeled_skus=len(catalog),
        verified_unavailable_rows=availability_rows,
        availability_screen="retrospective_full_calendar" if availability is not None else "none",
        quarantined_skus=len(quarantined),
        excluded_skus=len(exclusions),
        exclusions_by_reason={
            reason: int(count) for reason, count in exclusions["reason"].value_counts().sort_index().items()
        },
        skus_per_segment_cap=skus_per_segment,
        zero_sales_sku_weeks=int(zero.sum()),
        weeks_in_zero_run_at_least_four=int(panel["zero_sales_run_weeks"].ge(4).sum()),
        segment_counts={key: int(catalog["segment"].eq(key).sum()) for key in SEGMENTS},
    )
    return PreparedData(panel, catalog, audit, exclusions)


def _training_descriptions(sale_lines, cutoff, skus):
    mask = (sale_lines["week"] < cutoff) & sale_lines["sku"].isin(skus)
    labels = sale_lines.loc[mask, ["sku", "description"]].dropna().copy()
    labels["description"] = labels["description"].map(_description)
    return (
        labels.loc[labels["description"].ne("")]
        .groupby(["sku", "description"], observed=True).size().rename("count").reset_index()
        .sort_values(["sku", "count", "description"], ascending=[True, False, True])
        .drop_duplicates("sku")
        .set_index("sku")["description"]
    )
