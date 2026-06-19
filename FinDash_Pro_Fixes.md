# FinDash Pro — Drop-In Fixes

**Covers:** Export CSV/Excel · Recurring Transactions · Balance Chart · Multi-Account Comparison · User-Editable Category Rules · Bulk "Needs Review" UI · Date Range Filter · AI Streaming · Dead-File Cleanup · Upload Security

---

## How to apply

Each section below is self-contained. Find the block labelled **FIND** in your file, replace it with the block labelled **REPLACE**. Line numbers are given as a rough guide; always do a literal text search to locate the exact block.

---

## 1 — Upload Security (`server.py`)

**Problem:** The `/api/upload` endpoint accepts any filename. A crafted name like `../../server.py` could overwrite app files. `os.path.basename()` alone is not enough.

**FIND** — in `server.py`, the upload handler (around line 73):

```python
        elif self.path.startswith('/api/upload'):
            parsed_path = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed_path.query)
            filename = query.get('filename', ['upload.pdf'])[0]
            
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return
            
            post_data = self.rfile.read(content_length)
            
            res_dir = os.path.join(DIRECTORY, 'resources')
            os.makedirs(res_dir, exist_ok=True)
            filepath = os.path.join(res_dir, os.path.basename(filename))
            
            with open(filepath, 'wb') as f:
                f.write(post_data)
```

**REPLACE** with:

```python
        elif self.path.startswith('/api/upload'):
            parsed_path = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed_path.query)
            raw_filename = query.get('filename', ['upload.pdf'])[0]

            # ── Security: sanitise filename ──────────────────────────────
            # 1. Strip to basename only (no directory traversal)
            safe_name = os.path.basename(raw_filename)
            # 2. Remove every character that is not alphanumeric, dash, underscore,
            #    dot, or space. This prevents null bytes, shell metacharacters, etc.
            safe_name = re.sub(r'[^\w.\- ]', '_', safe_name)
            # 3. Enforce .pdf extension (case-insensitive)
            if not safe_name.lower().endswith('.pdf'):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Only .pdf files are accepted."}).encode('utf-8'))
                return
            # 4. Guard against empty name after sanitisation
            if not safe_name or safe_name == '.pdf':
                safe_name = 'upload.pdf'
            # 5. Final path-traversal check: ensure the resolved path stays
            #    inside the resources directory.
            res_dir = os.path.join(DIRECTORY, 'resources')
            os.makedirs(res_dir, exist_ok=True)
            filepath = os.path.realpath(os.path.join(res_dir, safe_name))
            if not filepath.startswith(os.path.realpath(res_dir)):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid filename."}).encode('utf-8'))
                return
            # ────────────────────────────────────────────────────────────

            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            # Optional: reject suspiciously large files (> 50 MB)
            MAX_UPLOAD = 50 * 1024 * 1024
            if content_length > MAX_UPLOAD:
                self.send_response(413)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "File too large (max 50 MB)."}).encode('utf-8'))
                return

            post_data = self.rfile.read(content_length)

            with open(filepath, 'wb') as f:
                f.write(post_data)
```

> Also add `import re` at the top of `server.py` if it is not already there.

---

## 2 — User-Editable Category Rules (`index.html` + `parse_mpesa.py`)

### 2a — Store rules in `budgets.json`

The category keyword rules live in `parse_mpesa.py` and are invisible to users. We move them into `budgets.json` so the UI can read and write them.

**Action:** Open `budgets.json` and add a `"category_rules"` key at the root level. The value is an object mapping **category name → array of lowercase keyword strings**.

Example (merge this into your existing `budgets.json`):

```json
{
  "categories": { ... },
  "monthly_income": 70000,
  "manual_spent": { ... },
  "category_rules": {
    "Rent":        ["whitelotus", "prime bank", "primebank"],
    "Water":       ["water"],
    "Electricity": ["kplc", "kenya power", "tokens"],
    "Internet":    ["zuku", "safaricom home", "jtl", "faiba"],
    "Food":        ["naivas", "carrefour", "quickmart", "chandarana", "cleanshelf"],
    "Fuel":        ["total energies", "shell", "turkwel", "rubis"],
    "Income":      ["business payment", "funds received", "salary", "pesa pap"],
    "Airtime":     ["airtime"]
  }
}
```

### 2b — Read rules in `parse_mpesa.py`

**FIND** (top of `parse_mpesa.py`, around line 25):

```python
def categorize_transaction(details):
    """Derive a clean category from the transaction details string."""
    details_lower = details.lower()
    
    # 1. Custom User Categories (Prioritized)
    if any(k in details_lower for k in ['whitelotus', 'prime bank', 'primebank']):
        return 'Rent'
    elif 'water' in details_lower:
        return 'Water'
    elif any(k in details_lower for k in ['kplc', 'kenya power', 'tokens']):
        return 'Electricity'
    elif any(k in details_lower for k in ['zuku', 'safaricom home', 'jtl', 'faiba']):
        return 'Internet'
    elif any(k in details_lower for k in ['naivas', 'carrefour', 'quickmart', 'chandarana', 'cleanshelf']):
        return 'Food'
    elif any(k in details_lower for k in ['total energies', 'shell', 'turkwel', 'rubis']):
        return 'Fuel'
    # 2. Generic M-PESA Categories
```

