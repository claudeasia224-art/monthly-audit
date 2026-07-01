"""
FinDash Pro — Analytics Engine
Reads data.json and produces analytics.json with:
  - Per-month P&L breakdown
  - Month-over-month deltas (vs previous month)
  - Year-over-year summary
  - Rule-based improvement recommendations (no LLM)
"""
import json, os, sys, re
from collections import defaultdict

_MONTH_RE = re.compile(r'^\d{4}-\d{2}$')

# Paths resolved at call time so the module works inside a PyInstaller bundle.
# server.py calls main(work_dir=...) to point at the user's data folder.
def _resolve_paths(work_dir: str = None):
    base = work_dir or os.getcwd()
    return (
        os.path.join(base, 'data.json'),
        os.path.join(base, 'budgets.json'),
        os.path.join(base, 'analytics.json'),
    )


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def fmt(v):
    return f"KES {v:,.2f}"


def pct_change(old, new):
    if old == 0:
        return None
    return round((new - old) / old * 100, 1)


def build_monthly_breakdown(transactions):
    """
    Returns dict:  month_str -> { 'in': float, 'out': float, 'net': float,
                                   'categories_out': {cat: float},
                                   'categories_in':  {cat: float},
                                   'tx_count': int }
    """
    months = defaultdict(lambda: {
        'in': 0.0, 'out': 0.0, 'net': 0.0,
        'categories_out': defaultdict(float),
        'categories_in':  defaultdict(float),
        'tx_count': 0,
    })
    for tx in transactions:
        m = tx.get('month', tx.get('date', '')[:7])
        if not _MONTH_RE.match(m):
            continue  # Skip junk rows with invalid month values (e.g. 'To veri')
        flow = tx.get('flow', '')
        amt  = float(tx.get('amount', 0))
        cat  = tx.get('category', 'Other')
        months[m]['tx_count'] += 1
        if flow == 'money_in':
            months[m]['in'] += amt
            months[m]['net'] += amt
            months[m]['categories_in'][cat] += amt
        elif flow == 'money_out':
            months[m]['out'] += amt
            months[m]['net'] -= amt
            months[m]['categories_out'][cat] += amt
    # Convert defaultdicts to plain dicts
    result = {}
    for m, d in sorted(months.items()):
        result[m] = {
            'in':  round(d['in'], 2),
            'out': round(d['out'], 2),
            'net': round(d['net'], 2),
            'tx_count': d['tx_count'],
            'categories_out': {k: round(v, 2) for k, v in sorted(d['categories_out'].items(), key=lambda x: -x[1])},
            'categories_in':  {k: round(v, 2) for k, v in sorted(d['categories_in'].items(),  key=lambda x: -x[1])},
        }
    return result


def build_yearly_breakdown(monthly):
    """Aggregate months into years."""
    years = defaultdict(lambda: {'in': 0.0, 'out': 0.0, 'net': 0.0, 'months': [], 'tx_count': 0})
    for m, d in monthly.items():
        y = m[:4]
        years[y]['in']       += d['in']
        years[y]['out']       += d['out']
        years[y]['net']       += d['net']
        years[y]['tx_count'] += d['tx_count']
        years[y]['months'].append(m)
    return {y: {k: round(v, 2) if isinstance(v, float) else v for k, v in d.items()} for y, d in sorted(years.items())}


def month_over_month_delta(monthly, month_a, month_b):
    """
    Compare month_b (current) vs month_a (previous).
    Returns dict with top-level and per-category deltas.
    """
    a = monthly.get(month_a, {'in': 0, 'out': 0, 'net': 0, 'categories_out': {}, 'categories_in': {}})
    b = monthly.get(month_b, {'in': 0, 'out': 0, 'net': 0, 'categories_out': {}, 'categories_in': {}})

    all_cats = set(list(a['categories_out'].keys()) + list(b['categories_out'].keys()))
    cat_deltas = {}
    for cat in sorted(all_cats):
        av = a['categories_out'].get(cat, 0)
        bv = b['categories_out'].get(cat, 0)
        cat_deltas[cat] = {
            'prev':   round(av, 2),
            'curr':   round(bv, 2),
            'delta':  round(bv - av, 2),
            'pct_change': pct_change(av, bv),
        }

    return {
        'prev_month': month_a,
        'curr_month': month_b,
        'in_prev':    a['in'],   'in_curr':  b['in'],   'in_delta':  round(b['in']  - a['in'],  2),
        'out_prev':   a['out'],  'out_curr': b['out'],  'out_delta': round(b['out'] - a['out'], 2),
        'net_prev':   a['net'],  'net_curr': b['net'],  'net_delta': round(b['net'] - a['net'], 2),
        'categories': cat_deltas,
    }


