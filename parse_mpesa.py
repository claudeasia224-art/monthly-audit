"""
M-PESA Statement Parser
Extracts all transactions from M-PESA PDF statements and outputs structured data.json
"""
import pdfplumber
import json
import re
import os
import sys
from datetime import datetime
import shutil
import tempfile
import hashlib

# ── Work-directory resolution ─────────────────────────────────────────────────
# When running as a PyInstaller .exe, __file__ points inside the temporary
# extraction folder.  The user's working directory (where data.json / resources/
# should live) is always the *current working directory* set by the launcher.
WORK_DIR = os.getcwd()

def set_work_dir(path: str):
    """Allow server.py to point the parser at the correct working directory."""
    global WORK_DIR
    WORK_DIR = path
    os.chdir(path)

# ── PDF Password pool helpers ─────────────────────────────────────────────────
PASSWORDS_FILE = None   # resolved lazily so WORK_DIR is already set

def _passwords_path() -> str:
    p = os.path.join(WORK_DIR, 'resources', 'passwords.json')
    return p

def load_pdf_passwords() -> list:
    """Return list of known passwords (may be empty).  Always includes ''."""
    path = _passwords_path()
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            pwds = data.get('passwords', [])
            if '' not in pwds:
                pwds.insert(0, '')
            return pwds
        except Exception:
            pass
    return ['']

def save_pdf_password(password: str):
    """Persist a newly discovered password to passwords.json."""
    if not password:
        return
    path = _passwords_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = load_pdf_passwords()
    if password not in existing:
        existing.append(password)
    # Filter out empty string before saving
    to_save = [p for p in existing if p]
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'passwords': to_save}, f, indent=2)
    except Exception as e:
        print(f"[WARN] Could not save password: {e}")

class PDFLockedError(Exception):
    """Raised when a PDF could not be opened with any known password.

    Distinct from generic parse failures (corruption, unexpected layout) so
    callers can skip-and-retry-later instead of silently treating a locked
    file as 'successfully parsed with 0 transactions' (which used to mark it
    done forever in parsed_files and permanently drop its data).
    """
    pass

def try_open_pdf(pdf_path: str):
    """
    Attempt to open a PDF with every known password.
    Returns (pdf_context_manager, password_used) or raises if none work.
    Raises PDFLockedError specifically when the failure is a wrong/missing
    password (so the caller can distinguish "needs a password" from other
    corruption); re-raises the original error otherwise.
    """
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    passwords = load_pdf_passwords()
    last_err = None
    for pwd in passwords:
        try:
            pdf = pdfplumber.open(pdf_path, password=pwd)
            # Try reading page count to confirm it opened successfully
            _ = pdf.pages
            return pdf, pwd
        except Exception as e:
            last_err = e
            try:
                pdf.close()
            except Exception:
                pass
    # pdfplumber wraps the underlying pdfminer error in its own
    # PdfminerException(original_error) rather than letting it propagate
    # directly, so check both the exception itself and its wrapped cause.
    is_password_error = isinstance(last_err, PDFPasswordIncorrect) or (
        last_err is not None and last_err.args
        and isinstance(last_err.args[0], PDFPasswordIncorrect)
    )
    if is_password_error:
        raise PDFLockedError(str(last_err))
    raise last_err

def _atomic_write_json(data, path):
    """
    Write `data` to `path` as JSON atomically, with retries.

    OneDrive sync and antivirus scanners briefly lock files (especially the
    13 MB data.json), making os.replace raise PermissionError. We retry a few
    times, then fall back to shutil.move, and always clean up the temp file so
    we never leave data_tmp_*.json litter behind.
    """
    import time as _time
    dir_of = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=dir_of, prefix='data_tmp_', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            # Compact (no indent) — roughly halves data.json size and write/parse
            # time vs the old indent=2. It's a machine-read data file, not meant
            # for hand-editing.
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        last_err = None
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)   # atomic when it succeeds
                return
            except PermissionError as e:
                last_err = e
                _time.sleep(0.25 * (attempt + 1))
        # Last resort: overwrite contents in place (handles a held rename lock)
        try:
            shutil.copyfile(tmp_path, path)
        except Exception:
            raise last_err if last_err else RuntimeError("atomic write failed")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

def load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    if os.path.exists(env_path):
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, val = line.split('=', 1)
                    os.environ[key.strip()] = val.strip()

load_env()

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

def parse_amount(val):
    """Convert string like '-1,234.50' or '1,234.50' to float."""
    if not val or val.strip() == '':
        return 0.0
    val = val.replace(',', '').strip()
    try:
        return float(val)
    except:
        return 0.0

def make_transaction_id(receipt: str, date: str, amount: float, flow: str, index: int) -> str:
    """
    Generate a stable, unique ID for a transaction. `receipt` alone is NOT
    unique — M-Pesa assigns one receipt per SMS, and a single SMS can cover
    two line items (a transfer + its fee). Combine with date/amount/flow/seq
    to disambiguate.
    """
    basis = f"{receipt}|{date}|{amount}|{flow}|{index}"
    return hashlib.sha1(basis.encode('utf-8')).hexdigest()[:16]