**REPLACE** with:

```python
# ── User-configurable category rules (loaded once at startup) ──────────
_USER_RULES: dict[str, list[str]] = {}

def load_user_rules(budgets_path: str = 'budgets.json') -> None:
    """Load category_rules from budgets.json into _USER_RULES."""
    global _USER_RULES
    try:
        with open(budgets_path, 'r', encoding='utf-8') as f:
            cfg = json.load(f)
        _USER_RULES = {
            cat: [kw.lower() for kw in keywords]
            for cat, keywords in cfg.get('category_rules', {}).items()
        }
    except (FileNotFoundError, json.JSONDecodeError):
        _USER_RULES = {}


def categorize_transaction(details: str) -> str:
    """Derive a clean category from the transaction details string.

    Priority order:
      1. User-defined rules from budgets.json  (category_rules)
      2. Hard-coded generic M-PESA categories
    """
    details_lower = details.lower()

    # 1. User-configurable rules (checked first so the user can override anything)
    for category, keywords in _USER_RULES.items():
        if any(kw in details_lower for kw in keywords):
            return category

    # 2. Generic M-PESA Categories (fallback)
```

Then add `load_user_rules()` as the first call inside `main()`:

**FIND** (in `main()`, around line 380):

```python
def main():
    import glob
    
    # Check both 'resources' folder and current directory for PDFs
```

**REPLACE** with:

```python
def main():
    import glob

    # Load user-defined category rules from budgets.json
    load_user_rules()

    # Check both 'resources' folder and current directory for PDFs
```

### 2c — Category Rules UI (`index.html`)

**Find the Budget tab section** (around line 1093, `<div id="tab-budgets">`). Add the following HTML block **immediately after** the closing `</table>` tag of the `ledger-history-table` and before the closing `</div>` of the budgets tab:

```html
<!-- ── Category Rules Editor ─────────────────────────────── -->
<div style="margin-top:32px;">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
    <div>
      <div class="page-title" style="font-size:16px;">Category Rules</div>
      <div class="page-sub" style="font-size:12px;">
        Keywords matched (case-insensitive) against transaction details to assign a category.
        Changes are saved to <code style="color:var(--blue-light);">budgets.json</code> and used on the next PDF parse.
      </div>
    </div>
    <button class="btn btn-gold" onclick="saveCategoryRules()" style="font-size:12px;min-width:120px;height:36px;">
      <i class="fas fa-save"></i> Save Rules
    </button>
  </div>

  <div id="rules-container" style="display:flex;flex-direction:column;gap:10px;"></div>

  <!-- Add new rule row -->
  <div style="display:flex;gap:8px;margin-top:14px;align-items:center;">
    <input id="rule-cat-input" type="text" class="field" placeholder="Category (e.g. Fuel)"
      style="width:160px;font-size:12px;height:36px;"/>
    <input id="rule-kw-input" type="text" class="field" placeholder="Keywords, comma-separated"
      style="flex:1;font-size:12px;height:36px;"/>
    <button class="btn btn-blue" onclick="addRuleRow()" style="font-size:12px;height:36px;white-space:nowrap;">
      <i class="fas fa-plus"></i> Add
    </button>
  </div>
</div>
```

**Add the following JavaScript** inside the `<script>` block, after the `window.addBudgetCategory` function (around line 2210):

```javascript
// ══════════════════════
// CATEGORY RULES ENGINE
// ══════════════════════
let categoryRules = {}; // { "Rent": ["whitelotus", "prime bank"], ... }

const renderRulesEditor = () => {
    const container = document.getElementById('rules-container');
    if (!container) return;
    container.innerHTML = '';
    Object.entries(categoryRules).forEach(([cat, keywords]) => {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;gap:8px;align-items:center;';
        row.id = `rule-row-${CSS.escape(cat)}`;
        row.innerHTML = `
            <div style="width:150px;font-size:12px;font-weight:400;color:var(--text);flex-shrink:0;
                        padding:4px 8px;background:var(--surface-2);border:1px solid var(--border);">
                ${cat}
            </div>
            <input type="text" class="field" value="${keywords.join(', ')}"
                style="flex:1;font-size:12px;height:34px;"
                onchange="categoryRules['${cat}'] = this.value.split(',').map(k=>k.trim().toLowerCase()).filter(Boolean)"
                oninput="categoryRules['${cat}'] = this.value.split(',').map(k=>k.trim().toLowerCase()).filter(Boolean)"/>
            <button onclick="deleteRule('${cat}')"
                style="background:none;border:none;color:var(--text-dim);cursor:pointer;padding:4px 8px;font-size:13px;"
                title="Remove rule"><i class="fas fa-times"></i></button>
        `;
        container.appendChild(row);
    });
};

window.addRuleRow = () => {
    const catEl = document.getElementById('rule-cat-input');
    const kwEl  = document.getElementById('rule-kw-input');
    const cat   = catEl.value.trim();
    const kws   = kwEl.value.split(',').map(k => k.trim().toLowerCase()).filter(Boolean);
    if (!cat) { catEl.focus(); return; }
    if (!categoryRules[cat]) categoryRules[cat] = [];
    categoryRules[cat] = [...new Set([...categoryRules[cat], ...kws])];
    catEl.value = '';
    kwEl.value  = '';
    renderRulesEditor();
};

window.deleteRule = (cat) => {
    delete categoryRules[cat];
    renderRulesEditor();
};

window.saveCategoryRules = async () => {
    // Merge updated rules into current budgets payload
    try {
        const budRes = await fetch('budgets.json');
        const current = budRes.ok ? await budRes.json() : {};
        current.category_rules = categoryRules;
        const res = await fetch('/api/budgets', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(current)
        });
        if (res.ok) {
            showToast('Category rules saved. They will apply on the next PDF parse.', 'success');
        } else {
            showToast('Failed to save rules.', 'error');
        }
    } catch(e) {
        showToast('Error: ' + e.message, 'error');
    }
};

// Initialise rules from budgets.json during loadData
const initCategoryRules = (rawBudgets) => {
    categoryRules = rawBudgets.category_rules || {};
    renderRulesEditor();
};
```