# ─────────────────────────────────────────────
# RULE-BASED RECOMMENDATIONS
# ─────────────────────────────────────────────
SAVINGS_TARGET_PCT   = 20.0   # Ideal savings rate %
SINGLE_CAT_WARN_PCT  = 35.0   # Warn if one category >35% of spending
INCOME_DROP_WARN_PCT = -10.0  # Warn if income dropped >10%
SPEND_SPIKE_PCT      =  15.0  # Warn if category spiked >15%

def generate_recommendations(monthly, budget_config, monthly_income_kes, selected_month):
    """
    Pure rule-based engine. Returns a list of recommendation dicts:
      { 'type': 'warning'|'good'|'tip', 'title': str, 'detail': str, 'action': str }
    """
    recs = []
    sorted_months = sorted(monthly.keys())
    if not sorted_months:
        return recs

    curr = selected_month or sorted_months[-1]
    prev = None
    if curr in sorted_months:
        idx = sorted_months.index(curr)
        if idx > 0:
            prev = sorted_months[idx - 1]

    curr_data = monthly.get(curr, {})
    prev_data = monthly.get(prev, {}) if prev else {}

    total_in  = curr_data.get('in',  0)
    total_out = curr_data.get('out', 0)
    net       = curr_data.get('net', 0)
    cats_out  = curr_data.get('categories_out', {})

    income_ref = monthly_income_kes if monthly_income_kes > 0 else (total_in if total_in > 0 else 1)

    # 1. Savings rate
    savings_rate = max(0, (income_ref - total_out) / income_ref * 100) if income_ref > 0 else 0
    if savings_rate >= SAVINGS_TARGET_PCT:
        recs.append({
            'type': 'good',
            'title': f'Savings Rate: {savings_rate:.1f}%',
            'detail': f'Your savings rate of {savings_rate:.1f}% meets the recommended {SAVINGS_TARGET_PCT:.0f}% target.',
            'action': 'Keep it up. Consider directing surplus to a money market fund or SACCO.',
        })
    elif savings_rate > 0:
        gap = SAVINGS_TARGET_PCT - savings_rate
        gap_kes = income_ref * (gap / 100)
        recs.append({
            'type': 'warning',
            'title': f'Low Savings Rate: {savings_rate:.1f}%',
            'detail': f'You saved {savings_rate:.1f}% but the target is {SAVINGS_TARGET_PCT:.0f}%. Gap: {fmt(gap_kes)}.',
            'action': f'Reduce spending by {fmt(gap_kes)} to hit your {SAVINGS_TARGET_PCT:.0f}% savings goal this month.',
        })
    else:
        recs.append({
            'type': 'warning',
            'title': 'Spending Exceeds Income',
            'detail': f'You overspent by {fmt(abs(net))} this period.',
            'action': 'Identify and cut the top two spending categories immediately.',
        })

    # 2. Category concentration
    for cat, amt in sorted(cats_out.items(), key=lambda x: -x[1]):
        if total_out > 0:
            share = amt / total_out * 100
            if share > SINGLE_CAT_WARN_PCT:
                recs.append({
                    'type': 'warning',
                    'title': f'{cat} = {share:.1f}% of Spending',
                    'detail': f'{cat} consumed {fmt(amt)} ({share:.1f}% of total outflow). This is above the {SINGLE_CAT_WARN_PCT:.0f}% concentration limit.',
                    'action': f'Set a hard cap of {fmt(total_out * SINGLE_CAT_WARN_PCT / 100)} for {cat} next month.',
                })

    # 3. Month-over-month spikes
    if prev_data:
        prev_cats = prev_data.get('categories_out', {})
        for cat, curr_amt in cats_out.items():
            prev_amt = prev_cats.get(cat, 0)
            if prev_amt > 0:
                chg = (curr_amt - prev_amt) / prev_amt * 100
                if chg > SPEND_SPIKE_PCT:
                    recs.append({
                        'type': 'warning',
                        'title': f'{cat} Spiked +{chg:.1f}% vs Last Month',
                        'detail': f'{cat} jumped from {fmt(prev_amt)} to {fmt(curr_amt)} (+{fmt(curr_amt - prev_amt)}).',
                        'action': f'Review {cat} transactions. Target a return to {fmt(prev_amt)} next month.',
                    })
            elif curr_amt > 0 and prev_amt == 0:
                recs.append({
                    'type': 'tip',
                    'title': f'New Expense: {cat}',
                    'detail': f'{cat} did not appear last month but cost {fmt(curr_amt)} this month.',
                    'action': f'Decide if this is recurring and budget {fmt(curr_amt)} for it going forward.',
                })

        # Income drop
        prev_in = prev_data.get('in', 0)
        if prev_in > 0 and total_in > 0:
            income_chg = (total_in - prev_in) / prev_in * 100
            if income_chg < INCOME_DROP_WARN_PCT:
                recs.append({
                    'type': 'warning',
                    'title': f'Income Dropped {income_chg:.1f}% vs Last Month',
                    'detail': f'Income fell from {fmt(prev_in)} to {fmt(total_in)} ({fmt(prev_in - total_in)} less).',
                    'action': 'Review income sources. Adjust spending targets proportionally to the lower income.',
                })

    # 4. Budget compliance
    if budget_config and monthly_income_kes > 0:
        for cat, cfg in budget_config.items():
            pct    = float(cfg.get('pct', 0))
            budget = monthly_income_kes * (pct / 100)
            spent  = cats_out.get(cat, 0)
            if budget > 0 and spent > budget:
                overspend = spent - budget
                recs.append({
                    'type': 'warning',
                    'title': f'{cat}: Over Budget by {fmt(overspend)}',
                    'detail': f'Budgeted {fmt(budget)} ({pct:.1f}%) but spent {fmt(spent)}.',
                    'action': f'Cut {cat} by {fmt(overspend)} to stay within your {pct:.1f}% allocation.',
                })
            elif budget > 0 and spent <= budget * 0.5 and spent > 0:
                recs.append({
                    'type': 'tip',
                    'title': f'{cat}: Well Under Budget',
                    'detail': f'You used only {fmt(spent)} of your {fmt(budget)} {cat} budget ({(spent/budget*100):.0f}%).',
                    'action': f'Redirect the unused {fmt(budget - spent)} to your savings or debt repayment.',
                })

    # 5. Positive: net positive
    if net > 0 and not any(r['type'] == 'good' and 'Savings' in r['title'] for r in recs):
        recs.append({
            'type': 'good',
            'title': f'Positive Net Flow: {fmt(net)}',
            'detail': f'You kept {fmt(net)} after all expenses in {curr}.',
            'action': 'Allocate this surplus before next month — savings, investment, or debt reduction.',
        })

    return recs


