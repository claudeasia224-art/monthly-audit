/**
 * FinDash Pro — AI Engine v2
 * Redesigned AI tab: 3-step flow (Period → Focus → Generate),
 * structured 4-section output, report history, live sidebar snapshot.
 *
 * FIX: llama3-70b-8192 was deprecated by Groq (HTTP 400).
 *      Now uses llama-3.3-70b-versatile.
 *
 * CACHE BUST: v8 - Force browser to reload this file (added budget config save to clarifications)
 *
 * Overrides: window.runAIAnalysis, window.runBudgetAIReview, window.saveReportAsPDF
 * New:       window.initAITab (called by switchTab when tab-ai opens)
 */
(function () {
    'use strict';

    // Payload model hint — the server routes /api/chat to Claude when an
    // ANTHROPIC_API_KEY is configured (ignoring this field), and only falls
    // back to Groq with this model if no Claude key exists.
    const GROQ_MODEL = "llama-3.3-70b-versatile";
    const AI_LABEL = "Claude (FinDash Advisor)";

    const SYSTEM_PROMPT = `You are a senior personal finance advisor reviewing a Kenyan user's M-PESA statement.
Deliver a structured HTML financial report. Use only: <h3>, <h4>, <p>, <ul>, <li>, <strong>, <em>, <br>, <table>, <thead>, <tbody>, <tr>, <th>, <td>, <span>.
Inline styles only. Do NOT output markdown, code fences, or the word "html".
Be specific and cite exact KES amounts from the data.

STRUCTURE YOUR RESPONSE with these exact HTML comment markers so the app can parse sections:
<!-- EXEC_SUMMARY -->
[Executive Summary content here]
<!-- KEY_FINDINGS -->
[Key Findings content here]
<!-- BUDGET_ACTUAL -->
[Budget vs Actual analysis here]
<!-- RECOMMENDATIONS -->
[Recommendations content here]`;

    const fmtPlain = (n) => 'KES ' + (Number(n)||0).toLocaleString('en-KE', { minimumFractionDigits:2, maximumFractionDigits:2 });

    const getRefMonth = () => {
        const sel = document.getElementById('budget-month-select');
        if (sel?.value && sel.value !== 'Loading\u2026') return sel.value;
        const months = Object.keys(appData?.combined_summary?.monthly || {}).sort();
        return months[months.length - 1] || '';
    };

    const getIncome = () => {
        // Calculate from Money In categories: Salary + Mpesa In + Loans & Overdrafts + Refunds
        const month = getRefMonth();
        const catsByMonth = (appData.combined_summary.categories_in_by_month || {})[month] || {};
        const incomeCats = ['Salary', 'Mpesa In', 'Loans and Overdrafts', 'Refunds'];
        const calculatedIncome = incomeCats.reduce((sum, cat) => sum + (catsByMonth[cat] || 0), 0);

        // Fall back to manual input if calculated income is 0
        // (strip thousands separators — the field is now a formatted text input)
        let manualVal = parseFloat((document.getElementById('monthly-income-input')?.value || '').replace(/,/g, ''));
        if (isNaN(manualVal)) manualVal = 0;
        if (manualVal < 0) manualVal = 0;
        if (manualVal > 10000000) manualVal = 10000000;

        // Use calculated income if available, otherwise fall back to manual input
        const finalIncome = calculatedIncome > 0 ? calculatedIncome : manualVal;
        if (finalIncome > 10000000) return 10000000;
        return finalIncome;
    };
    const prevMonth  = (month) => {
        const months = Object.keys(appData?.combined_summary?.monthly || {}).sort();
        const idx = months.indexOf(month);
        return idx > 0 ? months[idx - 1] : '';
    };

    const cleanOutput = (text) => {
        let t = (text || '').trim();
        if (t.startsWith('```html')) t = t.slice(7);
        if (t.startsWith('```'))     t = t.slice(3);
        if (t.endsWith('```'))       t = t.slice(0, -3);
        return t.trim();
    };

    async function groq(systemPrompt, userPrompt, maxTokens = 1800, onChunk = null) {
        const payload = {
            model: GROQ_MODEL,
            temperature: 0.5,
            max_tokens: maxTokens,
            messages: [
                { role: 'system', content: systemPrompt },
                { role: 'user',   content: userPrompt   }
            ]
        };
        if (onChunk) payload.stream = true;

        const res = await fetch('/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (!res.ok) {
            let detail = '';
            try { const j = await res.json(); detail = j?.error || j?.detail || ''; } catch (_) {}
            throw new Error(`API request failed: HTTP ${res.status}${detail ? ' \u2014 ' + detail : ''}`);
        }

        if (onChunk) {
            const reader = res.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let fullText = '';
            let buffer = '';

            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });
                const lines = buffer.split('\n');
                buffer = lines.pop(); // keep incomplete line
                for (const line of lines) {
                    const trimmed = line.trim();
                    if (!trimmed || trimmed === 'data: [DONE]') continue;
                    if (trimmed.startsWith('data:')) {
                        try {
                            const json = JSON.parse(trimmed.slice(5).trim());
                            const delta = json?.choices?.[0]?.delta?.content;
                            if (delta) {
                                fullText += delta;
                                onChunk(fullText);
                            }
                        } catch(_) {}
                    }
                }
            }
            return fullText;
        } else {
            const data = await res.json();
            return data.choices[0].message.content.trim();
        }
    }

    function buildBudgetRows(month) {
        const income = getIncome();
        // Bug C fix: Replace dead function calls with spentByMonthCache
        const spentThisMonth = (typeof spentByMonthCache !== 'undefined' ? spentByMonthCache : {})[month] || {};
        return Object.entries(budgetConfig || {}).map(([cat, cfg]) => {
            const pct       = parseFloat(cfg.pct) || 0;
            const allocated = income * (pct / 100);
            const spent     = spentThisMonth[cat] || 0;
            return { cat, pct, allocated, spent, variance: allocated - spent };
        });
    }

    const FOCUS_MODIFIERS = {
        savings:   'PRIORITY: Emphasise every KES saving opportunity. Score frugality ruthlessly.',
        budget:    'PRIORITY: Budget compliance is the primary lens. Grade each category 0\u201310.',
        trends:    'PRIORITY: Focus on month-on-month trends. What is rising? What is falling?',
        anomalies: 'PRIORITY: Flag unusual or one-off transactions and explain why they stand out.',
        full:      ''
    };

    function buildMonthlyPrompt(focuses, question) {
        const month  = getRefMonth();
        const income = getIncome();
        const s      = appData.combined_summary;
        const md     = s.monthly[month] || { money_in:0, money_out:0 };
        const prev   = prevMonth(month);
        const pmd    = prev ? (s.monthly[prev] || {}) : {};
        const net    = (md.money_in||0) - (md.money_out||0);

        let block = `THIS MONTH: ${month}
Income : ${fmtPlain(md.money_in||0)}
Expenses: ${fmtPlain(md.money_out||0)}
Net Flow: ${fmtPlain(net)}  ${net >= 0 ? 'SURPLUS' : 'DEFICIT'}
Monthly Income Set: ${fmtPlain(income)}
`;
        if (prev) {
            const dIn  = (md.money_in||0)  - (pmd.money_in||0);
            const dOut = (md.money_out||0) - (pmd.money_out||0);
            block += `\nvs LAST MONTH (${prev})
Income change: ${dIn >= 0 ? '+' : ''}${fmtPlain(dIn)}
Spend change : ${dOut >= 0 ? '+' : ''}${fmtPlain(dOut)}
`;
        }

        block += `\nBUDGET vs ACTUAL:\n`;
        buildBudgetRows(month).forEach(r => {
            const status = r.variance >= 0 ? `Surplus +${fmtPlain(r.variance)}` : `DEFICIT ${fmtPlain(r.variance)}`;
            block += `  ${r.cat}: Budget ${fmtPlain(r.allocated)} | Actual ${fmtPlain(r.spent)} | ${status}\n`;
        });

        block += `\nMONEY IN BREAKDOWN:\n`;
        const catsByMonth = (appData.combined_summary.categories_in_by_month || {})[month] || {};
        const incomeCats = ['Salary', 'Mpesa In', 'Loans and Overdrafts', 'Refunds'];
        incomeCats.forEach(cat => {
            block += `  ${cat}: KES ${(catsByMonth[cat] || 0).toFixed(2)}\n`;
        });
        const savingsDraw = catsByMonth['Savings Draw'] || 0;
        const totalIncome = incomeCats.reduce((sum, cat) => sum + (catsByMonth[cat] || 0), 0);
        block += `  Total Monthly Income: KES ${totalIncome.toFixed(2)}\n`;
        block += `  Savings Draw (excluded from income, your own money): KES ${savingsDraw.toFixed(2)}\n`;

        block += `\nLOAN REPAYMENT (money_out):\n`;
        const loanRepayment = catsByMonth['Loan Repayment'] || 0;
        block += `  Loan Repayment: KES ${loanRepayment.toFixed(2)}\n`;

        block += `\nM-PESA CATEGORIES:\n`;
        const mpesaCats = (typeof spentByMonthCache !== 'undefined' ? spentByMonthCache : {})[month] || {};
        Object.entries(mpesaCats).sort((a,b) => b[1]-a[1]).forEach(([cat, amt]) => {
            block += `  ${cat}: ${fmtPlain(amt)}\n`;
        });

        // Priority 5 fix: Add unclassified transaction count
        const unclassifiedCount = (appData.all_transactions||[]).filter(t => t.needs_review).length;
        if (unclassifiedCount > 0) {
            block += `\nNOTE: ${unclassifiedCount} transactions are still unclassified and excluded from category totals.\n`;
        }

        const focusList = Array.isArray(focuses) ? focuses : [focuses];
        focusList.forEach(f => { const m = FOCUS_MODIFIERS[f]; if (m) block += '\n' + m; });
        if (question) block += `\n\nUSER QUESTION: "${question}" \u2014 address this specifically.`;
        block += `\n\nWrite the report with the section markers: <!-- EXEC_SUMMARY --> <!-- KEY_FINDINGS --> <!-- BUDGET_ACTUAL --> <!-- RECOMMENDATIONS -->`;
        return block;
    }

    function buildAnnualPrompt(focuses, question) {
        const s = appData.combined_summary;
        const savingsRate = s.total_in > 0
            ? ((s.total_in - s.total_out) / s.total_in * 100).toFixed(1) : '0.0';

        let block = `ANNUAL OVERVIEW:
Total Money In : ${fmtPlain(s.total_in)}
Total Money Out: ${fmtPlain(s.total_out)}
Net Cash Flow  : ${fmtPlain(s.net)}
Savings Rate   : ${savingsRate}%
Transactions   : ${s.transaction_count}

`;

        // Priority 4 fix: Add budget context to annual prompt
        const income = getIncome();
        const annualIncome = income * 12;
        block += `MONTHLY INCOME TARGET: ${fmtPlain(income)} (Annual: ${fmtPlain(annualIncome)})

MONEY IN BREAKDOWN (ALL TIME):
`;
        const incomeCats = ['Salary', 'Mpesa In', 'Loans and Overdrafts', 'Refunds', 'Savings Draw'];
        incomeCats.forEach(cat => {
            block += `  ${cat}: KES ${(s.categories_in[cat] || 0).toFixed(2)}\n`;
        });

        block += `LOAN REPAYMENT (money_out, ALL TIME):\n`;
        block += `  Loan Repayment: KES ${(s.categories_out['Loan Repayment'] || 0).toFixed(2)}\n`;

        block += `BUDGET ALLOCATIONS:
`;
        Object.entries(typeof budgetConfig !== 'undefined' ? budgetConfig : {}).forEach(([cat, cfg]) => {
            const pct = parseFloat(cfg.pct) || 0;
            const monthly = income * (pct/100);
            block += `  ${cat}: ${pct}% → KES ${monthly.toLocaleString()}/mo (${fmtPlain(monthly*12)}/yr)\n`;
        });

        block += `\nPER-MONTH CATEGORY BREAKDOWN:\n`;
        Object.entries(s.monthly||{}).sort().forEach(([m, d]) => {
            const cats = (typeof spentByMonthCache !== 'undefined' ? spentByMonthCache : {})[m] || {};
            const catStr = Object.entries(cats).sort((a,b)=>b[1]-a[1]).slice(0,5)
                .map(([c,v]) => `${c}: ${fmtPlain(v)}`).join(', ');
            block += `  ${m}: ${catStr}\n`;
        });

        block += `\nMONTHLY BREAKDOWN:\n`;
        Object.entries(s.monthly||{}).sort().forEach(([m,d]) => {
            const net = (d.money_in||0) - (d.money_out||0);
            block += `  ${m}: IN ${fmtPlain(d.money_in||0)}  OUT ${fmtPlain(d.money_out||0)}  NET ${fmtPlain(net)}\n`;
        });

        block += `\nTOP CATEGORIES:\n`;
        Object.entries(s.categories_out||{}).sort((a,b)=>b[1]-a[1]).forEach(([cat,amt]) => {
            block += `  ${cat}: ${fmtPlain(amt)}\n`;
        });

        // Priority 5 fix: Add unclassified transaction count
        const unclassifiedCount = (appData.all_transactions||[]).filter(t => t.needs_review).length;
        if (unclassifiedCount > 0) {
            block += `\nNOTE: ${unclassifiedCount} transactions are still unclassified and excluded from category totals.\n`;
        }

        const focusList = Array.isArray(focuses) ? focuses : [focuses];
        focusList.forEach(f => { const m = FOCUS_MODIFIERS[f]; if (m) block += '\n' + m; });
        if (question) block += `\n\nUSER QUESTION: "${question}"`;
        block += `\n\nWrite the annual report with: <!-- EXEC_SUMMARY --> <!-- KEY_FINDINGS --> <!-- BUDGET_ACTUAL --> <!-- RECOMMENDATIONS -->`;
        return block;
    }

    function buildDailyPrompt(focuses, question) {
        const month = getRefMonth();
        const txns  = (appData.all_transactions||[]).filter(t => t.month===month && t.flow==='money_out');
        const dow   = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
        const dowTotals = new Array(7).fill(0), dowCounts = new Array(7).fill(0);
        const dayTotals = {};
        txns.forEach(tx => {
            const d = new Date(tx.date + 'T12:00:00');
            dowTotals[d.getDay()] += tx.amount;
            dowCounts[d.getDay()]++;
            dayTotals[tx.date] = (dayTotals[tx.date]||0) + tx.amount;
        });
        const totalSpend = txns.reduce((s,t) => s+t.amount, 0);
        const activeDays = Object.keys(dayTotals).length;

        let block = `DAILY SPEND (${month}):
Total Spend     : ${fmtPlain(totalSpend)}
Active Days     : ${activeDays}
Avg/Calendar Day: ${fmtPlain(totalSpend/30)}

`;

        // Priority 4 fix: Add budget context to daily prompt
        const income = getIncome();
        block += `MONTHLY INCOME: ${fmtPlain(income)}
DAILY BUDGET LIMIT (implied): ${fmtPlain(income / 30)}

MONEY IN BREAKDOWN:
`;
        const catsByMonth = (appData.combined_summary.categories_in_by_month || {})[month] || {};
        const incomeCats = ['Salary', 'Mpesa In', 'Loans and Overdrafts', 'Refunds'];
        incomeCats.forEach(cat => {
            block += `  ${cat}: KES ${(catsByMonth[cat] || 0).toFixed(2)}\n`;
        });
        const savingsDraw = catsByMonth['Savings Draw'] || 0;
        const totalIncome = incomeCats.reduce((sum, cat) => sum + (catsByMonth[cat] || 0), 0);
        block += `  Total Monthly Income: KES ${totalIncome.toFixed(2)}\n`;
        block += `  Savings Draw (excluded from income, your own money): KES ${savingsDraw.toFixed(2)}\n`;

        block += `LOAN REPAYMENT (money_out):\n`;
        const loanRepayment = catsByMonth['Loan Repayment'] || 0;
        block += `  Loan Repayment: KES ${loanRepayment.toFixed(2)}\n`;

        block += `CATEGORY BREAKDOWN THIS MONTH:
`;
        const spentMonth = (typeof spentByMonthCache !== 'undefined' ? spentByMonthCache : {})[month] || {};
        Object.entries(spentMonth).sort((a,b) => b[1]-a[1]).forEach(([cat, amt]) => {
            const cfg = (typeof budgetConfig !== 'undefined' ? budgetConfig : {})[cat];
            const allocated = cfg ? income * ((parseFloat(cfg.pct)||0)/100) : 0;
            block += `  ${cat}: Spent ${fmtPlain(amt)}${allocated ? ` / Budget ${fmtPlain(allocated)}` : ''}\n`;
        });

        block += `\nBY DAY OF WEEK:\n`;
        dow.forEach((name,i) => {
            block += `  ${name}: ${fmtPlain(dowTotals[i])} across ${dowCounts[i]} transactions\n`;
        });
        block += `\nTOP 5 SPEND DAYS:\n`;
        Object.entries(dayTotals).sort((a,b)=>b[1]-a[1]).slice(0,5).forEach(([date,amt]) => {
            const d = new Date(date + 'T12:00:00');
            block += `  ${date} (${dow[d.getDay()]}): ${fmtPlain(amt)}\n`;
        });

        // Priority 5 fix: Add unclassified transaction count
        const unclassifiedCount = (appData.all_transactions||[]).filter(t => t.needs_review).length;
        if (unclassifiedCount > 0) {
            block += `\nNOTE: ${unclassifiedCount} transactions are still unclassified and excluded from category totals.\n`;
        }

        const focusList = Array.isArray(focuses) ? focuses : [focuses];
        focusList.forEach(f => { const m = FOCUS_MODIFIERS[f]; if (m) block += '\n' + m; });
        if (question) block += `\n\nUSER QUESTION: "${question}"`;
        block += `\n\nWrite the daily pattern analysis with: <!-- EXEC_SUMMARY --> <!-- KEY_FINDINGS --> <!-- BUDGET_ACTUAL --> <!-- RECOMMENDATIONS -->`;
        return block;
    }

    function buildUserPrompt(period, focuses, question) {
        if (period === 'annual') return buildAnnualPrompt(focuses, question);
        if (period === 'daily')  return buildDailyPrompt(focuses, question);
        return buildMonthlyPrompt(focuses, question);
    }

    function parseOutputSections(raw) {
        const markers = ['EXEC_SUMMARY', 'KEY_FINDINGS', 'BUDGET_ACTUAL', 'RECOMMENDATIONS'];
        const result  = {};
        markers.forEach((key, i) => {
            const start = raw.indexOf(`<!-- ${key} -->`);
            if (start === -1) { result[key] = ''; return; }
            const contentStart = start + `<!-- ${key} -->`.length;
            const nextKey = markers[i + 1];
            const end = nextKey ? raw.indexOf(`<!-- ${nextKey} -->`) : raw.length;
            result[key] = (end === -1 ? raw.slice(contentStart) : raw.slice(contentStart, end)).trim();
        });
        if (Object.values(result).every(v => !v)) result['EXEC_SUMMARY'] = raw;
        return result;
    }

    const HISTORY_KEY = 'findash_ai_history';
    function getHistory() {
        try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch(_) { return []; }
    }
    function saveHistory(entry) {
        const hist = getHistory();
        hist.unshift(entry);
        if (hist.length > 10) hist.length = 10;
        localStorage.setItem(HISTORY_KEY, JSON.stringify(hist));
    }

    function getLiveSnapshot(period) {
        if (!appData) return { netFlow:0, moneyIn:0, moneyOut:0, txCount:0, label:'No data' };
        const s = appData.combined_summary;
        if (period === 'annual') {
            return { netFlow:s.net||0, moneyIn:s.total_in||0, moneyOut:s.total_out||0, txCount:s.transaction_count||0, label:'All time' };
        }
        const month = getRefMonth();
        const md    = (s.monthly||{})[month] || { money_in:0, money_out:0 };
        return {
            netFlow:  (md.money_in||0) - (md.money_out||0),
            moneyIn:  md.money_in  || 0,
            moneyOut: md.money_out || 0,
            txCount:  (appData.all_transactions||[]).filter(t => t.month === month).length,
            label:    month
        };
    }

    function buildTabHTML(period, activeFocuses, snap, history) {
        const month = getRefMonth();
        const periodLabel = period === 'annual' ? 'Annual' : period === 'daily' ? 'Daily patterns' : `Monthly \u2014 ${month}`;
        const netColor = snap.netFlow >= 0 ? '#22c55e' : '#ef4444';
        const netLabel = snap.netFlow >= 0 ? 'Surplus' : 'Deficit';

        const focusDefs = [
            { key:'full',      label:'Full Audit',         cls:'',          icon:'fa-chart-line' },
            { key:'savings',   label:'Savings',            cls:'savings',   icon:'fa-piggy-bank' },
            { key:'budget',    label:'Budget compliance',  cls:'budget',    icon:'fa-scale-balanced' },
            { key:'anomalies', label:'Flag unusual items', cls:'anomalies', icon:'fa-triangle-exclamation' },
            { key:'trends',    label:'Trends',             cls:'trends',    icon:'fa-arrow-trend-up' }
        ];

        const chipsHTML = focusDefs.map(f => {
            const active = activeFocuses.includes(f.key) ? `active ${f.cls}` : '';
            return `<button class="ai-chip ${active}" onclick="window.__aiToggleFocus('${f.key}')"><i class="fas ${f.icon}" aria-hidden="true"></i> ${f.label}</button>`;
        }).join('');

        const historyHTML = history.length === 0
            ? `<div style="padding:14px 12px;font-size:11px;color:var(--text-dim);">No previous reports yet.</div>`
            : history.map((h, i) => `<div class="ai-history-item" onclick="window.__aiLoadHistory(${i})"><div class="ai-h-dot done"></div><div><div class="ai-h-title">${h.periodLabel}</div><div class="ai-h-meta">${h.focuses.join(', ')} \u00b7 ${h.timestamp}</div></div></div>`).join('');

        const mkPeriodCards = (withMargin) => [
            { key:'monthly', icon:'fa-calendar-days',  title:'Monthly',       sub:`Budget vs actual \u00b7 ${month}` },
            { key:'annual',  icon:'fa-calendar-check', title:'Annual',        sub:'Full year \u00b7 trends + projection' },
            { key:'daily',   icon:'fa-chart-scatter',  title:'Daily patterns',sub:'Day-of-week behaviour' }
        ].map(p => `<div class="ai-period-card ${period===p.key?'selected':''}" ${withMargin?'style="margin-bottom:6px;"':''} onclick="window.__aiSetPeriod('${p.key}')"><i class="fas ${p.icon} ai-pc-icon"></i><div class="ai-pc-title">${p.title}</div><div class="ai-pc-sub">${p.sub}</div></div>`).join('');

        return `<style>
.ai-layout{display:grid;grid-template-columns:1fr 220px;gap:12px;align-items:start;}
.ai-col{display:flex;flex-direction:column;gap:10px;}
.ai-card{background:var(--surface);border:0.5px solid var(--border);border-radius:0;overflow:hidden;}
.ai-card-head{padding:10px 14px;border-bottom:0.5px solid var(--border);display:flex;align-items:center;justify-content:space-between;}
.ai-card-label{font-size:11px;font-weight:500;text-transform:uppercase;letter-spacing:.08em;color:var(--text-dim);}
.ai-step-tabs{display:flex;border-bottom:0.5px solid var(--border);}
.ai-step-tab{flex:1;padding:10px 6px;text-align:center;font-size:11px;font-weight:400;color:var(--text-dim);cursor:pointer;border-bottom:2px solid transparent;display:flex;flex-direction:column;align-items:center;gap:4px;transition:color .15s;}
.ai-step-tab.active{color:var(--blue-light);border-bottom-color:var(--blue);}
.ai-step-num{width:18px;height:18px;border-radius:50%;font-size:10px;font-weight:500;display:flex;align-items:center;justify-content:center;background:var(--surface-2);color:var(--text-dim);}
.ai-step-tab.active .ai-step-num{background:var(--blue-dim);color:var(--blue-light);}
.ai-step-tab.done .ai-step-num{background:rgba(34,197,94,.15);color:#22c55e;}
.ai-period-grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;padding:14px;}
.ai-period-card{border:0.5px solid var(--border);border-radius:0;padding:10px;cursor:pointer;transition:all .15s;}
.ai-period-card.selected{border-color:var(--blue);background:var(--blue-dim);}
.ai-pc-icon{font-size:15px;color:var(--text-dim);margin-bottom:5px;display:block;}
.ai-period-card.selected .ai-pc-icon{color:var(--blue-light);}
.ai-pc-title{font-size:12px;font-weight:500;color:var(--text);}
.ai-pc-sub{font-size:10px;color:var(--text-dim);margin-top:2px;}
.ai-chips{display:flex;gap:6px;flex-wrap:wrap;padding:10px 14px;}
.ai-chip{padding:5px 11px;border-radius:0;font-size:11px;font-weight:400;cursor:pointer;border:0.5px solid var(--border);color:var(--text-dim);background:var(--surface-2);transition:all .15s;display:flex;align-items:center;gap:5px;}
.ai-chip.active{background:var(--blue-dim);color:var(--blue-light);border-color:var(--blue);}
.ai-chip.active.savings{background:rgba(34,197,94,.12);color:#22c55e;border-color:#22c55e;}
.ai-chip.active.anomalies{background:rgba(239,68,68,.12);color:#ef4444;border-color:#ef4444;}
.ai-chip.active.budget{background:rgba(201,168,76,.15);color:var(--gold-light);border-color:var(--gold);}
.ai-chip.active.trends{background:rgba(167,139,250,.12);color:#a78bfa;border-color:#a78bfa;}
.ai-question-row{padding:0 14px 14px;display:flex;gap:8px;}
.ai-q-input{flex:1;font-size:12px;padding:7px 10px;border-radius:0;border:0.5px solid var(--border);background:var(--surface-2);color:var(--text-muted);font-family:inherit;outline:none;}
.ai-q-input:focus{border-color:var(--blue);}
.ai-divider{height:0.5px;background:var(--border);margin:0 14px;}
.ai-gen-row{padding:12px 14px;display:flex;align-items:center;justify-content:space-between;}
.ai-btn-primary{background:var(--blue);color:#fff;border:none;border-radius:0;padding:8px 18px;font-size:12px;font-weight:500;cursor:pointer;display:flex;align-items:center;gap:6px;transition:opacity .15s;}
.ai-btn-primary:disabled{opacity:.5;cursor:not-allowed;}
.ai-btn-ghost{background:transparent;border:0.5px solid var(--border);border-radius:0;padding:7px 12px;font-size:11px;color:var(--text-dim);cursor:pointer;display:flex;align-items:center;gap:5px;}
.ai-loading-wrap{display:none;text-align:center;padding:40px 20px;}
.ai-spinner{width:28px;height:28px;border:2px solid var(--border);border-top-color:var(--blue);border-radius:50%;animation:aispin 0.8s linear infinite;margin:0 auto 14px;}
@keyframes aispin{to{transform:rotate(360deg);}}
.ai-output-area{padding:14px;}
.ai-output-section{margin-bottom:14px;}
.ai-section-label{font-size:10px;font-weight:500;text-transform:uppercase;letter-spacing:.08em;color:var(--text-dim);margin-bottom:6px;padding-bottom:5px;border-bottom:0.5px solid var(--border);display:flex;align-items:center;gap:6px;}
.ai-section-dot{width:6px;height:6px;border-radius:50%;}
.ai-section-body{font-size:12px;color:var(--text-muted);line-height:1.7;background:var(--surface-2);border-radius:0;padding:10px 12px;}
.ai-section-body h3,.ai-section-body h4{color:var(--text);font-size:13px;font-weight:500;margin-bottom:6px;}
.ai-section-body ul{padding-left:16px;}
.ai-section-body li{margin-bottom:4px;}
.ai-section-body table{width:100%;border-collapse:collapse;font-size:11px;}
.ai-section-body th,.ai-section-body td{padding:5px 8px;border-bottom:0.5px solid var(--border);text-align:left;}
.ai-section-body th{color:var(--text-dim);font-weight:400;}
.ai-action-row{display:flex;gap:6px;padding:10px 14px;border-top:0.5px solid var(--border);}
.ai-action-btn{flex:1;padding:7px;font-size:11px;border-radius:0;border:0.5px solid var(--border);color:var(--text-dim);background:var(--surface);cursor:pointer;display:flex;align-items:center;justify-content:center;gap:5px;transition:background .15s;}
.ai-action-btn:hover{background:var(--surface-3);}
.ai-action-btn.primary-action{background:var(--blue-dim);color:var(--blue-light);border-color:var(--blue);}
.ai-action-btn.primary-action:hover{background:rgba(26,127,212,.25);}
.ai-error{color:var(--red);font-size:12px;padding:14px;line-height:1.6;}
.ai-stat-mini{padding:10px 12px;}
.ai-s-label{font-size:10px;color:var(--text-dim);margin-bottom:3px;}
.ai-s-val{font-size:15px;font-weight:400;color:var(--text);font-family:'JetBrains Mono',monospace;}
.ai-s-sub{font-size:10px;color:var(--text-dim);margin-top:1px;}
.ai-stat-divider{height:0.5px;background:var(--border);margin:0 12px;}
.ai-history-item{padding:8px 12px;display:flex;gap:8px;align-items:flex-start;border-bottom:0.5px solid var(--border);cursor:pointer;transition:background .12s;}
.ai-history-item:last-child{border:none;}
.ai-history-item:hover{background:var(--surface-2);}
.ai-h-dot{width:6px;height:6px;border-radius:50%;background:var(--surface-3);border:0.5px solid var(--border-2);margin-top:4px;flex-shrink:0;}
.ai-h-dot.done{background:#22c55e;border-color:#22c55e;}
.ai-h-title{font-size:11px;font-weight:500;color:var(--text-muted);}
.ai-h-meta{font-size:10px;color:var(--text-dim);margin-top:1px;}
.ai-annotation{font-size:10px;color:var(--text-dim);font-style:italic;padding:6px 14px 10px;}
</style>

<div class="page-header">
  <div class="page-title">AI Financial Analysis</div>
  <div class="page-sub">Pick a period, pick a focus, generate \u2014 three steps to a full report.</div>
</div>

<div class="ai-layout">
  <div class="ai-col">
    <div class="ai-card" id="ai-step-card">
      <div class="ai-step-tabs">
        <div class="ai-step-tab done" id="ai-step-1"><div class="ai-step-num">\u2713</div><span>Period</span></div>
        <div class="ai-step-tab active" id="ai-step-2"><div class="ai-step-num">2</div><span>Focus</span></div>
        <div class="ai-step-tab" id="ai-step-3"><div class="ai-step-num">3</div><span>Generate</span></div>
      </div>
      <div style="padding:10px 14px 0;" id="ai-period-collapsed">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
          <span style="font-size:11px;font-weight:500;color:var(--text-dim);text-transform:uppercase;letter-spacing:.07em;">Analysis period</span>
          <button class="ai-btn-ghost" style="padding:3px 9px;font-size:10px;" onclick="window.__aiExpandPeriod()">Change</button>
        </div>
        <div style="display:flex;gap:6px;margin-bottom:12px;">
          <div id="ai-period-badge" style="background:var(--blue-dim);border:0.5px solid var(--blue);border-radius:0;padding:5px 10px;font-size:11px;font-weight:500;color:var(--blue-light);display:flex;align-items:center;gap:5px;">
            <i class="fas fa-calendar-days"></i> ${periodLabel}
          </div>
        </div>
        <div class="ai-divider"></div>
      </div>
      <div id="ai-period-expanded" style="display:none;">
        <div class="ai-period-grid">${mkPeriodCards(false)}</div>
        <div class="ai-divider"></div>
      </div>
      <div style="padding:10px 14px 2px;font-size:11px;font-weight:500;color:var(--text-dim);text-transform:uppercase;letter-spacing:.07em;">Analysis focus <span style="font-weight:300;text-transform:none;letter-spacing:0;font-size:10px;">\u2014 pick one or more</span></div>
      <div class="ai-chips">${chipsHTML}</div>
      <div style="padding:0 14px 4px;font-size:10px;color:var(--text-dim);">Custom question (optional)</div>
      <div class="ai-question-row">
        <input class="ai-q-input" type="text" id="ai-question" placeholder="e.g. Where did most of my food spend go?">
      </div>
      <div class="ai-divider"></div>
      <div class="ai-gen-row">
        <button class="ai-btn-primary" id="ai-run-btn" onclick="window.runAIAnalysis()">
          <i class="fas fa-sparkles"></i> Generate report
        </button>
        <span style="font-size:10px;color:var(--text-dim);font-style:italic;" id="ai-prompt-hint">${periodLabel} \u00b7 ${activeFocuses.join(' + ')}</span>
      </div>
    </div>

    <div class="ai-card ai-loading-wrap" id="ai-loading">
      <div class="ai-spinner"></div>
      <div style="font-size:13px;font-weight:300;color:var(--text-muted);">Analysing your financial data\u2026</div>
      <div style="font-size:11px;color:var(--text-dim);margin-top:5px;">Building insights with ${AI_LABEL}</div>
    </div>

    <div class="ai-card" id="ai-output-card" style="display:none;">
      <div class="ai-card-head">
        <span class="ai-card-label"><i class="fas fa-sparkles" style="color:var(--gold);margin-right:5px;"></i>Analysis Result</span>
      </div>
      <div class="ai-output-area">
        <div class="ai-output-section">
          <div class="ai-section-label"><div class="ai-section-dot" style="background:var(--blue-light);"></div>Executive Summary</div>
          <div class="ai-section-body" id="ai-sect-exec"></div>
        </div>
        <div class="ai-output-section">
          <div class="ai-section-label"><div class="ai-section-dot" style="background:var(--gold);"></div>Key Findings</div>
          <div class="ai-section-body" id="ai-sect-findings"></div>
        </div>
        <div class="ai-output-section">
          <div class="ai-section-label"><div class="ai-section-dot" style="background:#ef4444;"></div>Budget vs Actual</div>
          <div class="ai-section-body" id="ai-sect-budget"></div>
        </div>
        <div class="ai-output-section">
          <div class="ai-section-label"><div class="ai-section-dot" style="background:#a78bfa;"></div>Recommendations</div>
          <div class="ai-section-body" id="ai-sect-recs"></div>
        </div>
      </div>
      <div class="ai-action-row">
        <button class="ai-action-btn primary-action" onclick="saveReportAsPDF()"><i class="fas fa-file-pdf"></i> Save PDF</button>
        <button class="ai-action-btn" onclick="window.__aiExportData()"><i class="fas fa-table-cells"></i> Export data</button>
        <button class="ai-action-btn" onclick="window.__aiSendToBudget()"><i class="fas fa-paper-plane"></i> Send to Budget tab</button>
      </div>
      <div class="ai-annotation" id="ai-stamp"></div>
    </div>
  </div>

  <div class="ai-col">
    <div class="ai-card">
      <div class="ai-card-head">
        <span class="ai-card-label">Live snapshot</span>
        <span style="font-size:9px;color:var(--text-dim);">${snap.label}</span>
      </div>
      <div class="ai-stat-mini"><div class="ai-s-label">Net flow</div><div class="ai-s-val" style="color:${netColor};">${fmtPlain(snap.netFlow)}</div><div class="ai-s-sub">${netLabel}</div></div>
      <div class="ai-stat-divider"></div>
      <div class="ai-stat-mini"><div class="ai-s-label">Money in</div><div class="ai-s-val" style="color:#22c55e;">${fmtPlain(snap.moneyIn)}</div></div>
      <div class="ai-stat-divider"></div>
      <div class="ai-stat-mini"><div class="ai-s-label">Money out</div><div class="ai-s-val" style="color:#ef4444;">${fmtPlain(snap.moneyOut)}</div></div>
      <div class="ai-stat-divider"></div>
      <div class="ai-stat-mini"><div class="ai-s-label">Transactions</div><div class="ai-s-val">${snap.txCount.toLocaleString()}</div></div>
    </div>

    <div class="ai-card">
      <div class="ai-card-head"><span class="ai-card-label">Report history</span></div>
      ${historyHTML}
    </div>

    <div class="ai-card">
      <div class="ai-card-head"><span class="ai-card-label">Switch period</span></div>
      <div style="padding:10px;">${mkPeriodCards(true)}</div>
    </div>
  </div>
</div>`;
    }

    let _period  = 'monthly';
    let _focuses = ['full'];
    let _lastOutputSections = {};

    window.initAITab = function () {
        const container = document.getElementById('tab-ai');
        if (!container) return;
        const snap    = getLiveSnapshot(_period);
        const history = getHistory();
        
        // Build the main AI tab content
        container.innerHTML = buildTabHTML(_period, _focuses, snap, history);
        
        // Add auditor module after the main content
        const auditorHTML = `
            <div class="card" id="ai-auditor-card" style="margin-top: 20px;">
                <div class="card-header">
                    <span class="card-title"><i class="fas fa-shield-halved" style="color:var(--blue-light);margin-right:6px;"></i>Integrity & System Auditor</span>
                    <button class="btn btn-outline" onclick="window.runSystemAudit()" style="font-size:11px; padding:4px 8px;" id="ai-audit-btn">
                        <i class="fas fa-play"></i> Run Audit
                    </button>
                </div>
                <div style="padding:16px;font-size:12px;color:var(--text-muted);" id="ai-auditor-log">
                    <em>System auditor runs quietly in the background. No critical issues detected recently.</em>
                </div>
            </div>
        `;
        container.innerHTML += auditorHTML;
    };

    window.__aiToggleFocus = function (key) {
        if (key === 'full') {
            _focuses = ['full'];
        } else {
            _focuses = _focuses.filter(f => f !== 'full');
            if (_focuses.includes(key)) {
                _focuses = _focuses.filter(f => f !== key);
                if (_focuses.length === 0) _focuses = ['full'];
            } else {
                _focuses.push(key);
            }
        }
        const clsMap = { full:'', savings:'savings', budget:'budget', anomalies:'anomalies', trends:'trends' };
        document.querySelectorAll('.ai-chip').forEach(btn => {
            const m = btn.getAttribute('onclick')?.match(/'(\w+)'/);
            if (!m) return;
            const fKey = m[1];
            const isActive = _focuses.includes(fKey);
            btn.className = `ai-chip ${isActive ? 'active ' + (clsMap[fKey] || '') : ''}`.trim();
        });
        const hint = document.getElementById('ai-prompt-hint');
        if (hint) {
            const month = getRefMonth();
            const pLabel = _period === 'annual' ? 'Annual' : _period === 'daily' ? 'Daily' : `Monthly (${month})`;
            hint.textContent = `${pLabel} \u00b7 ${_focuses.join(' + ')}`;
        }
    };

    window.__aiSetPeriod = function (key) {
        _period = key;
        window.initAITab();
    };

    window.__aiExpandPeriod = function () {
        const collapsed = document.getElementById('ai-period-collapsed');
        const expanded  = document.getElementById('ai-period-expanded');
        const step1     = document.getElementById('ai-step-1');
        if (!collapsed || !expanded) return;
        collapsed.style.display = 'none';
        expanded.style.display  = '';
        if (step1) { step1.className = 'ai-step-tab active'; step1.querySelector('.ai-step-num').textContent = '1'; }
    };

    window.__aiLoadHistory = function (index) {
        const hist  = getHistory();
        const entry = hist[index];
        if (!entry) return;
        _period  = entry.period;
        _focuses = entry.focuses;
        window.initAITab();
        setTimeout(() => renderOutput(entry.sections, entry.period, entry.focuses, entry.timestamp), 50);
    };

    window.__aiExportData = function () {
        if (!appData) return;
        const month = getRefMonth();
        const rows  = buildBudgetRows(month);
        const lines = ['Category,Budgeted,Actual,Variance'];
        rows.forEach(r => { lines.push(`${r.cat},${r.allocated.toFixed(2)},${r.spent.toFixed(2)},${(r.allocated-r.spent).toFixed(2)}`); });
        const blob = new Blob([lines.join('\n')], { type:'text/csv' });
        const url  = URL.createObjectURL(blob);
        const a    = document.createElement('a');
        a.href = url; a.download = `findash-${month}.csv`; a.click();
        URL.revokeObjectURL(url);
    };

    window.__aiSendToBudget = function () {
        const nav = document.getElementById('nav-budgets');
        if (nav) switchTab('tab-budgets', nav);
        else alert('Budget tab not found.');
    };

    function renderOutput(sections, period, focuses, timestamp) {
        const outputCard = document.getElementById('ai-output-card');
        const loadingEl  = document.getElementById('ai-loading');
        if (!outputCard) return;

        ['exec','findings','budget','recs'].forEach(id => {
            const el = document.getElementById(`ai-sect-${id}`);
            if (el) el.innerHTML = '<em style="color:var(--text-dim)">\u2014</em>';
        });

        const map = { exec:'EXEC_SUMMARY', findings:'KEY_FINDINGS', budget:'BUDGET_ACTUAL', recs:'RECOMMENDATIONS' };
        Object.entries(map).forEach(([id, key]) => {
            const el = document.getElementById(`ai-sect-${id}`);
            if (el && sections[key]) el.innerHTML = sections[key];
        });

        const stamp = document.getElementById('ai-stamp');
        if (stamp) stamp.textContent = timestamp || `Generated via Groq \u00b7 ${GROQ_MODEL} \u00b7 ${new Date().toLocaleString()}`;

        if (loadingEl) loadingEl.style.display = 'none';
        outputCard.style.display = '';

        const step3 = document.getElementById('ai-step-3');
        if (step3) { step3.className = 'ai-step-tab done'; step3.querySelector('.ai-step-num').textContent = '\u2713'; }
    }

    window.runAIAnalysis = async () => {
        if (!appData) {
            alert('No financial data loaded. Run parse_mpesa.py or use the Upload tab.');
            return;
        }

        const question   = document.getElementById('ai-question')?.value?.trim() || '';
        const outputCard = document.getElementById('ai-output-card');
        const loadingEl  = document.getElementById('ai-loading');
        const runBtn     = document.getElementById('ai-run-btn');

        if (outputCard) outputCard.style.display = 'none';
        if (loadingEl)  loadingEl.style.display  = '';
        if (runBtn)     runBtn.disabled = true;

        const step2 = document.getElementById('ai-step-2');
        const step3 = document.getElementById('ai-step-3');
        if (step2) { step2.className = 'ai-step-tab done'; step2.querySelector('.ai-step-num').textContent = '\u2713'; }
        if (step3) { step3.className = 'ai-step-tab active'; }

        try {
            const userPrompt = buildUserPrompt(_period, _focuses, question);
            
            // Show the UI immediately for streaming
            const month       = getRefMonth();
            const periodLabel = _period === 'annual' ? 'Annual' : _period === 'daily' ? 'Daily patterns' : `Monthly \u2014 ${month}`;
            const ts          = `Generated via Groq \u00b7 ${GROQ_MODEL} \u00b7 ${new Date().toLocaleString()}`;
            
            if (loadingEl) loadingEl.style.display = 'none';
            if (outputCard) outputCard.style.display = '';
            
            // Render empty initial state
            renderOutput({exec:'', findings:'', budget:'', recs:''}, _period, _focuses, ts);

            let raw = '';
            await groq(SYSTEM_PROMPT, userPrompt, 1800, (chunkText) => {
                raw = cleanOutput(chunkText);
                const sections = parseOutputSections(raw);
                
                // Add blink cursor to currently active section
                const activeKey = sections['RECOMMENDATIONS'] ? 'RECOMMENDATIONS' 
                                : sections['BUDGET_ACTUAL'] ? 'BUDGET_ACTUAL' 
                                : sections['KEY_FINDINGS'] ? 'KEY_FINDINGS' 
                                : 'EXEC_SUMMARY';
                if (sections[activeKey]) {
                    sections[activeKey] += '<span style="display:inline-block;width:6px;height:12px;background:var(--blue-light);margin-left:4px;animation:blink 1s step-end infinite;vertical-align:baseline;"></span>';
                }

                renderOutput(sections, _period, _focuses, ts);
            });
            
            const sections = parseOutputSections(cleanOutput(raw));

            _lastOutputSections = sections;

            // Already handled above
            // const month       = getRefMonth();
            // const periodLabel = _period === 'annual' ? 'Annual' : _period === 'daily' ? 'Daily patterns' : `Monthly \u2014 ${month}`;
            // const ts          = `Generated via Groq \u00b7 ${GROQ_MODEL} \u00b7 ${new Date().toLocaleString()}`;

            saveHistory({ periodLabel, period:_period, focuses:[..._focuses], sections, timestamp:ts });
            renderOutput(sections, _period, _focuses, ts);

        } catch (e) {
            if (loadingEl) loadingEl.style.display = 'none';
            if (outputCard) outputCard.style.display = '';

            const execEl = document.getElementById('ai-sect-exec');
            if (execEl) {
                execEl.innerHTML = `<div class="ai-error"><strong>Error generating analysis:</strong><br>${e.message}<br><br><span style="font-size:11px;color:var(--text-dim);">HTTP 400 = invalid model name (already fixed in this update)<br>HTTP 401 = Groq API key invalid/expired<br>HTTP 429 = rate limit hit, wait a minute and retry</span></div>`;
            }
            ['ai-sect-findings','ai-sect-budget','ai-sect-recs'].forEach(id => {
                const el = document.getElementById(id);
                if (el) el.innerHTML = '<em style="color:var(--text-dim)">\u2014</em>';
            });
            if (step3 && step3.className.includes('active')) {
                step3.className = 'ai-step-tab';
            }
        } finally {
            if (runBtn) runBtn.disabled = false;
        }
    };

    window.runBudgetAIReview = async () => {
        if (!appData) { alert('No financial data loaded.'); return; }
        const btn    = document.getElementById('budget-ai-btn');
        const card   = document.getElementById('budget-ai-card');
        const loadEl = document.getElementById('budget-ai-loading');
        if (btn)    btn.disabled    = true;
        if (card)   card.style.display   = 'none';
        if (loadEl) loadEl.style.display = '';

        try {
            const userPrompt = buildMonthlyPrompt(['budget'], '');
            
            // Show UI immediately
            if (card) card.style.display = '';
            const outEl = document.getElementById('budget-ai-output');
            if (outEl) outEl.innerHTML = '<span style="display:inline-block;width:6px;height:12px;background:var(--blue-light);margin-left:4px;animation:blink 1s step-end infinite;vertical-align:baseline;"></span>';

            let plain = '';
            await groq(SYSTEM_PROMPT, userPrompt, 1400, (chunkText) => {
                plain = cleanOutput(chunkText);
                if (outEl) outEl.innerHTML = plain + '<span style="display:inline-block;width:6px;height:12px;background:var(--blue-light);margin-left:4px;animation:blink 1s step-end infinite;vertical-align:baseline;"></span>';
            });
            
            if (outEl) outEl.innerHTML = plain;
            if (typeof budgetAINarrative !== 'undefined')      window.budgetAINarrative      = plain;
            if (typeof budgetAINarrativePlain !== 'undefined') window.budgetAINarrativePlain = plain.replace(/<[^>]+>/g, ' ');
            if (typeof lastBudgetReportMonth !== 'undefined')  window.lastBudgetReportMonth  = getRefMonth();
            if (card) card.style.display = '';
            const printEl = document.getElementById('print-ai-narrative');
            if (printEl) printEl.innerHTML = plain;
        } catch (e) {
            const outEl = document.getElementById('budget-ai-output');
            if (outEl) outEl.innerHTML = `<div style="color:var(--red);">Error: ${e.message}</div>`;
            if (card) card.style.display = '';
        } finally {
            if (loadEl) loadEl.style.display = 'none';
            if (btn)    btn.disabled = false;
        }
    };

    window.saveReportAsPDF = () => {
        if (!appData) { alert('No financial data loaded.'); return; }

        const execHTML = document.getElementById('ai-sect-exec')?.innerHTML || '';
        if (!execHTML || execHTML.includes('ai-error')) {
            alert('Generate an analysis first before saving as PDF.');
            return;
        }

        const s      = appData.combined_summary;
        const month  = getRefMonth();
        const income = getIncome();
        const rows   = buildBudgetRows(month);
        const pLabel = { monthly:'Monthly Analysis', annual:'Annual Review', daily:'Daily Patterns' }[_period] || 'Analysis';

        const budgetRows = rows.map(r => {
            const c = r.variance >= 0 ? '#16a34a' : '#dc2626';
            return `<tr><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">${r.cat}</td><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;">${r.pct.toFixed(1)}%</td><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;">${fmtPlain(r.allocated)}</td><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;">${fmtPlain(r.spent)}</td><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;color:${c};">${r.variance>=0?'+':''}${fmtPlain(r.variance)}</td><td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:center;color:${c};">${r.variance>=0?'Under':'Over'}</td></tr>`;
        }).join('');

        const sections = ['exec','findings','budget','recs'];
        const fullHTML = sections.map(id => document.getElementById(`ai-sect-${id}`)?.innerHTML || '').join('<hr style="border:none;border-top:1px solid #e5e7eb;margin:16px 0;">');

        const html = `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>FinDash Pro \u2014 ${pLabel}</title><style>body{font-family:Inter,'Segoe UI',sans-serif;color:#111;font-size:13px;margin:24px;}h1{font-size:20px;font-weight:400;margin:0 0 4px;}h2{font-size:14px;font-weight:400;margin:24px 0 8px;border-bottom:1px solid #e5e7eb;padding-bottom:6px;}table{width:100%;border-collapse:collapse;font-size:11px;margin-bottom:16px;}th{text-align:left;padding:7px 8px;background:#f9fafb;border-bottom:1px solid #e5e7eb;font-weight:400;}.footer{font-size:10px;color:#9ca3af;margin-top:32px;padding-top:10px;border-top:1px solid #e5e7eb;text-align:center;}</style></head><body><div style="display:flex;justify-content:space-between;border-bottom:2px solid #c9a84c;padding-bottom:14px;margin-bottom:20px;"><div><h1>FinDash Pro \u2014 ${pLabel}</h1><div style="font-size:11px;color:#555;">Period: ${month||'All time'} \u00b7 Generated ${new Date().toLocaleDateString('en-GB',{day:'2-digit',month:'long',year:'numeric'})}</div></div></div><h2>AI Analysis</h2><div style="padding:14px;border:1px solid #e5e7eb;background:#f9fafb;line-height:1.8;">${fullHTML}</div><h2>Budget vs Actual (${month})</h2><table><thead><tr><th>Category</th><th style="text-align:right;">%</th><th style="text-align:right;">Budgeted</th><th style="text-align:right;">Actual</th><th style="text-align:right;">Variance</th><th style="text-align:center;">Status</th></tr></thead><tbody>${budgetRows}</tbody></table><div class="footer">Generated by FinDash Pro \u00b7 Confidential</div></body></html>`;

        const win = window.open('', '_blank');
        if (!win) { alert('Pop-ups are blocked. Please allow pop-ups for this site.'); return; }
        win.document.write(html);
        win.document.close();
        setTimeout(() => { win.focus(); win.print(); }, 800);
    };

    // Patch switchTab to init AI tab on open.
    // AI Insights is now relocated inside the Analytics tab (#tab-ai is a plain
    // nested div there, no longer its own top-level switchable tab), so this
    // fires when Analytics opens rather than a dedicated 'tab-ai'.
    const _origSwitchTab = window.switchTab;
    window.switchTab = function (tabId, navEl) {
        if (typeof _origSwitchTab === 'function') _origSwitchTab(tabId, navEl);
        if (tabId === 'tab-analytics') setTimeout(window.initAITab, 0);
    };

    if (document.getElementById('tab-analytics')?.classList?.contains('active')) {
        window.initAITab();
    }

    document.getElementById('monthly-income-input')?.addEventListener('blur', (e) => {
        let val = parseFloat((e.target.value || '').replace(/,/g, ''));
        if (isNaN(val)) return; // Allow empty input
        if (val < 0) val = 0;
        if (val > 10000000) val = 10000000;
        // Re-format with thousands separators (defined in index.html)
        if (typeof window.formatIncomeInput === 'function') {
            e.target.value = String(val);
            window.formatIncomeInput();
        }
    });

    // --- SYSTEM AUDITOR ---
    const SYSTEM_AUDITOR_PROMPT = `You are a strict data integrity auditor reviewing a personal finance application's recent transactions.
Your job is to look for:
1. Suspicious duplicates (exact same amount and exact same date/time for same counterparty).
2. Categorization anomalies (e.g. KFC categorized as 'Rent').
3. Wildly unusual spending spikes compared to the user's norm.
4. Any data corruption or missing fields.

Output exactly one of these two responses:
If everything looks normal, output EXACTLY: "ALL_CLEAR"
If you find anomalies, output a short HTML unordered list (<ul><li>...</li></ul>) detailing the specific warnings. Be concise. NO markdown, NO markdown fences.`;

    window.runSystemAudit = async function() {
        const btn = document.getElementById('ai-audit-btn');
        const log = document.getElementById('ai-auditor-log');
        const bell = document.getElementById('audit-bell');
        const badge = document.getElementById('audit-badge');
        
        if (!appData || !appData.all_transactions) return;
        
        if (btn) {
            btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Auditing...';
            btn.disabled = true;
        }
        if (log) log.innerHTML = '<em>Running deep background scan of recent transactions...</em>';

        // Get 50 most recent transactions for the audit
        const recentTx = appData.all_transactions.slice(0, 50).map(t => 
            `${t.date} | ${t.category} | ${t.counterparty || t.counterpart} | KES ${t.amount}`
        ).join('\n');
        
        const userPrompt = `RECENT TRANSACTIONS:\n${recentTx}\n\nReview the above and output ALL_CLEAR if stable, or an HTML <ul> with warnings.`;

        try {
            let fullResponse = '';
            await groq(SYSTEM_AUDITOR_PROMPT, userPrompt, 500, (chunk) => {
                fullResponse = chunk;
            });
            
            fullResponse = fullResponse.trim();
            
            if (fullResponse.includes('ALL_CLEAR')) {
                if (log) log.innerHTML = '<span style="color:var(--green);"><i class="fas fa-check-circle"></i> System auditor ran successfully. No critical anomalies or categorization errors detected in recent data.</span>';
                if (bell) bell.style.color = 'var(--text-muted)';
                if (badge) badge.style.display = 'none';
            } else {
                // Remove any markdown formatting if the LLM hallucinated it
                let cleanHTML = fullResponse.replace(/```html/g, '').replace(/```/g, '').trim();
                if (log) log.innerHTML = `<span style="color:var(--red);font-weight:400;"><i class="fas fa-triangle-exclamation"></i> Auditor flagged the following issues:</span><br><br>${cleanHTML}`;
                if (bell) bell.style.color = 'var(--gold)';
                if (badge) badge.style.display = 'block';
            }
        } catch (e) {
            if (log) log.innerHTML = `<span style="color:var(--red);">Audit failed: ${e.message}</span>`;
        }
        
        if (btn) {
            btn.innerHTML = '<i class="fas fa-play"></i> Run Audit';
            btn.disabled = false;
        }
    };

    // Automatically run the audit once data is loaded (simulating the background cron)
    const _origLoadData = window.loadData;
    if (typeof _origLoadData === 'function') {
        window.loadData = async function() {
            await _origLoadData();
            // Wait 5 seconds after load to not block initial render, then run silent audit
            setTimeout(() => {
                if (document.getElementById('ai-auditor-log')) {
                    window.runSystemAudit();
                }
            }, 5000);
        };
    }
})();
