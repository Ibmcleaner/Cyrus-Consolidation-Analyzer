from hashlib import sha256
import random
import unittest

from cyrus_reconcile.engine import ReconcileError, build_bundle, parse_sales, parse_warehouse, reconcile
from cyrus_reconcile.report import render_html
from examples.reconcile_demo import DEMO_TIMESTAMP, plant_errors, planted_check, read_sources

SALES_HEADER = "order_item_id,order_id,inventory_item_id,product_id,status,ordered_at,sale_price\n"
WAREHOUSE_HEADER = "inventory_item_id,product_id,product_category,cost,retail_price,received_at,sold_at\n"


def sales(*rows):
    return (SALES_HEADER + "".join(rows)).encode("utf-8")


def warehouse(*rows):
    return (WAREHOUSE_HEADER + "".join(rows)).encode("utf-8")


def run(sales_csv, warehouse_csv, **options):
    return build_bundle(sales_csv=sales_csv, warehouse_csv=warehouse_csv,
                        generated_at_utc=DEMO_TIMESTAMP, **options)


def of_type(bundle, kind):
    return [item for item in bundle["exceptions"] if item["type"] == kind]


class SampleDataTests(unittest.TestCase):
    def setUp(self):
        self.sales_csv, self.warehouse_csv = read_sources()

    def test_sample_files_match_the_totals_recorded_from_bigquery(self):
        lines = parse_sales(self.sales_csv)
        units = parse_warehouse(self.warehouse_csv)
        self.assertEqual(len(lines), 129)
        self.assertEqual(len(units), 129)
        self.assertEqual(sum(line.order_item_id for line in lines), 10996885)
        self.assertEqual(sum(line.unit_id for line in lines), 29680229)
        self.assertEqual(sum(line.product_id for line in lines), 1998945)
        self.assertEqual(sum(int(line.ordered_at.timestamp()) for line in lines), 231381202919)
        self.assertEqual(sum(unit.unit_id for unit in units), 29679997)
        self.assertEqual(sum(unit.product_id for unit in units), 1998945)
        self.assertEqual(sum(int(unit.sold_at.timestamp()) for unit in units), 231381202919)

    def test_every_sample_line_pairs_on_rule_2_with_a_different_unit(self):
        bundle = run(self.sales_csv, self.warehouse_csv)
        self.assertEqual(bundle["status"], "STAGED_FOR_REVIEW")
        self.assertEqual(bundle["validation"], {
            "salesRows": 129, "warehouseRows": 129, "matchedSameUnit": 0, "matchedDifferentUnit": 129,
            "salesOnly": 0, "warehouseOnly": 0, "ambiguousSales": 0, "ambiguousWarehouseUnits": 0,
        })
        self.assertEqual(bundle["unitOffsetCounts"], {"1": 57, "2": 41, "3": 31})
        self.assertTrue(all(item["timeGapSeconds"] == 0 for item in bundle["exceptions"]))

    def test_planted_errors_are_reported_exactly(self):
        planted_sales, planted_warehouse, expected = plant_errors(self.sales_csv, self.warehouse_csv)
        bundle = run(planted_sales, planted_warehouse)
        self.assertEqual(sorted(i["orderItemId"] for i in of_type(bundle, "SALES_ONLY")), expected["SALES_ONLY"])
        self.assertEqual(sorted(i["warehouseUnitId"] for i in of_type(bundle, "WAREHOUSE_ONLY")),
                         expected["WAREHOUSE_ONLY"])
        self.assertEqual(sorted(i["orderItemId"] for i in of_type(bundle, "AMBIGUOUS")), expected["AMBIGUOUS"])
        self.assertEqual([m["orderItemId"] for m in bundle["matches"] if m["rule"] == 1], expected["SAME_UNIT"])
        self.assertEqual(bundle["validation"]["matchedDifferentUnit"], 120)
        self.assertTrue(planted_check(bundle, expected)["passed"])

    def test_planted_check_fails_when_a_planted_error_is_not_reported(self):
        planted_sales, planted_warehouse, expected = plant_errors(self.sales_csv, self.warehouse_csv)
        bundle = run(planted_sales, planted_warehouse)
        bundle["exceptions"] = [i for i in bundle["exceptions"] if i["type"] != "AMBIGUOUS"]
        self.assertFalse(planted_check(bundle, expected)["passed"])

    def test_row_order_does_not_change_the_result(self):
        lines, units = parse_sales(self.sales_csv), parse_warehouse(self.warehouse_csv)
        baseline = reconcile(lines, units)
        shuffler = random.Random(7)
        shuffler.shuffle(lines)
        shuffler.shuffle(units)
        self.assertEqual(reconcile(lines, units), baseline)

    def test_bundle_is_repeatable_and_hashes_the_source_bytes(self):
        first = run(self.sales_csv, self.warehouse_csv)
        second = run(self.sales_csv, self.warehouse_csv)
        self.assertEqual(first["bundleSha256"], second["bundleSha256"])
        self.assertEqual(first["sources"][0]["sha256"], sha256(self.sales_csv).hexdigest())
        self.assertEqual(first["sources"][1]["sha256"], sha256(self.warehouse_csv).hexdigest())

    def test_report_renders_counts_and_escapes_text(self):
        bundle = run(self.sales_csv, self.warehouse_csv)
        page = render_html(bundle, title_note="<b>note</b>")
        self.assertIn("Two-system reconciliation", page)
        self.assertIn("Outerwear &amp; Coats", page)
        self.assertIn("&lt;b&gt;note&lt;/b&gt;", page)
        self.assertIn(bundle["bundleSha256"], page)