Then, inside `initBudgets(data, rawBudgets)`, add one call at the end:

```javascript
    // (existing lines above)
    recalculateDistribution();
    initCategoryRules(rawBudgets);   // ← ADD THIS LINE
};
```

---

## 3 — Date Range Filter for Transactions (`index.html`)

### 3a — Add date pickers to the Transactions tab HTML

**FIND** (around line 1000, inside `<div id="tab-transactions">`):

```html
<div id="tab-transactions" class="tab-content">
```

Locate the filter bar that contains `<input id="tx-search"` and the flow filter buttons. **Add** the following snippet **directly after** the search input and before the flow-filter buttons:

```html
<!-- Date range filter -->
<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
  <span style="font-size:11px;color:var(--text-dim);white-space:nowrap;">From</span>
  <input type="date" id="tx-date-from" class="field"
    style="width:130px;font-size:12px;height:32px;background:var(--surface-2);"
    onchange="filterTransactions()"/>
  <span style="font-size:11px;color:var(--text-dim);">To</span>
  <input type="date" id="tx-date-to" class="field"
    style="width:130px;font-size:12px;height:32px;background:var(--surface-2);"
    onchange="filterTransactions()"/>
  <button class="btn btn-outline" onclick="clearDateFilter()"
    style="font-size:11px;height:32px;padding:0 10px;" title="Clear date filter">
    <i class="fas fa-times"></i>
  </button>
</div>
```

### 3b — Update `filterTransactions()` in JS

**FIND** (around line 1780):

```javascript
    window.filterTransactions = () => {
        const q = document.getElementById('tx-search').value.toLowerCase().trim();
        filteredTransactions = allTransactions.filter(tx => {
            const matchFlow = currentFlowFilter === 'all' || tx.flow === currentFlowFilter;
            const matchSearch = !q || (tx.counterparty||'').toLowerCase().includes(q) || (tx.category||'').toLowerCase().includes(q) || (tx.details||'').toLowerCase().includes(q) || (tx.date||'').includes(q);
            return matchFlow && matchSearch;
        });
        currentPage = 1;
        renderFullTransactionsPage();
    };
```

**REPLACE** with:

```javascript
    window.clearDateFilter = () => {
        const fromEl = document.getElementById('tx-date-from');
        const toEl   = document.getElementById('tx-date-to');
        if (fromEl) fromEl.value = '';
        if (toEl)   toEl.value   = '';
        filterTransactions();
    };

    window.filterTransactions = () => {
        const q       = document.getElementById('tx-search').value.toLowerCase().trim();
        const fromVal = document.getElementById('tx-date-from')?.value || '';
        const toVal   = document.getElementById('tx-date-to')?.value   || '';

        filteredTransactions = allTransactions.filter(tx => {
            const matchFlow   = currentFlowFilter === 'all' || tx.flow === currentFlowFilter;
            const matchSearch = !q
                || (tx.counterparty||'').toLowerCase().includes(q)
                || (tx.category||'').toLowerCase().includes(q)
                || (tx.details||'').toLowerCase().includes(q)
                || (tx.date||'').includes(q);
            const matchFrom = !fromVal || (tx.date || '') >= fromVal;
            const matchTo   = !toVal   || (tx.date || '') <= toVal;
            return matchFlow && matchSearch && matchFrom && matchTo;
        });
        currentPage = 1;
        renderFullTransactionsPage();
    };
```

---

## 4 — Export to CSV & Excel (`index.html`)

The app already has a basic `exportCSV()`. This replaces it with a more robust version and adds a proper Excel (`.xlsx`) export using SheetJS (loaded from CDN).

