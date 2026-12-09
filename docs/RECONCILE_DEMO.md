# Two-system reconciliation demo

A second domain for the Consolidation Analyzer pattern. The first pilot compares contest documents. This one compares two business systems that should agree and lists where they do not.

**Status:** demonstration build, December 8, 2026 (Central Time). It runs on a public practice dataset. It is not a client project, not a production integration, and no customer result is claimed.

## The business question

A retailer's sales system says which unit was sold on each order line. The warehouse system says which unit left the shelf. Do the two agree, and which records need a person to look at them?

## Run it

Python 3.12 or newer. This demo uses the standard library only.

```bash
python -m unittest tests.test_reconcile -v
python -m examples.reconcile_demo
```

Open `demo-output/reconcile-report.html` locally. The demo reads two CSV files and rewrites two output files. It makes no network calls and no cloud writes.

## How records are paired

| Rule | Test | Outcome |
| --- | --- | --- |
| 1 | Same unit ID and same product in both systems | Clean match, no exception |
| 2 | Same product, sale times within 300 seconds, and a single candidate on both sides | Match, reported as "different unit" for review |

Anything left over is reported as one of:

- **In sales, missing from warehouse**
- **In warehouse, missing from sales**
- **Ambiguous:** more than one candidate. The engine holds these for a person and does not guess.

Input is refused with a stated reason, and nothing is produced, when a required column is missing, a file has no rows, an ID is duplicated, a number is not a number, or a timestamp has no time zone.

Every run checks that each record on each side is accounted for exactly once. The output is an evidence bundle: a SHA-256 hash for each source file, the counts, every match and exception, and a hash of the whole bundle. Its status is always `STAGED_FOR_REVIEW`. Nothing is written back to either system.

## The data

Source: `bigquery-public-data.thelook_ecommerce`, a fictitious online clothing retailer published by Google as practice data.

| File | Rows | What it is |
| --- | --- | --- |
| `demo-data/thelook/sales_system.csv` | 129 | Order lines created November 1 through 4, 2026 (UTC), distribution center 1 |
| `demo-data/thelook/warehouse_system.csv` | 129 | Inventory units marked sold in the same window, distribution center 1 |

The sample is four days of one month. Columns were trimmed, money was rounded to cents, and timestamps to whole seconds. A test confirms the row counts and ID and timestamp totals match totals computed in BigQuery when the sample was pulled.

## Result on the sample

| Check | Count |
| --- | --- |
| Sales order lines | 129 |
| Warehouse units sold | 129 |
| Matched on the same unit (Rule 1) | 0 |
| Matched, different unit (Rule 2) | 129 |
| Unmatched or ambiguous | 0 |

Every sale pairs with exactly one warehouse sale of the same product at the same second, and every one is recorded against a unit number 1 to 3 higher than the warehouse's.

**Read this before quoting the result.** The mismatch is a property of how this practice dataset was generated. It is not a real company's error. It stands in for the kind of gap a pick or scan error causes in a real operation.

A separate check run directly in BigQuery, not by this engine, found the same pattern across the full month: 1,226 order lines, each with exactly one same-product warehouse sale at the same timestamp, and none matching on unit ID.

## Planted-error check

Because the real sample has only one kind of exception, the demo also runs a copy with known errors added on purpose and passes only if the report lists exactly those records.

| Planted | Expected report |
| --- | --- |
| 3 warehouse units deleted | 3 in sales, missing from warehouse |
| 2 sales lines deleted | 2 in warehouse, missing from sales |
| 2 warehouse times moved 2 hours | 2 more on each of the two lists above |
| 1 sale entered twice | 2 ambiguous order lines |
| 1 unit number corrected | 1 clean Rule 1 match |
| 1 warehouse time moved 2 minutes | Still matched, inside the window |

The planted set is built in `examples/reconcile_demo.py` by pairing on product and timestamp, without calling the engine.

## Evidence

| Check | Result |
| --- | --- |
| New reconciliation tests | 19 passed |
| Full suite in the build workspace, Python 3.13 | 52 discovered: 45 passed, 7 skipped (the same 7 historical tests that need PDFs not redistributed here) |
| Five deliberate code breaks (window edge, uniqueness, product check, held units, duplicate refusal) | Each one made tests fail |
| Owner run on the owner's own machine | Not yet done |

## Limits

- One sample, one dataset. The rules fit this pair of systems. Another business needs its own keys, window and exception types.
- Rule 2 is not iterative. An ambiguous group stays ambiguous even when resolving one record would settle the rest.
- No price, quantity or status checks. Cancelled and returned orders are paired like any other line.
- CSV files only. There is no live connection to BigQuery or any other system.
- The contest intake code in `cyrus_intake/` is unchanged and shares no code with this package. What carries over is the method: validate, refuse on bad input, hash the evidence, hold for review.

## How it was built

- **Why:** every earlier example of the engine was sports-related. The owner wanted a normal business case built on public data that nobody could say was shaped to flatter the result.
- **Approach:** the owner chose the dataset and the reconciliation use case, approved a written spec, and directed the build. Claude wrote the code, tests and this document in one session on December 8, 2026.
- **Steps:** pull one month from BigQuery, test how the two tables line up, write the spec, pull a verified sample, build the engine and report, add the planted-error check, break the code on purpose to confirm the tests catch it.
- **What went wrong along the way:**
  - The first assumption was that unit ID would be the matching key. A check showed zero of 1,226 lines match on it, which is why Rule 2 exists.
  - The existing repo turned out to hold only the contest intake service, with no general compare step to reuse. This demo is a new adapter, not a reuse of that code.
  - The build workspace could not download the full-month exports, so the committed data is a four-day sample verified against BigQuery totals.