SALARY_BANKS = [
    'ncba', 'absa', 'equity', 'kcb', 'family bank', 'i&m', 'i and m', 'co-op', 'coop'
]

REFUND_PATTERNS = [
    'reversal', 'refund'
]

def classify_money_in(txn: dict):
    """Returns one of the 5 Money In categories, or None if no rule matched
    (should route to the verify/clarify queue, never silently guessed)."""
    if txn.get('flow') != 'money_in':
        return None  # not money in at all, not our concern

    cp = (txn.get('counterparty') or '').lower()
    det = (txn.get('details') or '').lower()

    # 1. Savings Draw -- check FIRST, before generic bank/loan rules, since
    #    M-Shwari Withdraw must not fall into Loans and Overdrafts.
    if 'mshwari' in det.replace('m-shwari', 'mshwari') and 'withdraw' in det:
        return 'Savings Draw'

    # 2. Refunds -- any reversal/refund pattern, regardless of source.
    #    Check before the bank rule, since some refunds (e.g. Prime Bank rent
    #    refund) would otherwise match the bank list and be miscounted as Salary.
    if any(p in det for p in REFUND_PATTERNS):
        return 'Refunds'

    # 3. Loans and Overdrafts -- overdraft/Fuliza/loan-disbursement language.
    if 'overdraft' in cp or 'overdraw' in det or 'fuliza' in det or 'loan' in cp or 'loan' in det:
        return 'Loans and Overdrafts'

    # 4. Salary -- any positive transaction from a named bank channel.
    #    NOTE: this is deliberately broad per explicit confirmation that "any amount
    #    that came from my bank accounts is actually from salary" (the one stated
    #    exception, Prime Bank refunds, is already caught by rule #2 above since it
    #    matches the refund pattern first).
    if any(b in cp for b in SALARY_BANKS) or 'via api' in cp or 'bulk' in cp:
        return 'Salary'

    # 5. Mpesa In -- person-to-person M-Pesa transfer.
    #    Matches both "Funds received from - <name>" and direct-name counterparty formats.
    if 'funds received from' in det or (
        cp and cp[0:1].isalpha() and ' ' in cp.strip() and 'via api' not in cp
    ):
        return 'Mpesa In'

    return None  # unmatched -- route to verify/clarify queue, do not guess

def classify_money_out_mshwari(txn: dict):
    det = (txn.get('details') or '').lower()
    if 'mshwari' in det.replace('m-shwari', 'mshwari'):
        if 'loan repayment' in det:
            return 'Loan Repayment'
        if 'deposit' in det:
            return 'Savings'
    return None

def classify_transaction(t: dict) -> tuple:
    """
    Single source of truth for "what category + needs_review should this
    transaction have", given its flow/details/counterparty. Used by both
    parse_pdf() at parse time and reclassify_existing() so the two paths can
    never drift apart again (the prior drift caused a class of bugs: money_in
    rows being routed through money_out category logic on every reclassify,
    and hardcoded needs_review string lists going stale vs. the real category
    spellings). Returns (category, needs_review).
    """
    flow = t.get('flow')
    details = t.get('details') or ''
    if flow == 'money_in':
        category = classify_money_in(t)
        if category is None:
            return 'Income', True   # unmatched -- route to verify queue
        return category, False

    mshwari_cat = classify_money_out_mshwari(t)
    if mshwari_cat:
        return mshwari_cat, False

    category = categorize_transaction(details, 'money_out')
    needs_review = category in (
        'Other', 'Pay Bill', 'Food & Shopping', 'Customer Transfer', 'Transfer and Payment Charges'
    )
    return category, needs_review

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

