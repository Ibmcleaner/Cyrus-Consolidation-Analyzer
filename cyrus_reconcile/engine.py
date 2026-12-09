"""Reconcile a sales system's order lines against a warehouse system's sold units.

This is a second domain for the Consolidation Analyzer pattern:
collect -> standardize -> validate -> consolidate -> compare -> review.

It reads two CSV exports, refuses bad input with a stated reason, pairs the
records with two rules, and returns an evidence bundle for a person to review.
Standard library only. It makes no network calls and writes nothing itself.

Rule 1: the same unit ID and the same product in both systems.
Rule 2: for anything left, the same product with sale times inside a window.
        A pair is accepted only when it is the single candidate on both sides.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from typing import Dict, List, Mapping, Sequence

SCHEMA_VERSION = "cyrus-reconcile-1"
DEFAULT_WINDOW_SECONDS = 300

SALES_REQUIRED = ("order_item_id", "inventory_item_id", "product_id", "ordered_at")
WAREHOUSE_REQUIRED = ("inventory_item_id", "product_id", "sold_at")


class ReconcileError(ValueError):
    """The input was refused. Nothing is produced when this is raised."""


@dataclass(frozen=True)
class SaleLine:
    order_item_id: int
    unit_id: int
    product_id: int
    ordered_at: datetime
    status: str


@dataclass(frozen=True)
class WarehouseUnit:
    unit_id: int
    product_id: int
    sold_at: datetime
    category: str


def parse_sales(data: bytes, name: str = "sales") -> List[SaleLine]:
    rows = _read_rows(data, name, SALES_REQUIRED)
    lines = [
        SaleLine(
            order_item_id=_integer(row, "order_item_id", name, number),
            unit_id=_integer(row, "inventory_item_id", name, number),
            product_id=_integer(row, "product_id", name, number),
            ordered_at=_timestamp(row, "ordered_at", name, number),
            status=(row.get("status") or "").strip(),
        )
        for number, row in rows
    ]
    _refuse_duplicates([line.order_item_id for line in lines], "order_item_id", name)
    return lines


def parse_warehouse(data: bytes, name: str = "warehouse") -> List[WarehouseUnit]:
    rows = _read_rows(data, name, WAREHOUSE_REQUIRED)
    units = [
        WarehouseUnit(
            unit_id=_integer(row, "inventory_item_id", name, number),
            product_id=_integer(row, "product_id", name, number),
            sold_at=_timestamp(row, "sold_at", name, number),
            category=(row.get("product_category") or "").strip(),
        )
        for number, row in rows
    ]
    _refuse_duplicates([unit.unit_id for unit in units], "inventory_item_id", name)
    return units


def reconcile(
    sales: Sequence[SaleLine],
    warehouse: Sequence[WarehouseUnit],
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
) -> dict:
    """Pair the two record sets and list every exception. Input order does not matter."""
    if window_seconds < 0:
        raise ReconcileError("window_seconds must be zero or more")

    sales = sorted(sales, key=lambda line: line.order_item_id)
    warehouse = sorted(warehouse, key=lambda unit: unit.unit_id)
    units_by_id = {unit.unit_id: unit for unit in warehouse}

    matches: List[dict] = []
    exceptions: List[dict] = []
    used_units = set()
    open_sales: List[SaleLine] = []

    # Rule 1: same unit ID and same product.
    for line in sales:
        unit = units_by_id.get(line.unit_id)
        if unit is not None and unit.product_id == line.product_id and unit.unit_id not in used_units:
            used_units.add(unit.unit_id)
            matches.append({"rule": 1, "orderItemId": line.order_item_id, "warehouseUnitId": unit.unit_id})
        else:
            open_sales.append(line)

    # Rule 2: same product, sale times inside the window.
    open_units_by_product: Dict[int, List[WarehouseUnit]] = defaultdict(list)
    for unit in warehouse:
        if unit.unit_id not in used_units:
            open_units_by_product[unit.product_id].append(unit)

    candidates: Dict[int, List[WarehouseUnit]] = {}
    claims: Counter = Counter()
    for line in open_sales:
        found = [
            unit
            for unit in open_units_by_product.get(line.product_id, [])
            if abs((unit.sold_at - line.ordered_at).total_seconds()) <= window_seconds
        ]
        candidates[line.order_item_id] = found
        claims.update(unit.unit_id for unit in found)

    held_units = set()
    for line in open_sales:
        found = candidates[line.order_item_id]
        if not found:
            exceptions.append({
                "type": "SALES_ONLY",
                "orderItemId": line.order_item_id,
                "productId": line.product_id,
                "salesUnitId": line.unit_id,
                "orderedAt": _iso(line.ordered_at),
                "status": line.status,
            })
        elif len(found) == 1 and claims[found[0].unit_id] == 1:
            unit = found[0]
            used_units.add(unit.unit_id)
            matches.append({"rule": 2, "orderItemId": line.order_item_id, "warehouseUnitId": unit.unit_id})
            exceptions.append({
                "type": "UNIT_MISMATCH",
                "orderItemId": line.order_item_id,
                "productId": line.product_id,
                "category": unit.category,
                "salesUnitId": line.unit_id,
                "warehouseUnitId": unit.unit_id,
                "unitOffset": line.unit_id - unit.unit_id,
                "timeGapSeconds": int(abs((unit.sold_at - line.ordered_at).total_seconds())),
                "orderedAt": _iso(line.ordered_at),
                "status": line.status,
            })
        else:
            held_units.update(unit.unit_id for unit in found)
            exceptions.append({
                "type": "AMBIGUOUS",
                "orderItemId": line.order_item_id,
                "productId": line.product_id,
                "salesUnitId": line.unit_id,
                "candidateWarehouseUnitIds": [unit.unit_id for unit in found],
                "orderedAt": _iso(line.ordered_at),
                "status": line.status,
            })

    for unit in warehouse:
        if unit.unit_id not in used_units and unit.unit_id not in held_units:
            exceptions.append({
                "type": "WAREHOUSE_ONLY",
                "warehouseUnitId": unit.unit_id,
                "productId": unit.product_id,
                "category": unit.category,
                "soldAt": _iso(unit.sold_at),
            })

    kinds = Counter(item["type"] for item in exceptions)
    same_unit = sum(1 for match in matches if match["rule"] == 1)
    counts = {
        "salesRows": len(sales),
        "warehouseRows": len(warehouse),
        "matchedSameUnit": same_unit,
        "matchedDifferentUnit": kinds["UNIT_MISMATCH"],
        "salesOnly": kinds["SALES_ONLY"],
        "warehouseOnly": kinds["WAREHOUSE_ONLY"],
        "ambiguousSales": kinds["AMBIGUOUS"],
        "ambiguousWarehouseUnits": len(held_units),
    }
    # Every record must be accounted for exactly once on each side.
    sales_total = same_unit + kinds["UNIT_MISMATCH"] + kinds["SALES_ONLY"] + kinds["AMBIGUOUS"]
    warehouse_total = same_unit + kinds["UNIT_MISMATCH"] + kinds["WAREHOUSE_ONLY"] + len(held_units)
    if sales_total != len(sales) or warehouse_total != len(warehouse):
        raise ReconcileError("internal count check failed; result withheld")

    offsets = Counter(item["unitOffset"] for item in exceptions if item["type"] == "UNIT_MISMATCH")
    return {
        "counts": counts,
        "unitOffsetCounts": {str(key): offsets[key] for key in sorted(offsets)},
        "matches": sorted(matches, key=lambda match: match["orderItemId"]),
        "exceptions": exceptions,
    }


def build_bundle(
    *,
    sales_csv: bytes,
    warehouse_csv: bytes,
    generated_at_utc: str,
    sales_name: str = "sales_system.csv",
    warehouse_name: str = "warehouse_system.csv",
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
) -> dict:
    """Validate both exports, reconcile them, and return a hashed evidence bundle."""
    sales = parse_sales(sales_csv, sales_name)
    warehouse = parse_warehouse(warehouse_csv, warehouse_name)
    result = reconcile(sales, warehouse, window_seconds)
    bundle = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAtUtc": generated_at_utc,
        "status": "STAGED_FOR_REVIEW",
        "sources": [
            _source("sales", sales_name, sales_csv, len(sales)),
            _source("warehouse", warehouse_name, warehouse_csv, len(warehouse)),
        ],
        "rules": {
            "rule1": "same unit ID and same product",
            "rule2": "same product, sale times within the window, single candidate on both sides",
            "windowSeconds": window_seconds,
        },
        "validation": result["counts"],
        "unitOffsetCounts": result["unitOffsetCounts"],
        "matches": result["matches"],
        "exceptions": result["exceptions"],
    }
    canonical = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    bundle["bundleSha256"] = sha256(canonical.encode("utf-8")).hexdigest()
    return bundle


def _source(role: str, name: str, data: bytes, rows: int) -> dict:
    return {"role": role, "fileName": name, "bytes": len(data), "rows": rows, "sha256": sha256(data).hexdigest()}


def _read_rows(data: bytes, name: str, required: Sequence[str]) -> List[tuple]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReconcileError(f"{name}: file is not UTF-8 text") from exc
    reader = csv.DictReader(io.StringIO(text))
    header = [column.strip() for column in (reader.fieldnames or [])]
    missing = [column for column in required if column not in header]
    if missing:
        raise ReconcileError(f"{name}: missing required column(s): {', '.join(missing)}")
    reader.fieldnames = header
    rows = [(number, row) for number, row in enumerate(reader, start=2)]
    if not rows:
        raise ReconcileError(f"{name}: no data rows")
    return rows


def _integer(row: Mapping[str, str], column: str, name: str, number: int) -> int:
    value = (row.get(column) or "").strip()
    if not value.isdigit():
        raise ReconcileError(f"{name} row {number}: {column} is not a whole number: {value!r}")
    return int(value)


def _timestamp(row: Mapping[str, str], column: str, name: str, number: int) -> datetime:
    value = (row.get(column) or "").strip()
    text = value[:-4] + "+00:00" if value.endswith(" UTC") else value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ReconcileError(f"{name} row {number}: {column} is not a timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ReconcileError(f"{name} row {number}: {column} has no time zone: {value!r}")
    return parsed.astimezone(timezone.utc)


def _refuse_duplicates(values: Sequence[int], column: str, name: str) -> None:
    repeated = sorted(value for value, count in Counter(values).items() if count > 1)
    if repeated:
        shown = ", ".join(str(value) for value in repeated[:5])
        raise ReconcileError(f"{name}: duplicate {column}: {shown}")


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")