### 4a — Add SheetJS to `<head>`

**FIND** (around line 19 in `<head>`):

```html
    <!-- ApexCharts -->
    <script src="https://cdn.jsdelivr.net/npm/apexcharts@3.46.0/dist/apexcharts.min.js"></script>
```

**REPLACE** with:

```html
    <!-- ApexCharts -->
    <script src="https://cdn.jsdelivr.net/npm/apexcharts@3.46.0/dist/apexcharts.min.js"></script>
    <!-- SheetJS (xlsx export) -->
    <script src="https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js"></script>
```

### 4b — Add export buttons to the Transactions tab

**FIND** (in the Transactions tab header area, the existing Export CSV button — look for `onclick="exportCSV()"`). Replace just that button with:

```html
<div style="display:flex;gap:6px;flex-shrink:0;">
  <button class="btn btn-outline" onclick="exportCSV()" style="font-size:12px;height:32px;padding:0 12px;">
    <i class="fas fa-file-csv"></i> CSV
  </button>
  <button class="btn btn-outline" onclick="exportExcel()" style="font-size:12px;height:32px;padding:0 12px;color:var(--green);">
    <i class="fas fa-file-excel"></i> Excel
  </button>
</div>
```

### 4c — Replace `exportCSV()` and add `exportExcel()` in JS

**FIND** (around line 1794):

```javascript
    // ── Export CSV ──
    window.exportCSV = () => {
        if (!filteredTransactions.length) return;
        const headers = ['Date','Counterparty','Category','Flow','Amount','Balance','Status','Receipt'];
        const rows = filteredTransactions.map(tx => [
            tx.date, `"${(tx.counterparty||'').replace(/"/g, '""')}"`, tx.category, tx.flow, tx.amount, tx.balance, tx.status, tx.receipt
        ]);
        const csv = [headers.join(','), ...rows.map(r => r.join(','))].join('\n');
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
        a.download = 'findash_export.csv';
        a.click();
    };
