import json
import hashlib

def make_transaction_id(receipt: str, date: str, amount: float, flow: str, index: int) -> str:
    """
    Generate a stable, unique ID for a transaction. `receipt` alone is NOT
    unique — M-Pesa assigns one receipt per SMS, and a single SMS can cover
    two line items (a transfer + its fee). Combine with date/amount/flow/seq
    to disambiguate.
    """
    basis = f"{receipt}|{date}|{amount}|{flow}|{index}"
    return hashlib.sha1(basis.encode('utf-8')).hexdigest()[:16]

with open('data.json', 'r', encoding='utf-8') as f:
    data = json.load(f)

for i, t in enumerate(data['all_transactions']):
    if 'id' not in t or not t['id']:
        basis = f"{t.get('receipt','')}|{t.get('date','')}|{t.get('amount','')}|{t.get('flow','')}|{i}"
        t['id'] = hashlib.sha1(basis.encode()).hexdigest()[:16]

# Mirror into per-account transaction lists too, so they stay consistent
for acct in data.get('accounts', {}).values():
    for i, t in enumerate(acct.get('transactions', [])):
        if 'id' not in t or not t['id']:
            basis = f"{t.get('receipt','')}|{t.get('date','')}|{t.get('amount','')}|{t.get('flow','')}|{i}"
            t['id'] = hashlib.sha1(basis.encode()).hexdigest()[:16]

with open('data.json', 'w', encoding='utf-8') as f:
    json.dump(data, f, indent=2, ensure_ascii=False)

print(f"Backfilled ids for {len(data['all_transactions'])} transactions")