# ─────────────────────────────────────────────
# IMPROVEMENT PLAN (Next Month Targets)
# ─────────────────────────────────────────────
def generate_improvement_plan(monthly, budget_config, monthly_income_kes, selected_month):
    """
    Generates next-month targets for each category based on:
    - Current spend
    - Budget allocation
    - Trend vs previous month
    Returns list of dicts with target, change, rationale.
    """
    sorted_months = sorted(monthly.keys())
    curr = selected_month or (sorted_months[-1] if sorted_months else None)
    if not curr:
        return []

    prev = None
    if curr in sorted_months:
        idx = sorted_months.index(curr)
        if idx > 0:
            prev = sorted_months[idx - 1]

    curr_data = monthly.get(curr, {})
    prev_data = monthly.get(prev, {}) if prev else {}
    cats_out  = curr_data.get('categories_out', {})
    prev_cats = prev_data.get('categories_out', {}) if prev_data else {}

    income_ref = monthly_income_kes if monthly_income_kes > 0 else curr_data.get('in', 1)

    plan = []
    all_cats = set(list(cats_out.keys()) + list(budget_config.keys()))

    for cat in sorted(all_cats):
        spent  = cats_out.get(cat, 0)
        cfg    = budget_config.get(cat, {})
        pct    = float(cfg.get('pct', 0))
        budget = income_ref * (pct / 100) if pct > 0 else 0
        prev_s = prev_cats.get(cat, 0)

        # Determine recommended target
        if budget > 0 and spent > budget:
            target  = budget
            rationale = f'Reduce to match budget allocation ({pct:.1f}%)'
            change  = target - spent   # negative = reduction needed
        elif budget > 0 and spent <= budget:
            target  = budget
            rationale = f'Maintain within budget ({pct:.1f}% = {fmt(budget)})'
            change  = target - spent
        elif prev_s > 0 and spent > prev_s * 1.15:
            # Spiked vs last month, target rollback
            target  = round(prev_s * 1.05, 2)   # Allow 5% growth
            rationale = f'Spike detected vs last month — target rollback to {fmt(target)}'
            change  = target - spent
        else:
            target  = round(spent * 1.05, 2) if spent > 0 else 0  # Allow 5% growth
            rationale = 'No budget set — allow 5% growth from current'
            change  = target - spent

        if spent == 0 and budget == 0:
            continue

        plan.append({
            'category':  cat,
            'prev_month_spent': round(prev_s, 2),
            'curr_month_spent': round(spent, 2),
            'budget_allocated': round(budget, 2),
            'next_month_target': round(target, 2),
            'change':     round(change, 2),
            'rationale':  rationale,
        })

    return plan


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main(work_dir: str = None):
    DATA_PATH, BUDGETS_PATH, ANALYTICS_PATH = _resolve_paths(work_dir)

    # Load data
    if not os.path.exists(DATA_PATH):
        print(f"[SKIP] data.json not found at {DATA_PATH}. Run parse_mpesa.py first.")
        return  # Don't sys.exit — server.py must keep running

    with open(DATA_PATH, 'r', encoding='utf-8') as f:
        data = json.load(f)

    budgets_raw = {}
    if os.path.exists(BUDGETS_PATH):
        with open(BUDGETS_PATH, 'r', encoding='utf-8') as f:
            budgets_raw = json.load(f)

    budget_config    = budgets_raw.get('categories', {})
    monthly_income   = float(budgets_raw.get('monthly_income', 0))
    all_transactions = data.get('all_transactions', [])

    print(f"[ANALYTICS] Processing {len(all_transactions)} transactions...")

    monthly  = build_monthly_breakdown(all_transactions)
    yearly   = build_yearly_breakdown(monthly)
    months   = sorted(monthly.keys())

    # MoM pairs for all consecutive months
    mom_pairs = []
    for i in range(1, len(months)):
        delta = month_over_month_delta(monthly, months[i-1], months[i])
        mom_pairs.append(delta)

    # Recommendations for most recent month
    last_month = months[-1] if months else None
    recs  = generate_recommendations(monthly, budget_config, monthly_income, last_month)
    plan  = generate_improvement_plan(monthly, budget_config, monthly_income, last_month)

    # Per-month recs & plans (so JS can look up any month)
    per_month_recs  = {}
    per_month_plans = {}
    for m in months:
        per_month_recs[m]  = generate_recommendations(monthly, budget_config, monthly_income, m)
        per_month_plans[m] = generate_improvement_plan(monthly, budget_config, monthly_income, m)

    output = {
        'generated_at':      __import__('datetime').datetime.now().isoformat(),
        'monthly_income_kes': monthly_income,
        'months':            months,
        'monthly':           monthly,
        'yearly':            yearly,
        'mom_pairs':         mom_pairs,
        'latest_month':      last_month,
        'recommendations':   recs,
        'improvement_plan':  plan,
        'per_month_recs':    per_month_recs,
        'per_month_plans':   per_month_plans,
    }

    with open(ANALYTICS_PATH, 'w', encoding='utf-8') as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"[DONE] analytics.json written")
    print(f"       Months covered: {len(months)}")
    print(f"       MoM pairs:      {len(mom_pairs)}")
    print(f"       Recommendations: {len(recs)}")
    if last_month:
        m = monthly[last_month]
        print(f"       Latest month ({last_month}): In={fmt(m['in'])}, Out={fmt(m['out'])}, Net={fmt(m['net'])}")


if __name__ == '__main__':
    main()