def merge_synced_transactions(current_data: dict, incoming: list, source: str = 'sms') -> int:
    """
    Single source of truth for merging phone-synced transactions (LAN sync or
    Google Drive sync from the Android companion app) into data.json.

    `incoming` items must already carry the RAW canonical fields the phone can
    actually know: receipt, date (YYYY-MM-DD), month (YYYY-MM), details,
    counterparty, status, flow ('money_in'/'money_out'), amount, balance.
    category/needs_review/id are deliberately NOT trusted from the phone --
    they are derived here via classify_transaction()/make_transaction_id(),
    the exact same functions parse_pdf() uses, so SMS-sourced and PDF-sourced
    transactions can never drift into different category logic (the same
    class of bug fixed for reclassify_existing() -- see classify_transaction
    docstring).

    Dedup uses the composite key (receipt, date, amount, flow) -- matching
    parse_pdf()'s own dedup -- NOT receipt alone, so a transaction captured by
    both a PDF statement and SMS/Drive sync is recognized as the same
    transaction and never double-counted, while two legitimately distinct
    transactions that happen to share a receipt (rare) are not wrongly merged.

    Accepts BOTH the canonical phone schema (receipt/date/flow/amount/...) AND
    the older Android schema ("Receipt No."/paid_in/withdrawn/time) so sync
    works regardless of which app build is installed on the phone.

    Returns a dict {received, merged, duplicates, skipped} for observability
    (the desktop UI shows "received N, added M, D already present").
    """
    all_tx = current_data.setdefault('all_transactions', [])

    def _key(t: dict):
        try:
            amt = round(parse_amount(str(t.get('amount', 0) or 0)), 2)
        except (TypeError, ValueError):
            amt = 0
        return (t.get('receipt'), t.get('date'), amt, t.get('flow'))

    def _normalize(raw: dict):
        """Coerce either schema into canonical fields, or None if unusable."""
        receipt = raw.get('receipt') or raw.get('Receipt No.') or raw.get('receiptNo')
        date = raw.get('date') or ''
        if not receipt or not date:
            return None
        # flow: explicit, else derive from paid_in/withdrawn (old schema)
        flow = raw.get('flow')
        paid_in = raw.get('paid_in', raw.get('paidIn'))
        withdrawn = raw.get('withdrawn')
        if flow not in ('money_in', 'money_out'):
            try:
                pi = parse_amount(str(paid_in or 0))
                wd = parse_amount(str(withdrawn or 0))
            except (TypeError, ValueError):
                pi = wd = 0
            if pi > 0:
                flow = 'money_in'
            elif wd > 0:
                flow = 'money_out'
            else:
                return None
        # amount: explicit, else from paid_in/withdrawn
        amt_raw = raw.get('amount')
        if amt_raw in (None, '', 0):
            amt_raw = paid_in if flow == 'money_in' else withdrawn
        try:
            amount = round(parse_amount(str(amt_raw or 0)), 2)
        except (TypeError, ValueError):
            return None
        if amount <= 0:
            return None
        details = raw.get('details') or ''
        counterparty = raw.get('counterparty') or ''
        if not counterparty and details:
            # extract "... from X" / "... to X" from the details string
            m = re.search(r'(?:from|to)\s+(.+?)(?:\s+for account\b.*)?$', details, re.IGNORECASE)
            if m:
                counterparty = m.group(1).strip().rstrip('.').strip()
        return {
            'receipt': receipt, 'date': date,
            'month': raw.get('month') or (date[:7] if len(date) >= 7 else ''),
            'details': details, 'counterparty': counterparty or 'Unknown',
            'status': raw.get('status') or 'Completed',
            'flow': flow, 'amount': amount, 'balance': raw.get('balance'),
        }

    existing_keys = {_key(t) for t in all_tx}
    stats = {'received': len(incoming), 'merged': 0, 'duplicates': 0, 'skipped': 0}

    for raw in incoming:
        norm = _normalize(raw)
        if norm is None:
            stats['skipped'] += 1
            continue
        key = (norm['receipt'], norm['date'], norm['amount'], norm['flow'])
        if key in existing_keys:
            stats['duplicates'] += 1
            continue
        tx = dict(norm)
        tx['source'] = source
        category, needs_review = classify_transaction(tx)
        tx['category'] = category
        tx['needs_review'] = needs_review
        tx['id'] = make_transaction_id(norm['receipt'], norm['date'], norm['amount'], norm['flow'], len(all_tx) + stats['merged'])
        all_tx.append(tx)
        existing_keys.add(key)
        stats['merged'] += 1

    if stats['merged'] > 0:
        all_tx.sort(key=lambda x: str(x.get('date', '')), reverse=True)

    return stats

def categorize_transaction(details: str, flow: str = 'money_out') -> str:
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
    if flow == 'money_in':
        # Money In transactions use the new classifier
        return 'Income'  # fallback for unmatched money_in, will be marked needs_review
    elif 'overdraft of credit' in details_lower or 'fuliza' in details_lower:
        return 'Overdrafts'
    elif 'od loan repayment' in details_lower:
        return 'Loan Repayment'
    elif 'merchant payment' in details_lower:
        return 'Food & Shopping'
    elif any(k in details_lower for k in ['safaricom bundle', 'safaricom home', 'safaricom fibre', 'safaricom daily', 'safaricom weekly', 'safaricom monthly', 'bonga']):
        return 'Internet'
    elif 'pay bill' in details_lower or 'paybill' in details_lower:
        return 'Pay Bill'
    elif 'customer transfer' in details_lower:
        if 'charge' in details_lower:
            return 'Transfer and Payment Charges'
        return 'Other'
    elif 'airtime' in details_lower:
        return 'Airtime'
    elif 'withdrawal' in details_lower or 'cash out' in details_lower:
        return 'Cash Withdrawal'
    elif 'deposit' in details_lower:
        return 'Deposit'
    else:
        return 'Other'

