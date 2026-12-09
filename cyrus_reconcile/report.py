"""Render a reconciliation bundle as one self-contained HTML page for review."""

from __future__ import annotations

from html import escape
from typing import Mapping, Optional, Sequence

LABELS = {
    "UNIT_MISMATCH": "Matched, different unit",
    "SALES_ONLY": "In sales, missing from warehouse",
    "WAREHOUSE_ONLY": "In warehouse, missing from sales",
    "AMBIGUOUS": "Ambiguous, more than one candidate",
}

STYLE = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#16202b;--muted:#5b6876;--line:#d9dee5;--accent:#0b5cad;--warn:#9a5b00;--ok:#1a6e3c}
@media (prefers-color-scheme:dark){:root{--bg:#0f1620;--card:#18222e;--ink:#e8edf3;--muted:#9aa7b5;--line:#2b3846;--accent:#6db3f2;--warn:#e0a84a;--ok:#62c48a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1040px;margin:0 auto;padding:28px 16px 48px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 10px}
p{margin:6px 0}.muted{color:var(--muted)}.eyebrow{color:var(--accent);font-weight:600;font-size:13px;letter-spacing:.04em;text-transform:uppercase}
.note{border-left:4px solid var(--warn);background:var(--card);padding:10px 14px;margin:16px 0;border-radius:4px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.tile b{display:block;font-size:26px;font-variant-numeric:tabular-nums}.tile span{color:var(--muted);font-size:13px}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
tr:last-child td{border-bottom:0}td.num,th.num{text-align:right}
.ok{color:var(--ok);font-weight:600}.bad{color:var(--warn);font-weight:600}
code{font:13px ui-monospace,Consolas,monospace;word-break:break-all;white-space:normal}
"""


def render_html(bundle: Mapping, planted_check: Optional[Mapping] = None, title_note: str = "") -> str:
    counts = bundle["validation"]
    tiles = [
        (counts["salesRows"], "Sales order lines"),
        (counts["warehouseRows"], "Warehouse units sold"),
        (counts["matchedSameUnit"], "Matched on the same unit"),
        (counts["matchedDifferentUnit"], "Matched, different unit"),
        (counts["salesOnly"] + counts["warehouseOnly"], "Unmatched records"),
        (counts["ambiguousSales"], "Ambiguous order lines"),
    ]
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>Two-System Reconciliation | Cyrus Consolidation Analyzer</title>",
        f"<style>{STYLE}</style></head><body><main>",
        "<p class='eyebrow'>Cyrus Consolidation Analyzer</p>",
        "<h1>Two-system reconciliation</h1>",
        "<p class='muted'>Sales order lines compared with warehouse units sold. "
        f"Generated {escape(bundle['generatedAtUtc'])}. Status: {escape(bundle['status'])}.</p>",
    ]
    if title_note:
        parts.append(f"<div class='note'>{escape(title_note)}</div>")
    parts.append("<div class='tiles'>")
    parts += [f"<div class='tile'><b>{value:,}</b><span>{escape(label)}</span></div>" for value, label in tiles]
    parts.append("</div>")

    parts.append("<h2>How records were paired</h2>")
    rules = bundle["rules"]
    parts.append(
        f"<p><b>Rule 1:</b> {escape(rules['rule1'])}.<br><b>Rule 2:</b> {escape(rules['rule2'])} "
        f"({rules['windowSeconds']} seconds).</p>"
    )
    offsets = bundle.get("unitOffsetCounts") or {}
    if offsets:
        shown = ", ".join(f"{count} lines off by {offset}" for offset, count in offsets.items())
        parts.append(f"<p class='muted'>Unit number gap, sales minus warehouse: {escape(shown)}.</p>")

    if planted_check:
        parts.append("<h2>Planted-error check</h2>")
        parts.append(
            "<p class='muted'>A copy of the data with known errors added on purpose. "
            "The run passes only if the report lists exactly those records.</p>"
        )
        parts.append("<div class='scroll'><table><tr><th>Check</th><th class='num'>Planted</th>"
                     "<th class='num'>Reported</th><th>Result</th></tr>")
        for row in planted_check["rows"]:
            good = row["expected"] == row["found"]
            mark = "<span class='ok'>Exact match</span>" if good else "<span class='bad'>Differs</span>"
            parts.append(
                f"<tr><td>{escape(row['label'])}</td><td class='num'>{len(row['expected'])}</td>"
                f"<td class='num'>{len(row['found'])}</td><td>{mark}</td></tr>"
            )
        parts.append("</table></div>")

    parts.append("<h2>Exceptions for review</h2>")
    exceptions: Sequence[Mapping] = bundle["exceptions"]
    if not exceptions:
        parts.append("<p>None. Every record matched on the same unit.</p>")
    else:
        parts.append("<div class='scroll'><table><tr><th>Type</th><th class='num'>Order line</th>"
                     "<th class='num'>Product</th><th>Category</th><th class='num'>Sales unit</th>"
                     "<th class='num'>Warehouse unit</th><th>Time (UTC)</th><th>Order status</th></tr>")
        for item in exceptions:
            warehouse_unit = item.get("warehouseUnitId", "")
            if item["type"] == "AMBIGUOUS":
                warehouse_unit = ", ".join(str(value) for value in item["candidateWarehouseUnitIds"])
            cells = [
                escape(LABELS[item["type"]]),
                item.get("orderItemId", ""),
                item.get("productId", ""),
                escape(item.get("category", "")),
                item.get("salesUnitId", ""),
                warehouse_unit,
                escape(item.get("orderedAt") or item.get("soldAt", "")),
                escape(item.get("status", "")),
            ]
            numeric = {1, 2, 4, 5}
            parts.append("<tr>" + "".join(
                f"<td class='num'>{cell}</td>" if index in numeric else f"<td>{cell}</td>"
                for index, cell in enumerate(cells)
            ) + "</tr>")
        parts.append("</table></div>")

    parts.append("<h2>Source evidence</h2><div class='scroll'><table><tr><th>System</th><th>File</th>"
                 "<th class='num'>Rows</th><th>SHA-256</th></tr>")
    for source in bundle["sources"]:
        parts.append(
            f"<tr><td>{escape(source['role'])}</td><td>{escape(source['fileName'])}</td>"
            f"<td class='num'>{source['rows']:,}</td><td><code>{source['sha256']}</code></td></tr>"
        )
    parts.append("</table></div>")
    parts.append(f"<p class='muted'>Bundle SHA-256: <code>{bundle['bundleSha256']}</code></p>")
    parts.append("</main></body></html>")
    return "".join(parts)