class RuleTests(unittest.TestCase):
    SALE = "1,10,500,77,Shipped,2026-11-01T10:00:00Z,20.00\n"

    def test_rule_1_matches_the_same_unit_with_no_exception(self):
        bundle = run(sales(self.SALE), warehouse("500,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:00:00Z\n"))
        self.assertEqual(bundle["matches"], [{"rule": 1, "orderItemId": 1, "warehouseUnitId": 500}])
        self.assertEqual(bundle["exceptions"], [])

    def test_same_unit_id_with_a_different_product_is_not_a_match(self):
        bundle = run(sales(self.SALE), warehouse("500,78,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:00:00Z\n"))
        self.assertEqual(bundle["matches"], [])
        self.assertEqual(len(of_type(bundle, "SALES_ONLY")), 1)
        self.assertEqual(len(of_type(bundle, "WAREHOUSE_ONLY")), 1)

    def test_window_edge(self):
        inside = warehouse("499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:05:00Z\n")
        outside = warehouse("499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:05:01Z\n")
        self.assertEqual(run(sales(self.SALE), inside)["validation"]["matchedDifferentUnit"], 1)
        self.assertEqual(run(sales(self.SALE), outside)["validation"]["matchedDifferentUnit"], 0)
        self.assertEqual(run(sales(self.SALE), outside, window_seconds=301)["validation"]["matchedDifferentUnit"], 1)

    def test_two_candidates_are_held_as_ambiguous_not_guessed(self):
        bundle = run(sales(self.SALE), warehouse(
            "498,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:00:00Z\n",
            "499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:01:00Z\n"))
        self.assertEqual(bundle["matches"], [])
        self.assertEqual(of_type(bundle, "AMBIGUOUS")[0]["candidateWarehouseUnitIds"], [498, 499])
        self.assertEqual(of_type(bundle, "WAREHOUSE_ONLY"), [])
        self.assertEqual(bundle["validation"]["ambiguousWarehouseUnits"], 2)

    def test_bigquery_style_timestamps_and_extra_columns_are_accepted(self):
        sales_csv = ("order_item_id,inventory_item_id,product_id,ordered_at,shipped_at\n"
                     "1,500,77,2026-11-01 10:00:00.000000 UTC,\n").encode("utf-8")
        warehouse_csv = ("inventory_item_id,product_id,product_sku,sold_at\n"
                         "499,77,ABC,2026-11-01 10:00:00.000000 UTC\n").encode("utf-8")
        self.assertEqual(run(sales_csv, warehouse_csv)["validation"]["matchedDifferentUnit"], 1)


class RefusalTests(unittest.TestCase):
    GOOD_WAREHOUSE = warehouse("499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:00:00Z\n")
    GOOD_SALES = sales("1,10,500,77,Shipped,2026-11-01T10:00:00Z,20.00\n")

    def refuses(self, pattern, sales_csv=None, warehouse_csv=None):
        with self.assertRaisesRegex(ReconcileError, pattern):
            run(sales_csv or self.GOOD_SALES, warehouse_csv or self.GOOD_WAREHOUSE)

    def test_missing_column(self):
        self.refuses("missing required column.*sold_at",
                     warehouse_csv=b"inventory_item_id,product_id\n499,77\n")

    def test_no_rows(self):
        self.refuses("no data rows", sales_csv=SALES_HEADER.encode("utf-8"))

    def test_duplicate_order_line_id(self):
        self.refuses("duplicate order_item_id: 1", sales_csv=sales(
            "1,10,500,77,Shipped,2026-11-01T10:00:00Z,20.00\n",
            "1,11,501,78,Shipped,2026-11-01T11:00:00Z,20.00\n"))

    def test_duplicate_warehouse_unit_id(self):
        self.refuses("duplicate inventory_item_id: 499", warehouse_csv=warehouse(
            "499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T10:00:00Z\n",
            "499,77,Jeans,8.00,20.00,2026-10-01T00:00:00Z,2026-11-01T11:00:00Z\n"))

    def test_bad_number_names_the_row(self):
        self.refuses("row 2: product_id is not a whole number",
                     sales_csv=sales("1,10,500,x77,Shipped,2026-11-01T10:00:00Z,20.00\n"))

    def test_bad_or_zoneless_timestamp(self):
        self.refuses("ordered_at is not a timestamp",
                     sales_csv=sales("1,10,500,77,Shipped,yesterday,20.00\n"))
        self.refuses("ordered_at has no time zone",
                     sales_csv=sales("1,10,500,77,Shipped,2026-11-01T10:00:00,20.00\n"))

    def test_negative_window(self):
        with self.assertRaisesRegex(ReconcileError, "window_seconds"):
            run(self.GOOD_SALES, self.GOOD_WAREHOUSE, window_seconds=-1)


if __name__ == "__main__":
    unittest.main()