```

**REPLACE** with:

```javascript
    // ── Export helpers ──
    const _exportRows = () => filteredTransactions.map(tx => ({
        Date:         tx.date        || '',
        Counterparty: tx.counterparty|| '',
        Details:      tx.details     || '',
        Category:     tx.category    || '',
        Flow:         tx.flow        || '',
        Amount:       tx.amount      || 0,
        Balance:      tx.balance     || 0,
        Status:       tx.status      || '',
        Receipt:      tx.receipt     || '',
        Month:        tx.month       || ''
    }));

    window.exportCSV = () => {
        const rows = _exportRows();
        if (!rows.length) { showToast('No transactions to export.', 'error'); return; }
        const headers = Object.keys(rows[0]);
        const escape  = v => typeof v === 'string' && (v.includes(',') || v.includes('"') || v.includes('\n'))
            ? `"${v.replace(/"/g, '""')}"` : v;
        const csv = [headers.join(','), ...rows.map(r => headers.map(h => escape(r[h])).join(','))].join('\n');
        const a   = document.createElement('a');
        a.href     = URL.createObjectURL(new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' }));
        a.download = `findash_export_${new Date().toISOString().slice(0,10)}.csv`;
        a.click();
        showToast(`Exported ${rows.length.toLocaleString()} transactions as CSV`, 'success');
    };

    window.exportExcel = () => {
        if (typeof XLSX === 'undefined') {
            showToast('SheetJS not loaded — check your internet connection.', 'error');
            return;
        }
        const rows = _exportRows();
        if (!rows.length) { showToast('No transactions to export.', 'error'); return; }

        const wb  = XLSX.utils.book_new();
        const ws  = XLSX.utils.json_to_sheet(rows);

        // Column widths
        ws['!cols'] = [
            { wch: 12 }, // Date
            { wch: 28 }, // Counterparty
            { wch: 45 }, // Details
            { wch: 16 }, // Category
            { wch: 10 }, // Flow
            { wch: 14 }, // Amount
            { wch: 14 }, // Balance
            { wch: 12 }, // Status
            { wch: 16 }, // Receipt
            { wch: 8  }, // Month
        ];

        XLSX.utils.book_append_sheet(wb, ws, 'Transactions');

        // Summary sheet
        if (appData && appData.combined_summary) {
            const s = appData.combined_summary;
            const summaryRows = [
                { Metric: 'Total Money In',  Value: s.total_in  },
                { Metric: 'Total Money Out', Value: s.total_out },
                { Metric: 'Net Cash Flow',   Value: s.net       },
                { Metric: 'Transaction Count', Value: s.transaction_count },
            ];
            Object.entries(s.categories_out || {}).sort((a,b) => b[1]-a[1]).forEach(([cat, amt]) => {
                summaryRows.push({ Metric: `Spend — ${cat}`, Value: amt });
            });
            const ws2 = XLSX.utils.json_to_sheet(summaryRows);
            ws2['!cols'] = [{ wch: 30 }, { wch: 16 }];
            XLSX.utils.book_append_sheet(wb, ws2, 'Summary');
        }

        XLSX.writeFile(wb, `findash_export_${new Date().toISOString().slice(0,10)}.xlsx`);
        showToast(`Exported ${rows.length.toLocaleString()} transactions as Excel`, 'success');
    };
```

---

## 5 — Recurring Transaction Detection (`index.html`)

Add a new "Recurring" panel in the Analytics tab that automatically detects payees seen in 2+ distinct months with consistent amounts.

### 5a — Add HTML panel to Analytics tab

**FIND** (inside `<div id="tab-analytics">`, near the end of the existing charts). Add the following after the merchants chart `</div>`:

```html
<!-- ── Recurring Transactions Panel ──────────────────── -->
<div style="margin-top:28px;">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
    <div>
      <div class="page-title" style="font-size:16px;">Recurring Transactions</div>
      <div class="page-sub" style="font-size:12px;">
        Payees detected in 2 or more separate months with a consistent amount (±15%).
      </div>
    </div>
    <span id="recurring-count-badge" class="badge badge-ash" style="font-size:11px;"></span>
  </div>
  <div id="recurring-container">
    <div style="color:var(--text-dim);font-size:13px;padding:20px 0;">Loading…</div>
  </div>
</div>
```

### 5b — Add JS detection function

Add the following function block inside the `<script>` tag, after `renderAnalytics`:

```javascript
    // ══════════════════════
    // RECURRING DETECTION
    // ══════════════════════
    const detectRecurring = (transactions) => {
        const VARIANCE_THRESHOLD = 0.15; // ±15 %

        // Group spend transactions by counterparty → month → amounts
        const byPayee = {};
        transactions
            .filter(tx => tx.flow === 'money_out' && tx.counterparty)
            .forEach(tx => {
                const key = (tx.counterparty || '').trim();
                if (!byPayee[key]) byPayee[key] = {};
                if (!byPayee[key][tx.month]) byPayee[key][tx.month] = [];
                byPayee[key][tx.month].push(tx.amount);
            });

        const results = [];

        Object.entries(byPayee).forEach(([payee, monthMap]) => {
            const months = Object.keys(monthMap).sort();
            if (months.length < 2) return; // must appear in ≥2 months

            // Average total spend per month
            const monthTotals = months.map(m => monthMap[m].reduce((s, v) => s + v, 0));
            const avg = monthTotals.reduce((s, v) => s + v, 0) / monthTotals.length;
            if (avg === 0) return;

            // Check all month totals are within ±VARIANCE_THRESHOLD of the average
            const isConsistent = monthTotals.every(t => Math.abs(t - avg) / avg <= VARIANCE_THRESHOLD);

            results.push({
                payee,
                avg,
                months,
                monthTotals,
                isConsistent,
                // Guess a category from any transaction
                category: (transactions.find(tx => (tx.counterparty||'').trim() === payee) || {}).category || 'Other'
            });
        });

        // Sort: consistent first, then by # months desc, then avg desc
        results.sort((a, b) => {
            if (a.isConsistent !== b.isConsistent) return a.isConsistent ? -1 : 1;
            if (b.months.length !== a.months.length) return b.months.length - a.months.length;
            return b.avg - a.avg;
        });

        return results;
    };

    const renderRecurring = (transactions) => {
        const container = document.getElementById('recurring-container');
        const badge     = document.getElementById('recurring-count-badge');
        if (!container) return;

        const results = detectRecurring(transactions);
        const consistent = results.filter(r => r.isConsistent);

        if (badge) badge.innerText = `${consistent.length} detected`;

        if (!results.length) {
            container.innerHTML = '<div style="color:var(--text-dim);font-size:13px;padding:20px 0;">No recurring transactions found.</div>';
            return;
        }

        // Show top 20
        const toShow = results.slice(0, 20);
        container.innerHTML = `
            <table class="data-table" style="font-size:12px;">
                <thead>
                    <tr>
                        <th>Payee</th>
                        <th>Category</th>
                        <th class="r">Avg / Month</th>
                        <th class="r">Months Seen</th>
                        <th class="r">Consistency</th>
                    </tr>
                </thead>
                <tbody>
                    ${toShow.map(r => `
                        <tr>
                            <td style="font-weight:400;">${r.payee}</td>
                            <td><span class="badge badge-ash">${r.category}</span></td>
                            <td class="r" style="font-family:'JetBrains Mono';">${formatMoney(r.avg)}</td>
                            <td class="r" style="color:var(--text-muted);">${r.months.length}</td>
                            <td class="r">
                                ${r.isConsistent
                                    ? '<span style="color:var(--green);"><i class="fas fa-check-circle"></i> Consistent</span>'
                                    : '<span style="color:var(--gold);"><i class="fas fa-wave-square"></i> Variable</span>'
                                }
                            </td>
                        </tr>
                    `).join('')}
                </tbody>
            </table>
        `;
    };
```

### 5c — Call `renderRecurring` inside `renderAnalytics`

**FIND** (at the end of `renderAnalytics`, just before the closing `};`):

```javascript
        analyticsMerchantsChartInstance.render();
    };