def extract_counterparty(details):
    """
    Extract a readable counterparty name from M-Pesa transaction details.
    Covers all known format variants found in Kenyan M-Pesa PDFs as of 2025.
    Falls back to a cleaned truncation if no pattern matches.
    """
    details_clean = ' '.join(details.split())

    patterns = [
        # Standard customer transfers (to/from)
        r'Customer Transfer (?:to|from) - \S+ (.+)',
        # Funds received
        r'Funds [Rr]eceived from - \S+ (.+)',
        # Standard merchant payment
        r'Merchant Payment to \d+ - (.+)',
        # Pay Bill — plain and Fuliza-prefixed variants
        r'Pay Bill Online(?:\s+Fuliza M-Pesa)? to \d+ - (.+)',
        # Business payment
        r'Business Payment from \d+ - (.+)',
        # OD loan / Fuliza repayment
        r'OD Loan Repayment to \d+ - (.+)',
        # Airtime top-ups: "Recharge for Customer to 07XXXXXXXX Safaricom"
        # Extract just the provider name after the phone number
        r'Recharge for Customer to \S+\s+(.+)',
        # Bundle purchases: "Customer Bundle Purchase to 826915Safaricom Offers by - 07*** BRIAN MBUTHIA"
        # Uses lazy .+? to skip the variable-length product/offer text before "by -"
        r'Customer Bundle Purchase to .+? by - \S+\s+(.+)',
        # M-Shwari products
        r'M-Shwari\s+(.+)',
        # Generic fallback: extract name after "to/from - PHONE NAME" pattern
        r'(?:to|from) - \S+\s+([A-Z][A-Z ]{3,})',
    ]

    for pat in patterns:
        m = re.search(pat, details_clean, re.IGNORECASE | re.DOTALL)
        if m:
            name = ' '.join(m.group(1).split()).strip()
            # Strip trailing sentence continuations
            name = re.split(r'\. Original', name)[0].strip()
            # Strip trailing phone numbers or reference codes (10+ digits)
            name = re.sub(r'\s+\d{10,}.*$', '', name).strip()
            # Strip trailing dates (YYYY-MM-DD)
            name = re.sub(r'\s+\d{4}-\d{2}-\d{2}.*$', '', name).strip()
            if name:
                return name[:60]

    # Last resort: return first 60 chars of cleaned details
    return details_clean[:60]

def read_statement_totals(pdf_path):
    """
    Read the M-PESA statement's own printed SUMMARY 'TOTAL: <in> <out>' line
    from page 1. Returns (stated_in, stated_out) floats, or None if not found.
    Used as an independent ground-truth check that the parser captured every
    transaction (the parsed sums must equal these to the cent).
    """
    try:
        pdf_obj, _pwd = try_open_pdf(pdf_path)
        with pdf_obj as pdf:
            text = pdf.pages[0].extract_text() or ''
    except Exception:
        return None
    m = re.search(r'TOTAL:\s*([\d,]+\.\d{2})\s+([\d,]+\.\d{2})', text)
    if not m:
        return None
    return parse_amount(m.group(1)), parse_amount(m.group(2))

def parse_pdf(pdf_path):
    """Extract all transactions from a single PDF file."""
    transactions = []
    idx_receipt = idx_time = idx_details = idx_status = idx_paid_in = idx_withdrawn = idx_balance = None

    try:
        pdf_obj, _pwd_used = try_open_pdf(pdf_path)
        with pdf_obj as pdf:
            for page in pdf.pages:
                tables = page.extract_tables()
                for table in tables:
                    if not table or len(table) < 2:
                        continue
                    
                    # Detect header row
                    header = [str(c).strip() if c else '' for c in table[0]]
                    has_header = 'Receipt No.' in header or 'Paid In' in header
                    
                    if has_header:
                        # Find column indices
                        try:
                            idx_receipt   = header.index('Receipt No.')
                            idx_time      = header.index('Completion Time')
                            idx_details   = header.index('Details')
                            idx_status    = header.index('Transaction Status')
                            idx_paid_in   = header.index('Paid In')
                            idx_withdrawn = header.index('Withdrawn')
                            idx_balance   = header.index('Balance')
                        except ValueError:
                            continue
                        data_rows = table[1:]
                    else:
                        # Continuation table, reuse previous indices if available
                        if idx_receipt is None:
                            continue
                        data_rows = table
                    
                    for row in data_rows:
                        if not row or all((c is None or str(c).strip() == '') for c in row):
                            continue
                        
                        try:
                            receipt   = str(row[idx_receipt]).strip()   if idx_receipt < len(row) and row[idx_receipt]   else ''
                            comp_time = str(row[idx_time]).strip()      if idx_time < len(row) and row[idx_time]      else ''
                            details   = str(row[idx_details]).strip()   if idx_details < len(row) and row[idx_details]   else ''
                            status    = str(row[idx_status]).strip()    if idx_status < len(row) and row[idx_status]    else ''
                            paid_in   = str(row[idx_paid_in]).strip()   if idx_paid_in < len(row) and row[idx_paid_in]   else ''
                            withdrawn = str(row[idx_withdrawn]).strip() if idx_withdrawn < len(row) and row[idx_withdrawn] else ''
                            balance   = str(row[idx_balance]).strip()   if idx_balance < len(row) and row[idx_balance]   else ''
                        except IndexError:
                            continue
                        
                        # Skip verification-code rows and header repeats
                        # Check both 'details' and 'receipt' columns — pdfplumber sometimes
                        # places the verification text in the wrong column.
                        if ('Statement Verification' in details or
                                'Statement Verification' in receipt or
                                receipt == 'Receipt No.' or
                                receipt.lower().startswith('to veri')):
                            continue
                        if not receipt or not comp_time:
                            continue
                        # Guard against malformed dates producing invalid month strings
                        if comp_time and len(comp_time) < 7:
                            continue
                        
                        # Parse amounts
                        amount_in  = parse_amount(paid_in)
                        amount_out = parse_amount(withdrawn)
                        
                        # Determine flow direction
                        # NOTE: M-Pesa PDFs store withdrawn amounts as negative floats (e.g. -1234.50)
                        if amount_in > 0:
                            flow = 'money_in'
                            amount = amount_in
                        elif abs(amount_out) > 0:
                            flow = 'money_out'
                            amount = abs(amount_out)
                        else:
                            flow = 'neutral'
                            amount = 0.0

                        counterpart = extract_counterparty(details)

                        # Single source of truth for category + needs_review,
                        # shared with reclassify_existing() so the two paths
                        # can never drift apart again.
                        category, needs_review = classify_transaction({
                            'counterparty': counterpart,
                            'details': details,
                            'flow': flow,
                        })
                        
                        # Normalize multi-line text
                        details_clean = ' '.join(details.split())
                        
                        # Parse date
                        try:
                            dt = datetime.strptime(comp_time, '%Y-%m-%d %H:%M:%S')
                            date_str = dt.strftime('%Y-%m-%d')
                            month_str = dt.strftime('%Y-%m')
                        except:
                            date_str  = comp_time[:10]
                            month_str = comp_time[:7]
                        
                        transactions.append({
                            'id':           make_transaction_id(receipt, date_str, round(amount, 2), flow, len(transactions)),
                            'receipt':      receipt,
                            'date':         date_str,
                            'month':        month_str,
                            'details':      details_clean,
                            'counterparty': counterpart,
                            'status':       status,
                            'flow':         flow,
                            'category':     category,
                            'amount':       round(amount, 2),
                            'balance':      parse_amount(balance),
                            'needs_review': needs_review,
                        })
    except PDFLockedError:
        # Let this propagate — the caller (main()) must treat "needs a
        # password" differently from a generic parse failure: it must NOT be
        # recorded in parsed_files (which would mark it done forever and
        # silently drop the statement's data).
        raise
    except Exception as e:
        print(f"        -> [WARNING] pdfplumber error encountered: {e}")
        if not transactions:
            return []
        print(f"        -> [INFO] Retained {len(transactions)} transactions parsed before the error.")
    
    return transactions

