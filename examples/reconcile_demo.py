"""Run the two-system reconciliation on the bundled theLook sample.

Reads demo-data/thelook/*.csv, writes demo-output/reconcile-*.{json,html}.
No network or cloud calls. See docs/RECONCILE_DEMO.md for what the data is.
"""
import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path

from cyrus_reconcile.engine import build_bundle
from cyrus_reconcile.report import render_html

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "demo-data" / "thelook"
DEMO_TIMESTAMP = "2026-12-09T00:45:00Z"
NOTE = (
    "Demonstration build on a public practice dataset (theLook eCommerce, a fictitious retailer). "
    "Not client data. The unit-number mismatch is a property of how this dataset was generated; "
    "in a real operation it is the kind of gap a pick or scan error causes."
)


def read_sources():
    return (DATA / "sales_system.csv").read_bytes(), (DATA / "warehouse_system.csv").read_bytes()


def _rows(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def _csv(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def _shift(value, seconds):
    moved = datetime.fromisoformat(value.replace("Z", "+00:00")) + timedelta(seconds=seconds)
    return moved.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plant_errors(sales_csv, warehouse_csv):
    """Return altered copies of both files plus the exact exceptions they must produce.

    Pairs are found here by product and timestamp, independently of the engine.
    """
    sales, warehouse = _rows(sales_csv), _rows(warehouse_csv)
    unit_for = {(row["product_id"], row["sold_at"]): row for row in warehouse}
    pairs = [(line, unit_for[(line["product_id"], line["ordered_at"])]) for line in sales]

    drop_units = {pairs[i][1]["inventory_item_id"] for i in (5, 40, 90)}
    drop_sales = {pairs[i][0]["order_item_id"] for i in (10, 70)}
    for i in (20, 100):                      # two hours late: outside the window
        pairs[i][1]["sold_at"] = _shift(pairs[i][1]["sold_at"], 7200)
    pairs[60][1]["sold_at"] = _shift(pairs[60][1]["sold_at"], 120)   # inside the window
    pairs[50][0]["inventory_item_id"] = pairs[50][1]["inventory_item_id"]  # corrected unit
    double = dict(pairs[30][0])
    double["order_item_id"] = str(max(int(line["order_item_id"]) for line in sales) + 1)

    new_sales = [line for line in sales if line["order_item_id"] not in drop_sales] + [double]
    new_warehouse = [unit for unit in warehouse if unit["inventory_item_id"] not in drop_units]
    ids = lambda picks, side, key: sorted(int(pairs[i][side][key]) for i in picks)
    expected = {
        "SALES_ONLY": ids((5, 40, 90, 20, 100), 0, "order_item_id"),
        "WAREHOUSE_ONLY": ids((10, 70, 20, 100), 1, "inventory_item_id"),
        "AMBIGUOUS": sorted([int(pairs[30][0]["order_item_id"]), int(double["order_item_id"])]),
        "SAME_UNIT": ids((50,), 0, "order_item_id"),
        "STILL_MATCHED_IN_WINDOW": ids((60,), 0, "order_item_id"),
    }
    return _csv(new_sales), _csv(new_warehouse), expected


def planted_check(bundle, expected):
    found = {kind: [] for kind in ("SALES_ONLY", "WAREHOUSE_ONLY", "AMBIGUOUS")}
    for item in bundle["exceptions"]:
        if item["type"] in found:
            found[item["type"]].append(item.get("orderItemId", item.get("warehouseUnitId")))
    rule = {match["orderItemId"]: match["rule"] for match in bundle["matches"]}
    labels = [
        ("SALES_ONLY", "In sales, missing from warehouse (3 deleted units, 2 times moved 2 hours)", found["SALES_ONLY"]),
        ("WAREHOUSE_ONLY", "In warehouse, missing from sales (2 deleted lines, 2 times moved 2 hours)", found["WAREHOUSE_ONLY"]),
        ("AMBIGUOUS", "Sale entered twice", found["AMBIGUOUS"]),
        ("SAME_UNIT", "Unit number corrected, should match on Rule 1",
         [line for line, number in rule.items() if number == 1]),
        ("STILL_MATCHED_IN_WINDOW", "Time moved 2 minutes, should still match",
         [line for line in expected["STILL_MATCHED_IN_WINDOW"] if rule.get(line) == 2]),
    ]
    rows = [{"key": key, "label": label, "expected": expected[key], "found": sorted(values)}
            for key, label, values in labels]
    return {"passed": all(row["expected"] == row["found"] for row in rows), "rows": rows}


def main():
    sales_csv, warehouse_csv = read_sources()
    bundle = build_bundle(sales_csv=sales_csv, warehouse_csv=warehouse_csv, generated_at_utc=DEMO_TIMESTAMP)
    planted_sales, planted_warehouse, expected = plant_errors(sales_csv, warehouse_csv)
    planted = build_bundle(
        sales_csv=planted_sales, warehouse_csv=planted_warehouse, generated_at_utc=DEMO_TIMESTAMP,
        sales_name="sales_system.planted.csv", warehouse_name="warehouse_system.planted.csv",
    )
    check = planted_check(planted, expected)

    output = ROOT / "demo-output"
    output.mkdir(exist_ok=True)
    report = {"demoOnly": True, "publicPracticeData": True, "storageWritten": False,
              "bundle": bundle, "plantedErrorCheck": check, "plantedValidation": planted["validation"]}
    (output / "reconcile-output.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (output / "reconcile-report.html").write_text(render_html(bundle, check, NOTE), encoding="utf-8")
    print(json.dumps({"validation": bundle["validation"], "plantedValidation": planted["validation"],
                      "plantedCheckPassed": check["passed"]}, indent=2))
    if not check["passed"]:
        raise SystemExit("planted-error check failed")


if __name__ == "__main__":
    main()