```

**REPLACE** with:

```javascript
        analyticsMerchantsChartInstance.render();

        // Recurring detection
        renderRecurring(allTx);
    };
```

---

## 6 — Balance Over Time Chart (`index.html`)

Uses the `balance` field that is already stored per transaction.

### 6a — Add chart container to Analytics tab

**FIND** the analytics trend chart div (look for `id="analyticsTrendChart"`). Add the following block **before** it:

```html
<!-- Balance over time -->
<div style="margin-bottom:24px;">
  <div class="page-title" style="font-size:14px;margin-bottom:4px;">Running Balance</div>
  <div class="page-sub" style="font-size:12px;margin-bottom:12px;">
    M-Pesa wallet balance over time, derived from parsed statement data.
  </div>
  <div id="balanceChart"></div>
</div>
```

### 6b — Add JS chart render

Add this function after `renderAnalytics` or inside it, before the closing `};`:

**FIND** (at the end of `renderAnalytics`, just before the closing `};`):

```javascript
        // Recurring detection
        renderRecurring(allTx);
    };
```

**REPLACE** with:

```javascript
        // Recurring detection
        renderRecurring(allTx);

        // Balance over time chart
        renderBalanceChart(allTx);
    };
```

Then add the function body (place it **before** `renderAnalytics` in the script):

```javascript
    // ══════════════════════
    // BALANCE CHART
    // ══════════════════════
    let balanceChartInstance = null;

    const renderBalanceChart = (transactions) => {
        const el = document.querySelector('#balanceChart');
        if (!el) return;

        // Filter transactions that have a non-zero balance field,
        // sort chronologically, and deduplicate by date (keep last of each day)
        const withBal = transactions
            .filter(tx => tx.balance && tx.balance > 0)
            .slice()                               // don't mutate
            .sort((a, b) => a.date < b.date ? -1 : a.date > b.date ? 1 : 0);

        if (withBal.length === 0) {
            el.innerHTML = '<div style="color:var(--text-dim);font-size:13px;padding:16px 0;">No balance data available in parsed transactions.</div>';
            return;
        }

        // One data point per day (last balance of the day)
        const byDay = {};
        withBal.forEach(tx => { byDay[tx.date] = tx.balance; });
        const dates    = Object.keys(byDay).sort();
        const balances = dates.map(d => byDay[d]);

        if (balanceChartInstance) balanceChartInstance.destroy();
        balanceChartInstance = new ApexCharts(el, {
            series: [{ name: 'Balance', data: balances }],
            chart: {
                type: 'area',
                height: 260,
                toolbar: { show: false },
                background: 'transparent',
                fontFamily: 'Inter, sans-serif',
                zoom: { enabled: true, type: 'x' }
            },
            colors: ['#c9a84c'],
            fill: {
                type: 'gradient',
                gradient: { shadeIntensity: 1, opacityFrom: 0.35, opacityTo: 0.03, stops: [0, 100] }
            },
            dataLabels: { enabled: false },
            stroke: { curve: 'stepline', width: 2 },
            xaxis: {
                categories: dates,
                type: 'datetime',
                labels: { style: { colors: '#8a92a3' }, rotate: -30, rotateAlways: false },
                axisBorder: { show: false },
                axisTicks: { show: false }
            },
            yaxis: {
                labels: {
                    formatter: v => 'KES ' + (v / 1000).toFixed(1) + 'k',
                    style: { colors: '#8a92a3' }
                }
            },
            tooltip: {
                x: { format: 'dd MMM yyyy' },
                y: { formatter: v => formatMoney(v) }
            },
            grid: { borderColor: '#2a2f3a', strokeDashArray: 3 },
            theme: { mode: 'dark' }
        });
        balanceChartInstance.render();
    };
```

---

## 7 — Multi-Account Comparison (`index.html`)

The app's `accounts` object already holds per-account data. This wires up a real comparison panel.

### 7a — Add comparison panel HTML to Analytics tab

Add this block **at the top** of the analytics tab content (before the existing KPI stat boxes), inside `<div id="tab-analytics">`:

```html
<!-- Multi-Account Comparison -->
<div id="multi-account-panel" style="display:none;margin-bottom:28px;">
  <div class="page-title" style="font-size:14px;margin-bottom:4px;">Account Comparison</div>
  <div class="page-sub" style="font-size:12px;margin-bottom:12px;">
    Side-by-side breakdown for each parsed M-Pesa account.
  </div>
  <div id="account-compare-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px;"></div>