def build_summary(transactions):
    """Build aggregated summary objects for the dashboard."""
    money_in  = [t for t in transactions if t['flow'] == 'money_in']
    money_out = [t for t in transactions if t['flow'] == 'money_out']
    
    total_in  = round(sum(t['amount'] for t in money_in), 2)
    total_out = round(sum(t['amount'] for t in money_out), 2)
    net       = round(total_in - total_out, 2)
    
    # Per-category totals
    cat_in  = {}
    cat_out = {}
    for t in money_in:
        cat_in[t['category']] = round(cat_in.get(t['category'], 0) + t['amount'], 2)
    for t in money_out:
        cat_out[t['category']] = round(cat_out.get(t['category'], 0) + t['amount'], 2)
    
    # Per-month totals (keys: money_in / money_out / net — match JS computeSummary)
    monthly = {}
    for t in transactions:
        m = t['month']
        if m not in monthly:
            monthly[m] = {'money_in': 0.0, 'money_out': 0.0, 'net': 0.0}
        if t['flow'] == 'money_in':
            monthly[m]['money_in'] = round(monthly[m]['money_in'] + t['amount'], 2)
            monthly[m]['net'] = round(monthly[m]['net'] + t['amount'], 2)
        elif t['flow'] == 'money_out':
            monthly[m]['money_out'] = round(monthly[m]['money_out'] + t['amount'], 2)
            monthly[m]['net'] = round(monthly[m]['net'] - t['amount'], 2)
    
    # Top counterparties by spend
    counterparty_spend = {}
    for t in money_out:
        cp = t['counterparty']
        counterparty_spend[cp] = round(counterparty_spend.get(cp, 0) + t['amount'], 2)
    top_merchants = sorted(counterparty_spend.items(), key=lambda x: x[1], reverse=True)[:15]
    
    # Top income sources
    income_sources = {}
    for t in money_in:
        cp = t['counterparty']
        income_sources[cp] = round(income_sources.get(cp, 0) + t['amount'], 2)
    top_income = sorted(income_sources.items(), key=lambda x: x[1], reverse=True)[:10]
    
    return {
        'total_in':        total_in,
        'total_out':       total_out,
        'net':             net,
        'transaction_count': len(transactions),
        'categories_in':   cat_in,
        'categories_out':  cat_out,
        'monthly':         monthly,
        'top_merchants':   [{'name': k, 'amount': v} for k, v in top_merchants],
        'top_income_sources': [{'name': k, 'amount': v} for k, v in top_income],
    }

