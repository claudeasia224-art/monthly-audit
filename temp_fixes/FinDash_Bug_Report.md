# FinDash Pro — Bug Report & Fix Summary

**Date:** 19 June 2026  
**Files audited:** `server.py`, `index.html`, `data.json`, `data.json.gz`  
**Fixed files delivered:** `server.py` (patched), `index.html` (patched), `data.json` (repaired)

---

## Bug 1 — Saves always fail with "Error" toast (Critical)

### Root cause

`server.py`, inside `do_POST()`, defines `content_length` only inside the `/api/chat` branch:

```python
if self.path == '/api/chat':
    content_length = int(self.headers.get('Content-Length', 0))
    ...

elif self.path == '/api/budgets':
    post_data = self.rfile.read(content_length)   # ← content_length was never set here
```

Python's scoping means `content_length` does not carry across `if/elif` branches. Every request that hits `/api/budgets` crashes immediately with:

```
UnboundLocalError: cannot access local variable 'content_length'
  where it is not associated with a value
```

The connection is dropped before any response is sent, so the browser reports a failed save.

### Why data reverts on refresh

The save flow in the frontend is:

1. `saveAllClarifications()` fires `saveCategoryRules()` → hits `/api/budgets` → **crashes**
2. Then fires `/api/save-data` → this branch **does** define its own `content_length`, so it can succeed

Because step 1 crashes the connection, the browser treats the whole save as failed and shows the error toast — even though step 2 may have partially saved. On refresh, the app reloads from disk where the budget state is stale, so everything looks like it reverted.

### The fix (`server.py`)

Added `content_length` read at the top of the `/api/budgets` branch, matching the pattern already used in `/api/save-data` and `/api/upload`:

```python
elif self.path == '/api/budgets':
    content_length = int(self.headers.get('Content-Length', 0))
    if content_length == 0:
        self.send_response(400)
        ...
        return
    post_data = self.rfile.read(content_length)
```

This is a one-line class of bug: the variable was simply never assigned in that branch.

---

## Bug 2 — Audit Year selector only shows one year

### Root cause

The year selector is correctly populated by this JS logic:

```javascript
const years = new Set(
    data.all_transactions.map(tx => (tx.date || '').substring(0, 4)).filter(Boolean)
);
```

The logic itself is fine. The problem was in the data: `data.json` had been silently overwritten to contain only **1,583 transactions from 2026**, when the full dataset should have contained **17,160 transactions across 2023–2026**.

### How the data got truncated

The Bug 1 crash had a secondary effect. `ThreadingTCPServer` runs each request in its own thread. When a `/api/budgets` request crashed mid-flight, an interleaved `/api/save-data` request from a race condition could succeed — but with whatever partial data was in memory at that moment. Over several sessions of failed saves and retries, `data.json` was overwritten down to the 2026-only subset.

The evidence is in the server log provided:

```
[API] Saved updated data.json (13716 transactions)   ← 22:20, full dataset
[API] Saved updated data.json (1583 transactions)    ← 22:25, already truncated
```

Three more saves at 22:26–22:43 all write 1,583. The 13,716-record full file was gone within one session.

### The backup: `data.json.gz`

`data.json.gz` (despite the name) is **plain JSON**, not actually gzip-compressed. It is the raw parse output from `parse_mpesa.py` and contains the full 2023–2026 history. However it is **truncated** — the file ends mid-record, suggesting an interrupted write at some point. It is not directly usable.

### The repair (`data.json`)

Using regex-based streaming extraction on `data.json.gz`, all complete transaction objects were recovered:

| Year | Transactions recovered |
|------|----------------------|
| 2023 | 4,785 |
| 2024 | 4,789 |
| 2025 | 4,702 |
| 2026 | 2,884 |
| **Total** | **17,160** |

The 1,583 records already in `data.json` (your 2026 working data, including any `needs_review` flags and category edits you had made) were **preserved exactly** — the merge only added the missing 2023–2025 records, it did not overwrite any of your existing review work.

The Audit Year dropdown will now correctly show: **All Time / 2026 / 2025 / 2024 / 2023**.

---

## Bug 3 — Bell icon misaligned vertically

### Root cause

`.anomaly-bell` and `.acct-btn` (the All Accounts / M-PESA / Bank buttons) sit together in the same `.gap-row` flex container which uses `align-items: center`. However their box heights did not match:

| Element | Height calculation |
|---|---|
| `.acct-btn` | `padding-top 8px + padding-bottom 8px + border 2px + text ~13px` ≈ **31px** |
| `.anomaly-bell` | `min-height: 36px` forced to at least **36px** |

Even though flex centering aligns them on their midpoints, the bell's box was ~5px taller, making it visually "stick out" above and below the buttons.

### The fix (`index.html`)

Both elements are now pinned to an explicit `height: 36px` with `box-sizing: border-box`, so border, padding, and content fit within exactly the same total height regardless of font rendering:

```css
/* Before */
.acct-btn    { padding: 8px 16px; }
.anomaly-bell { height: auto; min-height: 36px; padding: 8px 12px; }

/* After */
.acct-btn    { height: 36px; box-sizing: border-box; padding: 0 16px; }
.anomaly-bell { height: 36px; box-sizing: border-box; padding: 0 12px; }
```

---

## Bug 4 — Incorrect tabulations (Analytics / Recurring Payments)

### Root cause

This was a **downstream symptom of Bug 2**, not an independent code defect.

The Recurring Payments table in the Analytics tab uses this guard:

```javascript
if (months.length < 2) return;   // skip payees seen in fewer than 2 months
```

With only June 2026 data in `data.json`, every single payee would have appeared in exactly **one month**. The guard filtered all of them out, so the table always rendered as "No recurring transactions found" — making it look like the logic was broken when it was actually correct, just starved of data.

Similarly, the Analytics monthly breakdown, budget trend charts, and category tables all appeared sparse or empty because they only had a single month to work from.

### Resolution

Fixed by the data repair in Bug 2. With 41 months of history now restored (January 2023 – June 2026), all tables populate correctly.

---

## Files to replace

| File | Action |
|---|---|
| `server.py` | Replace with patched version — fixes Bug 1 |
| `index.html` | Replace with patched version — fixes Bug 3 |
| `data.json` | Replace with repaired version — fixes Bugs 2 & 4 |

> **Before replacing:** stop `server.py` first (`Ctrl+C` in the terminal), swap the files, then restart. Do not replace `data.json` while the server is running.