</div>
```

### 7b — Add JS render function

Add this function after `renderBalanceChart` in the script:

```javascript
    // ══════════════════════
    // MULTI-ACCOUNT COMPARISON
    // ══════════════════════
    const renderAccountComparison = (data) => {
        const panel = document.getElementById('multi-account-panel');
        const grid  = document.getElementById('account-compare-grid');
        if (!panel || !grid) return;

        const accounts = data.accounts || {};
        const acctIds  = Object.keys(accounts);

        // Hide panel when there is only one account
        if (acctIds.length <= 1) {
            panel.style.display = 'none';
            return;
        }

        panel.style.display = 'block';
        grid.innerHTML = '';

        acctIds.forEach(id => {
            const acct = accounts[id];
            const s    = acct.summary || {};
            const label = id.length > 14 ? id.slice(0, 6) + '…' + id.slice(-4) : id;
            const txCount = (acct.transactions || []).length;

            const topCats = Object.entries(s.categories_out || {})
                .sort((a, b) => b[1] - a[1])
                .slice(0, 3);

            const card = document.createElement('div');
            card.style.cssText = 'background:var(--surface);border:1px solid var(--border);padding:16px;';
            card.innerHTML = `
                <div style="font-size:13px;font-weight:500;color:var(--blue-light);margin-bottom:10px;
                            font-family:'JetBrains Mono';">
                    <i class="fas fa-sim-card" style="margin-right:6px;"></i>${label}
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:12px;">
                    <div style="background:var(--surface-3);padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Money In</div>
                        <div style="font-size:12px;color:var(--green);font-family:'JetBrains Mono';">${formatMoney(s.total_in || 0)}</div>
                    </div>
                    <div style="background:var(--surface-3);padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Money Out</div>
                        <div style="font-size:12px;color:var(--red);font-family:'JetBrains Mono';">${formatMoney(s.total_out || 0)}</div>
                    </div>
                    <div style="background:var(--surface-3);padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Net</div>
                        <div style="font-size:12px;font-family:'JetBrains Mono';
                            color:${(s.net||0) >= 0 ? 'var(--green)' : 'var(--red)'};">
                            ${formatMoney(s.net || 0)}
                        </div>
                    </div>
                    <div style="background:var(--surface-3);padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Transactions</div>
                        <div style="font-size:12px;font-family:'JetBrains Mono';">${txCount.toLocaleString()}</div>
                    </div>
                </div>
                ${topCats.length ? `
                <div style="font-size:10px;color:var(--text-dim);margin-bottom:6px;text-transform:uppercase;letter-spacing:0.07em;">
                    Top spend categories
                </div>
                ${topCats.map(([cat, amt]) => `
                    <div style="display:flex;justify-content:space-between;font-size:11px;padding:3px 0;border-bottom:1px solid var(--border);">
                        <span>${cat}</span>
                        <span style="font-family:'JetBrains Mono';color:var(--red);">${formatMoney(amt)}</span>
                    </div>
                `).join('')}
                ` : ''}
            `;
            grid.appendChild(card);
        });
    };
```

### 7c — Call it from `renderAnalytics`

**FIND** (at the very end of `renderAnalytics`, which now ends with):

```javascript
        // Balance over time chart
        renderBalanceChart(allTx);
    };
```

**REPLACE** with:

```javascript
        // Balance over time chart
        renderBalanceChart(allTx);

        // Multi-account comparison (uses original full data, not year-filtered)
        renderAccountComparison(originalAppData || data);
    };
```

---

## 8 — AI Streaming (Groq SSE) (`index.html`)

Replaces the blocking fetch in `runAIAnalysis` with a streamed Server-Sent Events response so output appears token-by-token.

**FIND** (around line 1834, inside `window.runAIAnalysis`):

```javascript
        try {
            const res = await fetch("https://api.groq.com/openai/v1/chat/completions", {
                method: "POST",
                headers: {
                    "Authorization": `Bearer ${GROQ_API_KEY}`,
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    model: "llama3-70b-8192",
                    messages: [{"role": "user", "content": prompt}],
                    temperature: 0.7
                })
            });
            
            if (!res.ok) throw new Error("API request failed");
            
            const data = await res.json();
            let analysis = data.choices[0].message.content.trim();
            if (analysis.startsWith("```html")) analysis = analysis.substring(7);
            if (analysis.startsWith("```")) analysis = analysis.substring(3);
            if (analysis.endsWith("```")) analysis = analysis.substring(0, analysis.length - 3);

            analysis += `<div style="font-size:11px;color:var(--text-dim);border-top:1px solid var(--border);padding-top:10px;margin-top:16px;">AI Analysis generated via Groq · ${new Date().toLocaleString()}</div>`;
            
            document.getElementById('ai-output-text').innerHTML = analysis;
        } catch (e) {
            document.getElementById('ai-output-text').innerHTML = `<div style="color:var(--red);">Error generating analysis: ${e.message}</div>`;
        } finally {
            document.getElementById('ai-loading').style.display = 'none';
            document.getElementById('ai-run-btn').disabled = false;
            document.getElementById('ai-output-card').style.display = 'block';
        }