def reclassify_existing(data_json_path: str = 'data.json') -> dict:
    """
    Re-run categorize_transaction() against every transaction already in data.json,
    using the current category_rules from budgets.json. Does NOT re-read any PDFs.
    Only updates transactions that are not user-locked (see 'category_locked' below).

    Returns a summary dict: {'updated': int, 'unchanged': int, 'total': int}.
    """
    load_user_rules()

    if not os.path.exists(data_json_path):
        return {'updated': 0, 'unchanged': 0, 'total': 0}

    with open(data_json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    all_tx = data.get('all_transactions', [])
    updated = 0

    for t in all_tx:
        # Respect transactions the user has explicitly hand-classified or added manually —
        # never silently override a human decision with a rule-based guess.
        if t.get('category_locked') or t.get('source') == 'manual':
            continue
        # classify_transaction() branches on t['flow'] exactly like parse_pdf()
        # does (money_in via classify_money_in, money_out via mshwari then
        # categorize_transaction) — previously this called categorize_transaction()
        # directly with no flow argument, which silently routed every money_in
        # row (Salary, Mpesa In, Refunds, ...) through money_out category logic.
        new_cat, new_needs_review = classify_transaction(t)
        if new_cat != t.get('category') or new_needs_review != t.get('needs_review'):
            t['category'] = new_cat
            t['needs_review'] = new_needs_review
            updated += 1

    # Mirror the same reclassification into the per-account transaction lists
    # so accounts[].summary and combined_summary stay consistent.
    for acct in data.get('accounts', {}).values():
        for t in acct.get('transactions', []):
            if t.get('category_locked') or t.get('source') == 'manual':
                continue
            new_cat, new_needs_review = classify_transaction(t)
            t['category'] = new_cat
            t['needs_review'] = new_needs_review
        acct['summary'] = build_summary(acct.get('transactions', []))

    data['combined_summary'] = build_summary(all_tx)
    data['generated_at'] = datetime.now().isoformat()

    # Atomic write — shared helper handles retries + temp cleanup
    _atomic_write_json(data, data_json_path)

    return {'updated': updated, 'unchanged': len(all_tx) - updated, 'total': len(all_tx)}

def parse_with_llm(pdf_path):
    if not REQUESTS_AVAILABLE:
        print(f"        -> AI fallback unavailable (requests not installed)")
        return []
    
    api_key = os.environ.get('GROQ_API_KEY')
    if not api_key:
        print(f"        -> AI fallback unavailable (GROQ_API_KEY not set)")
        return []

    print(f"        -> Fallback to AI Parser for {pdf_path}")
    text_content = ""
    try:
        pdf_obj, _pwd_used = try_open_pdf(pdf_path)
        with pdf_obj as pdf:
            for page in pdf.pages:
                t = page.extract_text()
                if t: text_content += t + "\n"
    except Exception as e:
        print(f"        -> [ERROR] Cannot extract text for AI: {e}")
        return []
            
    if not text_content.strip():
        return []
        
    prompt = """You are a financial data extraction AI. Extract all transactions from the following bank statement/ledger text.
Respond with ONLY a raw JSON array of objects. Do not include markdown formatting or backticks.
Each object must have the following keys:
- receipt (string, extract receipt/reference number if available, else generate a short hash or unique ID)
- date (string, format YYYY-MM-DD)
- details (string, description of transaction)
- counterparty (string, person or business name extracted from details)
- amount_in (float, money received, 0.0 if none)
- amount_out (float, money spent/withdrawn, 0.0 if none)
- balance (float, running balance if available, else 0.0)

TEXT:
""" + text_content[:15000]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": "llama-3.3-70b-versatile",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0
    }
    
    try:
        resp = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        output = resp.json()["choices"][0]["message"]["content"].strip()
        
        if output.startswith("```json"): output = output[7:]
        if output.startswith("```"): output = output[3:]
        if output.endswith("```"): output = output[:-3]
        
        parsed = json.loads(output.strip())
        
        txns = []
        DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
        for i, row in enumerate(parsed):
            amount_in = float(str(row.get("amount_in", 0)).replace(",", ""))
            amount_out = float(str(row.get("amount_out", 0)).replace(",", ""))
            flow = "neutral"
            amt = 0.0
            if amount_in > 0:
                flow = "money_in"
                amt = amount_in
            elif amount_out > 0:
                flow = "money_out"
                amt = amount_out

            raw_date = str(row.get("date", "")).strip()

            # Validate date format; flag rather than silently default to 2023-01-01
            if DATE_RE.match(raw_date[:10]):
                date_str = raw_date[:10]
                date_missing = False
            else:
                # Use today as a recoverable default; mark for user review
                date_str = datetime.now().strftime('%Y-%m-%d')
                date_missing = True
                print(f"        [WARN] LLM returned missing/invalid date for row {i}: '{raw_date}' — defaulting to today and flagging for review.")

            month_str = date_str[:7]

            rec = str(row.get("receipt", ""))
            if not rec or rec == "None": rec = f"AI-GEN-{i}"

            counterpart = str(row.get("counterparty", ""))
            details = str(row.get("details", ""))

            # Single source of truth, shared with parse_pdf() and
            # reclassify_existing() (was previously a separately hand-maintained
            # copy that drifted: it checked for the category string
            # 'Transfer Charge', which the parser never actually produces —
            # the real value is 'Transfer and Payment Charges' — so LLM-fallback
            # transfer charges never got flagged for review).
            cat, needs_review = classify_transaction({
                'counterparty': counterpart,
                'details': details,
                'flow': flow,
            })

            txns.append({
                "id": make_transaction_id(rec, date_str, round(amt, 2), flow, len(txns)),
                "receipt": rec,
                "date": date_str,
                "month": month_str,
                "details": details,
                "counterparty": counterpart,
                "status": "Completed",
                "flow": flow,
                "category": cat,
                "amount": round(amt, 2),
                "balance": float(str(row.get("balance", 0.0)).replace(",", "")),
                "needs_review": needs_review or date_missing
            })
        return txns
    except Exception as e:
        print(f"        -> AI Parsing failed: {e}")
        return []

