"""Write the per-SKU assortment plan for a colleague to review."""

from .publish import LEAD_TIME_PLAN_CSV


STATUS_LABELS = {
    "hold": "On hold",
    "no_order": "No order needed",
    "scenario_ready": "Historical scenario",
    "ready_for_approval": "Ready for review",
}
HOLD_LABELS = {
    "assumed_stock": "No dated stock count",
    "unverified_snapshot": "Stock date needs checking",
    "unverified_receipts": "Open receipts need checking",
    "unreconciled_receipts": "Unmatched open receipts",
    "unverified_availability": "Recent availability needs checking",
    "thin_calibration": "Too little forecast history",
    "activity_review": "Item activity needs checking",
}


def write_lead_time_plan(directory, plan, lead_times, summary):
    keys = lead_times.set_index("sku").reindex(plan["sku"])
    report = plan.assign(
        source_sku=keys["source_sku"].to_numpy(),
        storecode=keys["storecode"].to_numpy() if "storecode" in keys else "",
        itemno=keys["itemno"].to_numpy() if "itemno" in keys else "",
        review_week=summary["forecast_week"],
        on_hand=plan["on_hand"].astype("Int64").where(plan["inventory_source"].eq("provided")),
        units_per_pack=plan["pack_size"] if "pack_size" in plan else 1,
        minimum_units=plan["minimum_order_quantity"] if "minimum_order_quantity" in plan else 0,
        status=plan["order_status"].map(STATUS_LABELS),
        hold_reason=plan["hold_reasons"].map(lambda reasons: ", ".join(HOLD_LABELS[reason] for reason in reasons)),
        batch_id=summary["run_id"],
        approval_expiry=summary["approval_expires_at"],
    )
    columns = {
        "source_sku": "SKU",
        "storecode": "Store",
        "itemno": "Item number",
        "review_week": "Review week",
        "lead_weeks": "Lead time (weeks)",
        "protection_weeks": "Protection (weeks)",
        "protection_end_exclusive": "Protection ends before",
        "new_order_due_week": "New order due",
        "target_stock": "Stock target (units)",
        "on_hand": "On hand (units)",
        "on_order": "Open receipts counted (units)",
        "short_before_new_order_units": "Cumulative shortage before new order arrives (units)",
        "first_shortage_week": "First shortage week",
        "shortage_units": "Short in first shortage week (units)",
        "next_receipt_week": "Next open receipt",
        "order_quantity": "Suggested order (units)",
        "units_per_pack": "Units per pack",
        "minimum_units": "Minimum order (units)",
        "status": "Status",
        "hold_reason": "Hold reason",
        "batch_id": "Batch ID",
        "approval_expiry": "Approval expires (UTC)",
    }
    if "first_shortage_date" in report:
        columns["first_shortage_date"] = "First shortage date"
    report = report[list(columns)].rename(columns=columns)
    populated = (report.notna() & report.ne("")).any()
    report.loc[:, populated].to_csv(directory / LEAD_TIME_PLAN_CSV, index=False, encoding="utf-8-sig")