```

**REPLACE** with:

```javascript
        const outputEl  = document.getElementById('ai-output-text');
        const outputCard = document.getElementById('ai-output-card');

        // Show the card immediately so the user sees the stream start
        outputEl.innerHTML = '';
        outputCard.style.display = 'block';

        try {
            const res = await fetch("https://api.groq.com/openai/v1/chat/completions", {
                method: "POST",
                headers: {
                    "Authorization": `Bearer ${GROQ_API_KEY}`,
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    model: "llama3-70b-8192",
                    messages: [{ "role": "user", "content": prompt }],
                    temperature: 0.7,
                    stream: true           // ← enable SSE streaming
                })
            });

            if (!res.ok) {
                const errJson = await res.json().catch(() => ({}));
                throw new Error(errJson?.error?.message || `HTTP ${res.status}`);
            }

            const reader  = res.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let   buffer  = '';
            let   fullText = '';

            // Streaming read loop
            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });

                // SSE lines are separated by "\n". Each line: "data: {...}" or "data: [DONE]"
                const lines = buffer.split('\n');
                buffer = lines.pop(); // keep any incomplete line for next chunk

                for (const line of lines) {
                    const trimmed = line.trim();
                    if (!trimmed || trimmed === 'data: [DONE]') continue;
                    if (!trimmed.startsWith('data:')) continue;
                    try {
                        const json  = JSON.parse(trimmed.slice(5).trim());
                        const delta = json?.choices?.[0]?.delta?.content;
                        if (delta) {
                            fullText += delta;
                            // Render incrementally; strip markdown fences if present
                            let rendered = fullText
                                .replace(/^```html\s*/i, '')
                                .replace(/^```\s*/,       '')
                                .replace(/```\s*$/,       '');
                            outputEl.innerHTML = rendered +
                                '<span style="display:inline-block;width:8px;height:14px;background:var(--blue-light);margin-left:2px;animation:blink 1s step-end infinite;vertical-align:text-bottom;"></span>';
                        }
                    } catch (_) { /* malformed SSE chunk — skip */ }
                }
            }

            // Final clean render (remove cursor)
            let finalText = fullText
                .replace(/^```html\s*/i, '')
                .replace(/^```\s*/,       '')
                .replace(/```\s*$/,       '');
            finalText += `<div style="font-size:11px;color:var(--text-dim);border-top:1px solid var(--border);
                          padding-top:10px;margin-top:16px;">
                AI Analysis via Groq (streamed) · ${new Date().toLocaleString()}
            </div>`;
            outputEl.innerHTML = finalText;

        } catch (e) {
            outputEl.innerHTML = `
                <div style="color:var(--red);display:flex;align-items:center;gap:8px;">
                    <i class="fas fa-exclamation-circle"></i>
                    <span>Error: ${e.message}</span>
                </div>
                <div style="font-size:11px;color:var(--text-dim);margin-top:8px;">
                    Check your Groq API key and internet connection, then try again.
                </div>`;
        } finally {
            document.getElementById('ai-loading').style.display = 'none';
            document.getElementById('ai-run-btn').disabled = false;
        }
```

Also add this CSS for the blinking cursor (inside the existing `<style>` block, anywhere):

```css
@keyframes blink {
  0%, 100% { opacity: 1; }
  50%       { opacity: 0; }
}
```

---

## 9 — Dead-File Cleanup

The following files serve no purpose in the live app. Delete them (or move to a `dev/` folder if you want to keep them for reference):

| File | Reason |
|---|---|
| `temp.js` | 52 KB scratch file from development |
| `patch.py` | One-off patching script, not called by the app |
| `patch_backend.py` | Same — development artefact |
| `html.txt` | Snapshot of old HTML, unused |
| `inspect_pdf.py` | Ad-hoc debugging script |
| `extract.py` | One-off extraction utility |
| `parse_out.txt` | Empty output file |
| `test_out.txt` | Empty test output file |
| `__pycache__/` | Python bytecode cache — exclude from zip |

**Shell commands to delete them:**

```bash
cd "Monthly Audit App"
rm -f temp.js patch.py patch_backend.py html.txt inspect_pdf.py extract.py parse_out.txt test_out.txt
rm -rf __pycache__
```

Add a `.gitignore` / zip-exclude to prevent `__pycache__` and `.pdf_manifest.json` reappearing:

```
__pycache__/
*.pyc
.pdf_manifest.json
parse_out.txt
test_out.txt
```

---

## Summary Checklist

| # | File(s) changed | Change |
|---|---|---|
| 1 | `server.py` | Upload security: extension check + realpath guard + 50 MB limit |
| 2 | `parse_mpesa.py`, `budgets.json`, `index.html` | User-editable category rules with live UI |
| 3 | `index.html` | Date range filter (From / To) on Transactions tab |
| 4 | `index.html` | Robust CSV export + Excel (.xlsx) export via SheetJS |
| 5 | `index.html` | Recurring transaction detection panel in Analytics |
| 6 | `index.html` | Running balance line chart in Analytics |
| 7 | `index.html` | Multi-account side-by-side comparison panel |
| 8 | `index.html` | Groq AI streaming (SSE) with blinking cursor |
| 9 | Various | Remove 8 dead files; add `.gitignore` |

All changes are **drop-in**: no new Python packages, no build step, no database. SheetJS (fix 4) and the Groq streaming (fix 8) require internet access while the dashboard is open.