def main(work_dir: str = None):
    import glob

    # Allow the caller (server.py) to set the working directory explicitly
    if work_dir:
        set_work_dir(work_dir)

    # Load user-defined category rules from budgets.json
    load_user_rules()

    # Check both 'resources' folder and current directory for PDFs
    pdfs = glob.glob(os.path.join(WORK_DIR, 'resources', '*.pdf'))
    if not pdfs:
        pdfs = glob.glob(os.path.join(WORK_DIR, '*.pdf'))

    if not pdfs:
        print("[SKIP] No PDFs found in the current folder or 'resources' folder.")
        return  # Return instead of sys.exit so server.py can continue running

    data_json_path = os.path.join(WORK_DIR, 'data.json')
    existing_data = None
    
    if os.path.exists(data_json_path):
        try:
            with open(data_json_path, 'r', encoding='utf-8') as f:
                existing_data = json.load(f)
        except json.JSONDecodeError as e:
            backup_path = f"{data_json_path}.bak"
            print(f"[ERROR] data.json is corrupted (line {e.lineno}): {e.msg}")
            print(f"[BACKUP] Saving corrupted file to {backup_path} — DO NOT delete it.")
            shutil.copy(data_json_path, backup_path)
            print(f"[WARN] Starting with empty history. Re-run parser on all PDFs to rebuild.")
            existing_data = None
        except OSError as e:
            # Don't sys.exit — when called from the server during an upload that
            # would kill the worker thread and leave the request hanging. Raise so
            # the caller can report a clean 500 instead.
            raise RuntimeError(f"Cannot read data.json: {e}")

    # Normalize the parse-cache keys to the PDF basename (case-insensitive).
    # Historically keys were stored as a MIX of relative ('resources\\x.pdf') and
    # absolute ('C:\\...\\resources\\x.pdf') paths, so the same file was re-parsed
    # under two keys — appending thousands of duplicate rows on every run.
    raw_parsed = existing_data.get('parsed_files', {}) if existing_data else {}
    parsed_files = {}
    for k, v in raw_parsed.items():
        parsed_files[os.path.normcase(os.path.basename(k))] = v

    pdfs_to_parse = []
    for pdf in pdfs:
        try:
            st = os.stat(pdf)
            file_key = f"{st.st_size}_{st.st_mtime}"
            pdf_key = os.path.normcase(os.path.basename(pdf))
            if parsed_files.get(pdf_key) != file_key:
                pdfs_to_parse.append((pdf, file_key))
        except OSError:
            pass

    if not pdfs_to_parse:
        print("[SKIP] data.json is already up to date with your PDFs.")
        return

    print(f"[START] Found {len(pdfs_to_parse)} NEW or updated PDFs to process. Parsing will take a moment...")
    
    all_transactions = existing_data.get('all_transactions', []) if existing_data else []
    accounts = existing_data.get('accounts', {}) if existing_data else {}
    # Per-file reconciliation results persist across runs so the UI can show a
    # "statements verified complete" badge for every PDF ever parsed.
    reconciliation = existing_data.get('reconciliation', {}) if existing_data else {}
    # Files that are password-protected and no known password could open them.
    # Persisted across runs (like reconciliation/parsed_files) so the frontend
    # can keep showing "needs a password" until it's resolved.
    locked_files = existing_data.get('locked_files', {}) if existing_data else {}

    for pdf_path, file_key in pdfs_to_parse:
        print(f"[PARSE] {pdf_path}...")
        base = os.path.basename(pdf_path)
        try:
            txns = parse_pdf(pdf_path)
            if len(txns) == 0:
                txns = parse_with_llm(pdf_path)
        except PDFLockedError:
            # Do NOT add to parsed_files — leaving it out means every future
            # run/upload retries this file against the (possibly now larger)
            # password pool instead of silently treating "0 rows" as success
            # and losing the statement's data forever.
            print(f"        -> [LOCKED] {base} is password-protected — no known password worked. "
                  f"It will be retried automatically once a working password is known.")
            locked_files[os.path.normcase(base)] = {
                'file': base, 'reason': 'password_protected',
            }
            continue
        except Exception as e:
            print(f"        -> [ERROR] Unexpected failure parsing {base}: {e} — skipping this file.")
            continue
        # Parsed successfully (possibly via a password we didn't have before) —
        # clear any stale locked-file flag for this PDF.
        locked_files.pop(os.path.normcase(base), None)
        print(f"        -> {len(txns)} transactions extracted")

        # ── Reconciliation self-check: parsed sums vs the statement's own TOTAL ──
        p_in  = round(sum(t['amount'] for t in txns if t['flow'] == 'money_in'), 2)
        p_out = round(sum(t['amount'] for t in txns if t['flow'] == 'money_out'), 2)
        rec = {'file': base, 'parsed_in': p_in, 'parsed_out': p_out, 'count': len(txns)}
        stated = read_statement_totals(pdf_path)
        if stated:
            s_in, s_out = round(stated[0], 2), round(stated[1], 2)
            ok = abs(p_in - s_in) < 1.0 and abs(p_out - s_out) < 1.0
            rec.update({'stated_in': s_in, 'stated_out': s_out, 'ok': ok})
            if ok:
                print(f"        -> [RECONCILE] OK — IN {p_in:,.2f} / OUT {p_out:,.2f} matches statement TOTAL")
            else:
                print(f"        -> [RECONCILE MISMATCH] parsed IN {p_in:,.2f}/OUT {p_out:,.2f} "
                      f"vs statement IN {s_in:,.2f}/OUT {s_out:,.2f} — some rows may be missing!")
        else:
            rec['ok'] = None
            print(f"        -> [RECONCILE] no printed TOTAL found to verify against")
        reconciliation[base] = rec

        # Use phone number from filename as account ID
        m = re.search(r'(2547\w+)', pdf_path)
        acct_id = m.group(1) if m else os.path.basename(pdf_path)[:20]
        
        if acct_id not in accounts:
            accounts[acct_id] = {'source_file': pdf_path, 'transactions': [], 'summary': {}}
            
        accounts[acct_id]['transactions'].extend(txns)
        # We will rebuild the summary for accounts below
        all_transactions.extend(txns)
        parsed_files[os.path.normcase(os.path.basename(pdf_path))] = file_key
    
    # Deduplicate by receipt number across all transactions
    seen = {}          # key → first occurrence index, for dedup logging
    unique = []
    dedup_log = []
    unknown_counter = 0
    
    for t in all_transactions:
        receipt = (t.get('receipt') or '').strip()

        # Assign a stable surrogate for blank/header receipts
        if not receipt or receipt == 'Receipt No.':
            receipt = f"UNKNOWN_{unknown_counter}"
            unknown_counter += 1
            t['receipt'] = receipt

        # Build composite key: receipt is primary; tie-break on date+amount+flow
        # This prevents two *legitimately different* transactions with the same
        # receipt number (M-Pesa retries, multi-PDF overlap) from silently merging.
        composite = (receipt, t.get('date', ''), t.get('amount', 0), t.get('flow', ''))

        if composite not in seen:
            seen[composite] = len(unique)
            unique.append(t)
        else:
            dedup_log.append({
                'receipt': receipt,
                'date': t.get('date'),
                'amount': t.get('amount'),
                'reason': 'receipt_and_composite_match',
            })

    if dedup_log:
        print(f"[DEDUP] Removed {len(dedup_log)} duplicate(s). Examples:")
        for entry in dedup_log[:5]:
            print(f"        {entry['date']} | receipt={entry['receipt']} | KES {entry['amount']}")
    
    for acct_id in accounts:
        # Deduplicate per-account transactions with the same composite key used for
        # all_transactions above, so per-account summaries stay consistent with the
        # combined summary.
        raw = accounts[acct_id]['transactions']
        seen_acct: set = set()
        deduped_acct = []
        unk = 0
        for t in raw:
            receipt = (t.get('receipt') or '').strip()
            if not receipt or receipt == 'Receipt No.':
                receipt = f'UNKNOWN_ACCT_{unk}'
                unk += 1
            composite = (receipt, t.get('date', ''), t.get('amount', 0), t.get('flow', ''))
            if composite not in seen_acct:
                seen_acct.add(composite)
                deduped_acct.append(t)
        removed = len(raw) - len(deduped_acct)
        if removed:
            print(f"        -> [DEDUP] {acct_id}: removed {removed} duplicate(s), kept {len(deduped_acct)}")
        accounts[acct_id]['transactions'] = deduped_acct
        accounts[acct_id]['summary'] = build_summary(deduped_acct)
        
    combined_summary = build_summary(unique)
    
    output = {
        'generated_at':       datetime.now().isoformat(),
        'accounts':           accounts,
        'combined_summary':   combined_summary,
        'all_transactions':   sorted(unique, key=lambda x: x['date'], reverse=True),
        'parsed_files':       parsed_files,
        'reconciliation':     reconciliation,
        'locked_files':       locked_files,
    }
    
    try:
        _atomic_write_json(output, data_json_path)
    except Exception as e:
        print(f"[ERROR] Failed to write data.json: {e}")
        raise

    print(f"\n[DONE] {data_json_path} written")
    print(f"       Total transactions (deduplicated): {len(unique)}")
    print(f"       Total Money In:  KES {combined_summary['total_in']:,.2f}")
    print(f"       Total Money Out: KES {combined_summary['total_out']:,.2f}")
    print(f"       Net:             KES {combined_summary['net']:,.2f}")

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--reclassify':
        result = reclassify_existing()
        print(f"[RECLASSIFY] {result['updated']} updated, {result['unchanged']} unchanged, {result['total']} total")
    else:
        main()
