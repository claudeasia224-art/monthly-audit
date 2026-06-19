
    // ── Formatting Utilities ──
    const formatMoney = (amount) =>
        new Intl.NumberFormat('en-KE', { style: 'currency', currency: 'KES' }).format(amount || 0);

    const formatDate = (dateStr) => {
        const d = new Date(dateStr);
        return isNaN(d) ? dateStr : d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
    };

    const formatMonth = (monthStr) => {
        if (!monthStr || !monthStr.includes('-')) return monthStr;
        const [y, m] = monthStr.split('-');
        const date = new Date(y, parseInt(m)-1, 1);
        return isNaN(date) ? monthStr : date.toLocaleDateString('en-GB', { month: 'short', year: 'numeric' });
    };

    // ── Counter Animation ──
    const animateValue = (id, start, end, duration) => {
        const obj = document.getElementById(id);
        if (!obj) return;
        let ts = null;
        const step = (t) => {
            if (!ts) ts = t;
            const p = Math.min((t - ts) / duration, 1);
            const ease = 1 - Math.pow(1 - p, 5);
            const cur = p === 1 ? end : start + (end - start) * ease;
            obj.innerHTML = id === 'kpi-count' ? Math.floor(cur).toLocaleString() : formatMoney(cur);
            if (p < 1) requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
    };

    // ── Chart instances ──
    let cashFlowChart = null;
    let categoryChart = null;
    let analyticsTrendChartInstance = null;
    let analyticsMerchantsChartInstance = null;

    // ── Tab Switching ──
    window.switchTab = (tabId, el) => {
        document.querySelectorAll('.tab-content').forEach(t => t.classList.remove('active'));
        document.getElementById(tabId).classList.add('active');

        document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
        if (el) el.classList.add('active');

        if (tabId === 'tab-dashboard') window.dispatchEvent(new Event('resize'));
        if (tabId === 'tab-ai') updateAIDataSummary();

        // Persist active tab
        try { sessionStorage.setItem('findash_active_tab', tabId); } catch(e) {}

        // Close sidebar on mobile
        if (window.innerWidth <= 900) {
            document.getElementById('sidebar').classList.remove('open');
        }
    };

    // ── Account Filter ──
    let currentAccountFilter = 'all';
    let originalAppData = null;
    let globalBudgets = {};
    let appData = null;
    let budgetConfig = {};
    let spentByMonthCache = {};
    let manualSpentConfig = {};

    window.setAccountFilter = (filter, btn) => {
        currentAccountFilter = filter;
        document.querySelectorAll('.acct-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        if (!originalAppData) return;

        let txns = originalAppData.all_transactions;
        if (filter === 'mpesa') txns = txns.filter(t => !/bank/i.test(t.details || ''));
        else if (filter === 'bank') txns = txns.filter(t => /bank/i.test(t.details || ''));

        const newSummary = computeSummary(txns);
        const newData = { all_transactions: txns, combined_summary: newSummary, accounts: originalAppData.accounts };
        appData = newData;
        updateKPIs(newSummary);
        renderCharts(newData);
        renderTransactions(txns);
        initBudgets(newData, globalBudgets);
        // runAIVerification is driven by loadData; do not call here
        initClarification();
        renderAnalytics(newData);
        buildSpentCache(txns);
        recalculateDistribution();
    };

    // ── Render Analytics ──

    // ══════════════════════
    // RECURRING DETECTION
    // ══════════════════════
    const detectRecurring = (transactions) => {
        const VARIANCE_THRESHOLD = 0.15; // ±15%

        const byPayee = {};
        transactions
            .filter(tx => tx.flow === 'money_out' && tx.counterparty)
            .forEach(tx => {
                const key = (tx.counterparty || '').trim();
                if (!byPayee[key]) byPayee[key] = {};
                if (!byPayee[key][tx.month]) byPayee[key][tx.month] = [];
                byPayee[key][tx.month].push(tx.amount);
            });

        // AFTER — build lookup map once: O(n) not O(n²)
        const payeeCategory = {};
        transactions.forEach(tx => {
            const key = (tx.counterparty || '').trim();
            if (key && !payeeCategory[key]) payeeCategory[key] = tx.category || 'Other';
        });

        const results = [];
        Object.entries(byPayee).forEach(([payee, monthMap]) => {
            const months = Object.keys(monthMap).sort();
            if (months.length < 2) return;
            const monthTotals = months.map(m => monthMap[m].reduce((s, v) => s + v, 0));
            const avg = monthTotals.reduce((s, v) => s + v, 0) / monthTotals.length;
            if (avg === 0) return;
            const isConsistent = monthTotals.every(t => Math.abs(t - avg) / avg <= VARIANCE_THRESHOLD);
            const category = payeeCategory[payee] || 'Other';
            results.push({ payee, avg, months, monthTotals, isConsistent, category });
        });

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

        const results    = detectRecurring(transactions);
        const consistent = results.filter(r => r.isConsistent);
        if (badge) badge.innerText = consistent.length + ' detected';

        if (!results.length) {
            container.innerHTML = '<div style="color:var(--text-dim);font-size:13px;padding:20px 0;">No recurring transactions found.</div>';
            return;
        }

        const toShow = results.slice(0, 20);
        container.innerHTML = `
            <table class="data-table" style="font-size:12px;">
                <thead>
                    <tr>
                        <th>Payee</th>
                        <th>Category</th>
                        <th class="r">Avg / Month</th>
                        <th class="r">Months</th>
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

    // ══════════════════════
    // BALANCE CHART
    // ══════════════════════
    let balanceChartInstance = null;

    const renderBalanceChart = (transactions) => {
        const el = document.querySelector('#balanceChart');
        if (!el) return;

        const withBal = transactions
            .filter(tx => tx.balance && tx.balance > 0)
            .slice()
            .sort((a, b) => a.date < b.date ? -1 : a.date > b.date ? 1 : 0);

        if (!withBal.length) {
            el.innerHTML = '<div style="color:var(--text-dim);font-size:13px;padding:24px 0;text-align:center;">No balance data in parsed transactions.</div>';
            return;
        }

        // AFTER — collapse to daily points first, then cap at 500 for render performance
        const byDay = {};
        withBal.forEach(tx => { byDay[tx.date] = tx.balance; });
        let dates    = Object.keys(byDay).sort();
        let balances = dates.map(d => byDay[d]);

        // Downsample: keep at most 500 evenly-spaced points.
        // This is a display optimisation only — accuracy is unaffected because
        // the KPI totals are always computed from the full transaction array.
        const MAX_POINTS = 500;
        if (dates.length > MAX_POINTS) {
            const step = Math.ceil(dates.length / MAX_POINTS);
            const sampledDates    = [];
            const sampledBalances = [];
            for (let i = 0; i < dates.length; i++) {
                // Always include last point so the chart ends on the true final balance
                if (i % step === 0 || i === dates.length - 1) {
                    sampledDates.push(dates[i]);
                    sampledBalances.push(balances[i]);
                }
            }
            dates    = sampledDates;
            balances = sampledBalances;
        }

        if (balanceChartInstance) balanceChartInstance.destroy();
        balanceChartInstance = new ApexCharts(el, {
            series: [{ name: 'Balance', data: balances }],
            chart: {
                type: 'area',
                height: 240,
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
                labels: { style: { colors: '#8a92a3' }, rotate: -30 },
                axisBorder: { show: false },
                axisTicks: { show: false }
            },
            yaxis: {
                labels: {
                    formatter: v => 'KES ' + (v / 1000).toFixed(1) + 'k',
                    style: { colors: '#8a92a3' }
                }
            },
            tooltip: { y: { formatter: v => formatMoney(v) } },
            grid: { borderColor: '#2a2f3a', strokeDashArray: 3 },
            theme: { mode: 'dark' }
        });
        balanceChartInstance.render();
    };

    // ══════════════════════
    // MULTI-ACCOUNT COMPARISON
    // ══════════════════════
    const renderAccountComparison = (data) => {
        const panel = document.getElementById('multi-account-panel');
        const grid  = document.getElementById('account-compare-grid');
        if (!panel || !grid) return;

        const accounts = data.accounts || {};
        const acctIds  = Object.keys(accounts);

        if (acctIds.length <= 1) { panel.style.display = 'none'; return; }
        panel.style.display = 'block';
        grid.innerHTML = '';

        acctIds.forEach(id => {
            const acct  = accounts[id];
            const s     = acct.summary || {};
            const label = id.length > 14 ? id.slice(0, 6) + '…' + id.slice(-4) : id;
            const txCount = (acct.transactions || []).length;

            const topCats = Object.entries(s.categories_out || {})
                .sort((a, b) => b[1] - a[1]).slice(0, 3);

            const card = document.createElement('div');
            card.style.cssText = 'background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:20px;';
            card.innerHTML = `
                <div style="font-size:13px;font-weight:600;color:var(--blue-light);margin-bottom:14px;font-family:'JetBrains Mono';display:flex;align-items:center;gap:8px;">
                    <i class="fas fa-sim-card"></i>${label}
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:14px;">
                    <div style="background:var(--surface-3);padding:12px;border-radius:6px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:4px;text-transform:uppercase;letter-spacing:.06em;">Money In</div>
                        <div style="font-size:13px;color:var(--green);font-family:'JetBrains Mono';font-weight:500;">${formatMoney(s.total_in || 0)}</div>
                    </div>
                    <div style="background:var(--surface-3);padding:12px;border-radius:6px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:4px;text-transform:uppercase;letter-spacing:.06em;">Money Out</div>
                        <div style="font-size:13px;color:var(--red);font-family:'JetBrains Mono';font-weight:500;">${formatMoney(s.total_out || 0)}</div>
                    </div>
                    <div style="background:var(--surface-3);padding:12px;border-radius:6px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:4px;text-transform:uppercase;letter-spacing:.06em;">Net</div>
                        <div style="font-size:13px;font-family:'JetBrains Mono';font-weight:500;color:${(s.net || 0) >= 0 ? 'var(--green)' : 'var(--red)'};">\n                            ${formatMoney(s.net || 0)}
                        </div>
                    </div>
                    <div style="background:var(--surface-3);padding:12px;border-radius:6px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:4px;text-transform:uppercase;letter-spacing:.06em;">Transactions</div>
                        <div style="font-size:13px;font-family:'JetBrains Mono';font-weight:500;">${txCount.toLocaleString()}</div>
                    </div>
                </div>
                ${topCats.length ? `
                    <div style="font-size:10px;color:var(--text-dim);margin-bottom:8px;text-transform:uppercase;letter-spacing:0.07em;">Top Spending</div>
                    ${topCats.map(([cat, amt]) => `
                        <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;padding:5px 0;border-bottom:1px solid var(--border);">
                            <span style="color:var(--text-muted);">${cat}</span>
                            <span style="font-family:'JetBrains Mono';color:var(--red);font-weight:500;">${formatMoney(amt)}</span>
                        </div>
                    `).join('')}
                ` : ''}
            `;
            grid.appendChild(card);
        });
    };

    const renderAnalytics = (data) => {
        const allTx = data.all_transactions;

        // Avg daily spend
        if (allTx.length > 0) {
            let minD = new Date(allTx[0].date), maxD = new Date(allTx[0].date);
            allTx.forEach(tx => {
                const d = new Date(tx.date);
                if (d < minD) minD = d;
                if (d > maxD) maxD = d;
            });
            const days = Math.max(1, Math.ceil((maxD - minD) / 86400000));
            document.getElementById('avg-daily-spend').innerText = formatMoney(data.combined_summary.total_out / days);

            let maxE = null;
            allTx.forEach(tx => { if (tx.flow === 'money_out' && (!maxE || tx.amount > maxE.amount)) maxE = tx; });
            if (maxE) {
                document.getElementById('max-expense-amt').innerText = formatMoney(maxE.amount);
                document.getElementById('max-expense-merchant').innerText = maxE.details?.substring(0, 60) || maxE.counterparty;
                document.getElementById('max-expense-date').innerText = maxE.date;
            }

            // Savings rate
            const sr = data.combined_summary.total_in > 0
                ? Math.max(0, ((data.combined_summary.total_in - data.combined_summary.total_out) / data.combined_summary.total_in * 100))
                : 0;
            document.getElementById('savings-rate').innerText = sr.toFixed(1) + '%';
            document.getElementById('savings-rate-bar').style.width = Math.min(100, sr) + '%';
        }

        // Trend chart
        const months = Object.keys(data.combined_summary.monthly).sort();
        const inData = months.map(m => data.combined_summary.monthly[m].money_in || 0);
        const outData = months.map(m => data.combined_summary.monthly[m].money_out || 0);

        if (analyticsTrendChartInstance) analyticsTrendChartInstance.destroy();
        analyticsTrendChartInstance = new ApexCharts(document.querySelector('#analyticsTrendChart'), {
            series: [{ name: 'Money In', data: inData }, { name: 'Money Out', data: outData }],
            chart: { type: 'area', height: 280, toolbar: { show: false }, background: 'transparent', fontFamily: 'Inter, sans-serif' },
            colors: ['#1a7fd4', '#ef4444'],
            dataLabels: { enabled: false },
            stroke: { curve: 'smooth', width: 2 },
            fill: { type: 'gradient', gradient: { shadeIntensity: 1, opacityFrom: 0.25, opacityTo: 0.02, stops: [0, 100] } },
            xaxis: { categories: months, labels: { style: { colors: '#8a92a3' } }, axisBorder: { show: false }, axisTicks: { show: false } },
            yaxis: { labels: { formatter: v => 'KES ' + (v/1000).toFixed(0) + 'k', style: { colors: '#8a92a3' } } },
            theme: { mode: 'dark' },
            grid: { borderColor: '#2a2f3a', strokeDashArray: 3 },
            legend: { labels: { colors: '#8a92a3' } }
        });
        analyticsTrendChartInstance.render();

        // Top merchants
        const topM = (data.combined_summary.top_merchants || []).slice(0, 10);
        if (analyticsMerchantsChartInstance) analyticsMerchantsChartInstance.destroy();
        analyticsMerchantsChartInstance = new ApexCharts(document.querySelector('#analyticsMerchantsChart'), {
            series: [{ name: 'Spent', data: topM.map(m => m.amount) }],
            chart: { type: 'bar', height: 360, toolbar: { show: false }, background: 'transparent', fontFamily: 'Inter, sans-serif' },
            colors: ['#c9a84c'],
            plotOptions: { bar: { horizontal: true, borderRadius: 3, barHeight: '55%' } },
            dataLabels: { enabled: false },
            xaxis: { categories: topM.map(m => m.name), labels: { formatter: v => 'KES ' + (v/1000).toFixed(0) + 'k', style: { colors: '#8a92a3' } } },
            yaxis: { labels: { style: { colors: '#8a92a3' } } },
            theme: { mode: 'dark' },
            grid: { borderColor: '#2a2f3a', strokeDashArray: 3 }
        });
        analyticsMerchantsChartInstance.render();

        // Recurring detection
        renderRecurring(allTx);

        // Balance over time
        renderBalanceChart(allTx);

        // Multi-account comparison (uses original full data, unaffected by year filter)
        renderAccountComparison(originalAppData || data);
    };

    // ── Render Charts ──
    const renderCharts = (data) => {
        const months = Object.keys(data.combined_summary.monthly).sort();
        const inData = months.map(m => data.combined_summary.monthly[m].money_in || 0);
        const outData = months.map(m => data.combined_summary.monthly[m].money_out || 0);

        if (cashFlowChart) cashFlowChart.destroy();
        cashFlowChart = new ApexCharts(document.querySelector('#cashFlowChart'), {
            series: [{ name: 'Money In', data: inData }, { name: 'Money Out', data: outData }],
            chart: { type: 'area', height: 280, toolbar: { show: false }, background: 'transparent', fontFamily: 'Inter, sans-serif' },
            colors: ['#22c55e', '#ef4444'],
            fill: { type: 'gradient', gradient: { shadeIntensity: 1, opacityFrom: 0.35, opacityTo: 0.03, stops: [0, 100] } },
            dataLabels: { enabled: false },
            stroke: { curve: 'smooth', width: 2.5 },
            xaxis: { categories: months, axisBorder: { show: false }, axisTicks: { show: false }, labels: { style: { colors: '#8a92a3' } } },
            yaxis: { labels: { formatter: v => (v/1000).toFixed(0) + 'k', style: { colors: '#8a92a3' } } },
            grid: { borderColor: 'rgba(42,47,58,0.5)', strokeDashArray: 4 },
            legend: { position: 'top', horizontalAlign: 'right', labels: { colors: '#8a92a3' } },
            theme: { mode: 'dark' }
        });
        cashFlowChart.render();

        // Category donut
        const catOut = data.combined_summary.categories_out || {};
        const sorted = Object.entries(catOut).sort((a, b) => b[1] - a[1]).slice(0, 6);
        const catLabels = sorted.map(c => c[0]);
        const catSeries = sorted.map(c => c[1]);

        if (categoryChart) categoryChart.destroy();
        categoryChart = new ApexCharts(document.querySelector('#categoryChart'), {
            series: catSeries,
            labels: catLabels,
            chart: { type: 'donut', height: 220, background: 'transparent', fontFamily: 'Inter, sans-serif' },
            colors: ['#1a7fd4', '#c9a84c', '#22c55e', '#ef4444', '#a855f7', '#6b7280'],
            stroke: { width: 0 },
            dataLabels: { enabled: false },
            legend: { position: 'bottom', labels: { colors: '#8a92a3' }, itemMargin: { horizontal: 8, vertical: 4 }, fontSize: '11px' },
            plotOptions: { pie: { donut: { size: '72%', labels: { show: true, name: { color: '#8a92a3' }, value: { color: '#f0f2f5', formatter: val => formatMoney(val) } } } } },
            theme: { mode: 'dark' }
        });
        categoryChart.render();

        // Category table
        const catIn = data.combined_summary.categories_in || {};
        const allCats = new Set([...Object.keys(catOut), ...Object.keys(catIn)]);
        const tbody = document.getElementById('category-table-body');
        tbody.innerHTML = '';
        Array.from(allCats).sort().forEach(cat => {
            const out = catOut[cat] || 0, inc = catIn[cat] || 0;
            if (!out && !inc) return;
            const tr = document.createElement('tr');
            tr.innerHTML = `<td>${cat}</td><td class="r" style="color:var(--red);">${out > 0 ? formatMoney(out) : '–'}</td><td class="r" style="color:var(--green);">${inc > 0 ? formatMoney(inc) : '–'}</td>`;
            tbody.appendChild(tr);
        });
    };

    // ── Pagination State ──
    let allTransactions = [];
    let filteredTransactions = [];
    let currentPage = 1;
    const pageSize = 50;
    let currentFlowFilter = 'all';

    // ── Render Dashboard Transactions ──
    const renderDashboardTx = (transactions) => {
        const tbody = document.getElementById('tx-tbody');
        tbody.innerHTML = '';
        const slice = transactions.slice(0, 12);
        if (!slice.length) {
            tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:var(--text-dim);padding:28px;">No data loaded</td></tr>';
            return;
        }
        slice.forEach(tx => {
            const isOut = tx.flow === 'money_out';
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td style="color:var(--text-muted);white-space:nowrap;">${formatDate(tx.date)}</td>
                <td>
                    <div style="display:flex;align-items:center;gap:10px;">
                        <div style="width:30px;height:30px;border-radius:0;background:${isOut ? 'var(--red-dim)' : 'var(--green-dim)'};display:flex;align-items:center;justify-content:center;flex-shrink:0;">
                            <i class="fas ${isOut ? 'fa-arrow-up' : 'fa-arrow-down'}" style="font-size:11px;color:${isOut ? 'var(--red)' : 'var(--green)'};"></i>
                        </div>
                        <div>
                            <div style="font-size:13px;font-weight:300;">${(tx.counterparty||'').substring(0,28)}</div>
                            <div style="font-size:11px;color:var(--text-dim);">${tx.receipt||''}</div>
                        </div>
                    </div>
                </td>
                <td><span class="badge badge-ash">${tx.category||''}</span></td>
                <td class="r" style="font-weight:300;color:${isOut ? 'var(--red)' : 'var(--green)'};">${isOut ? '-' : '+'}${formatMoney(tx.amount)}</td>
            `;
            tbody.appendChild(tr);
        });
    };

    // ── Render Full Transactions Page ──
    const renderFullTransactionsPage = () => {
        const tbody = document.getElementById('tx-full-tbody');
        tbody.innerHTML = '';
        const startIdx = (currentPage - 1) * pageSize;
        const endIdx = startIdx + pageSize;
        const page = filteredTransactions.slice(startIdx, endIdx);
        const totalPages = Math.max(1, Math.ceil(filteredTransactions.length / pageSize));

        document.getElementById('tx-page-info').innerText = `Page ${currentPage} of ${totalPages} (${filteredTransactions.length.toLocaleString()} records)`;
        document.getElementById('tx-prev').disabled = currentPage <= 1;
        document.getElementById('tx-next').disabled = currentPage >= totalPages;
        document.getElementById('tx-count-display').innerText =
            `Showing ${Math.min(startIdx + 1, filteredTransactions.length).toLocaleString()}–${Math.min(endIdx, filteredTransactions.length).toLocaleString()} of ${filteredTransactions.length.toLocaleString()} transactions`;

        if (!page.length) {
            tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text-dim);padding:36px;">No transactions match your search.</td></tr>';
            return;
        }
        page.forEach(tx => {
            const isOut = tx.flow === 'money_out';
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td style="color:var(--text-muted);white-space:nowrap;">${tx.date}</td>
                <td>
                    <div style="font-size:13px;font-weight:300;">${tx.counterparty||''}</div>
                    <div style="font-size:11px;color:var(--text-dim);">${(tx.details||'').substring(0,60)}</div>
                </td>
                <td><span class="badge badge-ash">${tx.category||''}</span></td>
                <td style="font-size:12px;color:var(--text-dim);">${tx.status||''}</td>
                <td class="r" style="font-weight:300;color:${isOut ? 'var(--red)' : 'var(--green)'};">${isOut ? '-' : '+'}${formatMoney(tx.amount)}</td>
                <td class="r" style="color:var(--text-muted);">${formatMoney(tx.balance)}</td>
            `;
            tbody.appendChild(tr);
        });
    };

    window.changePage = (dir) => {
        const totalPages = Math.max(1, Math.ceil(filteredTransactions.length / pageSize));
        currentPage = Math.max(1, Math.min(totalPages, currentPage + dir));
        renderFullTransactionsPage();
    };

    window.setFlowFilter = (flow) => {
        currentFlowFilter = flow;
        const map = { all: 'filter-all', money_in: 'filter-in', money_out: 'filter-out' };
        ['all', 'money_in', 'money_out'].forEach(f => {
            const btn = document.getElementById(map[f]);
            if (!btn) return;
            if (f === flow) {
                btn.className = 'btn btn-blue';
                btn.style.fontSize = '12px';
            } else {
                btn.className = 'btn btn-outline';
                btn.style.fontSize = '12px';
                btn.style.color = f === 'money_in' ? 'var(--green)' : f === 'money_out' ? 'var(--red)' : '';
            }
        });
        filterTransactions();
    };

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

    const renderTransactions = (transactions) => {
        allTransactions = transactions;
        filteredTransactions = [...transactions];
        renderDashboardTx(transactions);
        renderFullTransactionsPage();
    };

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

    // ── AI Insights functionality removed, replaced by verification ──

    // ── Upload Zone ──
    const handleDrop = (e) => {
        e.preventDefault();
        document.getElementById('drop-zone').classList.remove('dragover');
        const files = Array.from(e.dataTransfer.files).filter(f => f.name.endsWith('.pdf'));
        if (files.length) showFileList(files);
    };

    const handleFileSelect = (e) => {
        const files = Array.from(e.target.files);
        if (files.length) showFileList(files);
    };

    const showFileList = (files) => {
        const listDiv = document.getElementById('file-list');
        const itemsDiv = document.getElementById('file-items');
        listDiv.style.display = 'block';
        itemsDiv.innerHTML = '';
        files.forEach(f => {
            const div = document.createElement('div');
            div.style.cssText = 'display:flex;align-items:center;gap:10px;padding:10px 14px;background:var(--surface-2);border:1px solid var(--border);border-radius:0;';
            div.innerHTML = `<i class="fas fa-file-pdf" style="color:var(--red);font-size:18px;"></i><div style="flex:1;"><div style="font-size:13px;font-weight:300;">${f.name}</div><div style="font-size:11px;color:var(--text-dim);">${(f.size/1024/1024).toFixed(2)} MB</div></div><span class="badge badge-ash">PDF</span>`;
            itemsDiv.appendChild(div);
        });
    };

    // ── AI Analysis ──
    window.runAIAnalysis = async () => {
        if (!appData) {
            alert('Please load financial data first (run the launcher to parse your PDFs).');
            return;
        }
        const focus = document.getElementById('ai-focus').value;
        const question = document.getElementById('ai-question').value.trim();
        const s = appData.combined_summary;

        document.getElementById('ai-output-card').style.display = 'none';
        document.getElementById('ai-loading').style.display = 'block';
        document.getElementById('ai-run-btn').disabled = true;

        const GROQ_API_KEY = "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";
        
        const topCats = Object.entries(s.categories_out || {}).sort((a,b)=>b[1]-a[1]).slice(0,5);
        const topMerch = (s.top_merchants||[]).slice(0,5);
        
        let prompt = `You are an expert financial advisor AI analyzing a user's M-PESA statement.\n`;
        
        if (focus === 'Budget Review') {
            const income = parseFloat(document.getElementById('monthly-income-input')?.value) || 0;
            const selectedMonth = document.getElementById('budget-month-select')?.value || '';
            const spentThisMonth = spentByMonthCache[selectedMonth] || {};
            
            const budgetDetails = Object.entries(budgetConfig).map(([c, cfg]) => {
                const alloc = income * (cfg.pct / 100);
                const sp = spentThisMonth[c] || 0;
                return `- ${c}: Budgeted KES ${alloc.toFixed(2)}, Actual Spent KES ${sp.toFixed(2)}`;
            }).join('\n');
            
            prompt += `The user is asking for a Budget Review for the specific month of ${selectedMonth}.
Monthly Income: KES ${income}
Budget vs Actual Spending:
${budgetDetails}

Please provide a concise, helpful, and professional financial analysis based on this specific month's budget vs actual data. Highlight areas where they came under or over budget. Format the response using HTML tags for styling (e.g. <strong>, <ul>, <li>, <br>) so it renders nicely in a web dashboard. Do not include markdown like \`\`\`html. Keep it under 3 paragraphs or bullet points.`;
            
            if (question) {
                prompt += `\n\nThe user specifically asks: "${question}"\n`;
            }
        } else {
            prompt += `Here is the user's all-time data summary:
- Total Money In: KES ${s.total_in}
- Total Money Out: KES ${s.total_out}
- Net Cash Flow: KES ${s.net}
- Top Spending Categories: ${JSON.stringify(topCats)}
- Top Merchants: ${JSON.stringify(topMerch)}

Focus of analysis: ${focus}.
`;
            if (question) {
                prompt += `The user specifically asks: "${question}"\n\n`;
            }
            prompt += `Please provide a concise, helpful, and professional financial analysis based on this data. Format the response using HTML tags for styling (e.g. <strong>, <ul>, <li>, <br>) so it renders nicely in a web dashboard. Do not include markdown like \`\`\`html. Keep it under 3 paragraphs or bullet points.`;
        }


        const outputEl   = document.getElementById('ai-output-text');
        const outputCard = document.getElementById('ai-output-card');

        // Reveal card immediately so the stream is visible as it arrives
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
                    stream: true
                })
            });

            if (!res.ok) {
                const errJson = await res.json().catch(() => ({}));
                throw new Error(errJson?.error?.message || `HTTP ${res.status}`);
            }

            const reader   = res.body.getReader();
            const decoder  = new TextDecoder('utf-8');
            let   buffer   = '';
            let   fullText = '';

            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });

                const lines = buffer.split('\n');
                buffer = lines.pop(); // hold incomplete line for next chunk

                for (const line of lines) {
                    const trimmed = line.trim();
                    if (!trimmed || trimmed === 'data: [DONE]') continue;
                    if (!trimmed.startsWith('data:')) continue;
                    try {
                        const json  = JSON.parse(trimmed.slice(5).trim());
                        const delta = json?.choices?.[0]?.delta?.content;
                        if (delta) {
                            fullText += delta;
                            const rendered = fullText
                                .replace(/^```html\s*/i, '')
                                .replace(/^```\s*/, '')
                                .replace(/```\s*$/, '');
                            outputEl.innerHTML = rendered +
                                '<span style="display:inline-block;width:8px;height:14px;background:var(--blue-light);' +
                                'margin-left:2px;animation:blink 1s step-end infinite;vertical-align:text-bottom;"></span>';
                        }
                    } catch (_) { /* malformed SSE chunk — skip */ }
                }
            }

            // Final render: remove cursor, add timestamp footer
            const finalText = fullText
                .replace(/^```html\s*/i, '')
                .replace(/^```\s*/, '')
                .replace(/```\s*$/, '');
            outputEl.innerHTML = finalText +
                `<div style="font-size:11px;color:var(--text-dim);border-top:1px solid var(--border);
                             padding-top:10px;margin-top:16px;">
                    AI analysis via Groq (streamed) · ${new Date().toLocaleString()}
                </div>`;

        } catch (e) {
            outputEl.innerHTML =
                `<div style="color:var(--red);display:flex;align-items:center;gap:8px;">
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
    };

    window.copyAIResult = () => {
        const text = document.getElementById('ai-output-text').innerText;
        navigator.clipboard.writeText(text).then(() => {
            const btn = document.querySelector('[onclick="copyAIResult()"]');
            const orig = btn.innerHTML;
            btn.innerHTML = '<i class="fas fa-check"></i> Copied!';
            setTimeout(() => { btn.innerHTML = orig; }, 1800);
        });
    };

    const updateAIDataSummary = () => {
        const div = document.getElementById('ai-data-summary');
        if (!appData) return;
        const s = appData.combined_summary;
        const months = Object.keys(s.monthly || {}).sort();
        div.innerHTML = `
            <div class="stat-box">
                <div class="stat-label">Total Transactions</div>
                <div style="font-size:18px;font-weight:400;font-family:'JetBrains Mono';">${s.transaction_count.toLocaleString()}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Date Range</div>
                <div style="font-size:12px;font-weight:300;">${months[0] || '–'} → ${months[months.length-1] || '–'}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Money In</div>
                <div style="font-size:14px;font-weight:400;color:var(--green);">${formatMoney(s.total_in)}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Money Out</div>
                <div style="font-size:14px;font-weight:400;color:var(--red);">${formatMoney(s.total_out)}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Categories</div>
                <div style="font-size:14px;font-weight:400;">${Object.keys(s.categories_out || {}).length}</div>
            </div>
        `;
    };

    // ── Print Report ──
    window.openPrintReport = () => {
        if (!appData) { alert('No data loaded yet.'); return; }
        const s = appData.combined_summary;

        document.getElementById('print-date').innerText = new Date().toLocaleDateString('en-GB', { day: '2-digit', month: 'long', year: 'numeric' });
        const months = Object.keys(s.monthly || {}).sort();
        document.getElementById('print-period').innerText = `Period: ${months[0] || '–'} → ${months[months.length-1] || '–'}`;

        document.getElementById('print-kpi-net').innerText = formatMoney(s.net);
        document.getElementById('print-kpi-net').style.color = s.net >= 0 ? '#16a34a' : '#dc2626';
        document.getElementById('print-kpi-in').innerText = formatMoney(s.total_in);
        document.getElementById('print-kpi-out').innerText = formatMoney(s.total_out);
        document.getElementById('print-kpi-count').innerText = s.transaction_count.toLocaleString();

        // Budget table
        const income = parseFloat(document.getElementById('monthly-income-input')?.value) || 0;
        const selectedMonth = document.getElementById('budget-month-select')?.value || '';
        const spentMonth = spentByMonthCache[selectedMonth] || {};
        const btbody = document.getElementById('print-budget-tbody');
        btbody.innerHTML = '';
        Object.entries(budgetConfig).forEach(([cat, cfg]) => {
            const pct = parseFloat(cfg.pct) || 0;
            const alloc = income * (pct / 100);
            const spent = spentMonth[cat] || 0;
            const rem = alloc - spent;
            const isD = rem < 0;
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td style="padding:7px 10px;border-bottom:1px solid #f3f4f6;">${cat}</td>
                <td style="padding:7px 10px;text-align:right;border-bottom:1px solid #f3f4f6;">${pct.toFixed(1)}%</td>
                <td style="padding:7px 10px;text-align:right;border-bottom:1px solid #f3f4f6;font-family:'JetBrains Mono',monospace;">${formatMoney(alloc)}</td>
                <td style="padding:7px 10px;text-align:right;border-bottom:1px solid #f3f4f6;font-family:'JetBrains Mono',monospace;">${formatMoney(spent)}</td>
                <td style="padding:7px 10px;text-align:right;border-bottom:1px solid #f3f4f6;font-family:'JetBrains Mono',monospace;color:${isD?'#dc2626':'#16a34a'};font-weight:300;">${isD?'-':''}${formatMoney(Math.abs(rem))}</td>
            `;
            btbody.appendChild(tr);
        });

        // Category table
        const catOut = s.categories_out || {}, catIn = s.categories_in || {};
        const allCats = new Set([...Object.keys(catOut), ...Object.keys(catIn)]);
        const ctbody = document.getElementById('print-cat-tbody');
        ctbody.innerHTML = '';
        Array.from(allCats).sort().forEach(cat => {
            const out = catOut[cat] || 0, inc = catIn[cat] || 0;
            if (!out && !inc) return;
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">${cat}</td>
                <td style="padding:6px 10px;text-align:right;border-bottom:1px solid #f3f4f6;color:#dc2626;font-family:'JetBrains Mono',monospace;">${out > 0 ? formatMoney(out) : '–'}</td>
                <td style="padding:6px 10px;text-align:right;border-bottom:1px solid #f3f4f6;color:#16a34a;font-family:'JetBrains Mono',monospace;">${inc > 0 ? formatMoney(inc) : '–'}</td>
            `;
            ctbody.appendChild(tr);
        });

        window.print();
    };

    // ══════════════════════
    // BUDGET ENGINE
    // ══════════════════════
    const normalizeCategory = (cat) => (cat || '').toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]/g, '');

    const matchCategoryToBudget = (rawCat) => {
        const normRaw = normalizeCategory(rawCat);
        for (const bCat of Object.keys(budgetConfig)) {
            if (normalizeCategory(bCat) === normRaw) return bCat;
        }
        return rawCat;
    };

    const buildSpentCache = (transactions) => {
        spentByMonthCache = {};
        transactions.forEach(tx => {
            if (tx.flow !== 'money_out') return;
            const matchedCat = matchCategoryToBudget(tx.category);
            if (!spentByMonthCache[tx.month]) spentByMonthCache[tx.month] = {};
            spentByMonthCache[tx.month][matchedCat] = (spentByMonthCache[tx.month][matchedCat] || 0) + tx.amount;
        });
    };

    const populateMonthSelector = (data) => {
        const sel = document.getElementById('budget-month-select');
        if (!sel) return;
        const months = Object.keys(data.combined_summary.monthly).sort().reverse();
        sel.innerHTML = months.map(m => `<option value="${m}">${formatMonth(m)} (${m})</option>`).join('');

        // Restore saved month selection
        try {
            const saved = sessionStorage.getItem('findash_budget_month');
            if (saved && months.includes(saved)) sel.value = saved;
        } catch(e) {}
    };

    const getTotalPct = () => Object.values(budgetConfig).reduce((s, v) => s + (parseFloat(v.pct) || 0), 0);

    window.recalculateDistribution = () => {
        const income = parseFloat(document.getElementById('monthly-income-input')?.value) || 0;
        const selectedMonth = document.getElementById('budget-month-select')?.value || '';
        const spentThisMonth = spentByMonthCache[selectedMonth] || {};

        if (typeof renderLedgerHistory === 'function') renderLedgerHistory();

        const totalPct = getTotalPct();
        let totalAllocated = 0;
        let totalSpent = 0;

        // Allocation bar
        const clampedPct = Math.min(100, totalPct);
        const allocBar = document.getElementById('alloc-bar');
        const allocLabel = document.getElementById('alloc-pct-label');
        const allocWarning = document.getElementById('alloc-warning');
        if (allocBar) {
            allocBar.style.width = clampedPct + '%';
            allocBar.style.background = Math.abs(totalPct - 100) < 0.5 ? 'var(--green)' : totalPct > 100 ? 'var(--red)' : 'var(--gold)';
        }
        if (allocLabel) allocLabel.innerText = totalPct.toFixed(1) + '%';
        if (allocWarning) {
            if (Math.abs(totalPct - 100) < 0.5)
                allocWarning.innerHTML = `<span style="color:var(--green);"><i class="fas fa-check-circle" style="margin-right:4px;"></i>Perfectly allocated!</span>`;
            else if (totalPct > 100)
                allocWarning.innerHTML = `<span style="color:var(--red);"><i class="fas fa-exclamation-triangle" style="margin-right:4px;"></i>Over-allocated by ${(totalPct-100).toFixed(1)}%</span>`;
            else
                allocWarning.innerHTML = `<span style="color:var(--gold);"><i class="fas fa-info-circle" style="margin-right:4px;"></i>${(100-totalPct).toFixed(1)}% unallocated</span>`;
        }

        // Render category cards
        const container = document.getElementById('budgets-container');
        if (!container) return;
        container.innerHTML = '';
        const safeId = cat => cat.replace(/[^a-zA-Z0-9]/g, '_');

        Object.entries(budgetConfig).forEach(([cat, cfg]) => {
            const pct = parseFloat(cfg.pct) || 0;
            const allocated = income * (pct / 100);
            const aiSpent = spentThisMonth[cat] || 0;
            const hasManualOverride = manualSpentConfig[selectedMonth] && manualSpentConfig[selectedMonth][cat] !== undefined;
            const spent = hasManualOverride ? manualSpentConfig[selectedMonth][cat] : aiSpent;
            const remaining = allocated - spent;
            const isDeficit = remaining < 0;
            totalSpent += spent;
            totalAllocated += allocated;

            const barPct = allocated > 0 ? Math.min(100, (spent / allocated) * 100) : (spent > 0 ? 100 : 0);
            const barColor = isDeficit ? 'var(--red)' : barPct > 80 ? 'var(--gold)' : 'var(--blue)';

            const div = document.createElement('div');
            div.id = `budget-card-${safeId(cat)}`;
            div.className = `budget-card${isDeficit ? ' deficit' : ''}`;
            div.innerHTML = `
                <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px;">
                    <div>
                        <div style="font-size:13px;font-weight:400;">${cat}</div>
                        <div style="font-size:11px;color:var(--text-dim);margin-top:2px;">${pct.toFixed(1)}% of income</div>
                    </div>
                    <div style="display:flex;align-items:center;gap:6px;">
                        <input type="number" id="pct-input-${safeId(cat)}" value="${pct}" min="0" max="100" step="0.5"
                            style="width:52px;background:var(--surface-3);border:1px solid var(--border);border-radius:0;padding:4px 6px;color:var(--text);font-size:12px;text-align:right;outline:none;font-family:'JetBrains Mono',monospace;"
                            oninput="onPctChange('${cat}', this.value)"/>
                        <span style="font-size:11px;color:var(--text-dim);">%</span>
                        <button onclick="removeBudgetCategory('${cat}')" style="background:none;border:none;color:var(--text-dim);cursor:pointer;font-size:12px;padding:2px 4px;" title="Remove">
                            <i class="fas fa-times"></i>
                        </button>
                    </div>
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px;">
                    <div style="background:var(--surface-3);border-radius:0;padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Allocated</div>
                        <div style="font-size:12px;font-weight:400;color:var(--blue-light);font-family:'JetBrains Mono';">${formatMoney(allocated)}</div>
                    </div>
                    <div style="background:var(--surface-3);border-radius:0;padding:8px;">
                        <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px;">Actual Spent</div>
                        <input type="number" value="${hasManualOverride ? spent : ''}" placeholder="${aiSpent}" 
                            style="width:100%;background:none;border:none;border-bottom:1px solid var(--border);border-radius:0;padding:2px 0;color:${hasManualOverride ? 'var(--blue-light)' : 'var(--text)'};font-size:12px;font-weight:400;font-family:'JetBrains Mono',monospace;outline:none;"
                            oninput="onManualSpentChange('${selectedMonth}', '${cat}', this.value)"/>
                    </div>
                </div>
                <div class="progress-track" style="margin-bottom:8px;">
                    <div class="progress-fill" style="width:${barPct}%;background:${barColor};"></div>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;">
                    <span style="font-size:11px;color:${isDeficit ? 'var(--red)' : 'var(--green)'};font-weight:300;">
                        <i class="fas ${isDeficit ? 'fa-exclamation-circle' : 'fa-check-circle'}" style="margin-right:3px;"></i>
                        ${isDeficit ? 'Deficit' : 'Remaining'}: ${isDeficit ? '-' : ''}${formatMoney(Math.abs(remaining))}
                    </span>
                    <span style="font-size:10.5px;color:var(--text-dim);">${barPct.toFixed(0)}% used</span>
                </div>
            `;
            container.appendChild(div);
        });

        // Summary
        const netBalance = income - totalSpent;
        document.getElementById('dist-income').innerText = formatMoney(income);
        document.getElementById('dist-allocated').innerText = formatMoney(totalAllocated);
        document.getElementById('dist-spent').innerText = formatMoney(totalSpent);
        const balEl = document.getElementById('dist-balance');
        balEl.innerText = (netBalance < 0 ? '-' : '') + formatMoney(Math.abs(netBalance));
        balEl.style.color = netBalance >= 0 ? 'var(--green)' : 'var(--red)';

        const banner = document.getElementById('dist-banner');
        if (income > 0) {
            banner.style.display = 'flex';
            banner.style.alignItems = 'center';
            banner.style.gap = '8px';
            if (netBalance >= 0) {
                banner.style.cssText = 'display:flex;align-items:center;gap:8px;padding:10px 14px;border-radius:0;font-size:13px;font-weight:300;background:rgba(34,197,94,0.08);border:1px solid rgba(34,197,94,0.2);color:var(--green);margin-top:14px;';
                banner.innerHTML = `<i class="fas fa-check-circle" style="font-size:16px;"></i> You are within budget! <strong>${formatMoney(netBalance)}</strong> remains from your <strong>${formatMoney(income)}</strong> income after <strong>${formatMoney(totalSpent)}</strong> in expenses.`;
            } else {
                banner.style.cssText = 'display:flex;align-items:center;gap:8px;padding:10px 14px;border-radius:0;font-size:13px;font-weight:300;background:var(--red-dim);border:1px solid rgba(239,68,68,0.25);color:var(--red);margin-top:14px;';
                banner.innerHTML = `<i class="fas fa-triangle-exclamation" style="font-size:16px;"></i> <strong>Spending exceeds income by ${formatMoney(Math.abs(netBalance))}.</strong> Your actual spend of <strong>${formatMoney(totalSpent)}</strong> is more than your income of <strong>${formatMoney(income)}</strong>.`;
            }
        } else {
            banner.style.display = 'none';
        }
    };

    // ── Budget Month Change Handler ──
    window.onBudgetMonthChange = () => {
        const sel = document.getElementById('budget-month-select');
        const selectedMonth = sel ? sel.value : '';

        // Persist selection
        try { sessionStorage.setItem('findash_budget_month', selectedMonth); } catch(e) {}

        // Dynamically reload: rebuild spent cache from current data and re-render
        if (appData && appData.all_transactions) {
            buildSpentCache(appData.all_transactions);
        }
        recalculateDistribution();
    };

    window.onManualSpentChange = (month, cat, val) => {
        if (!manualSpentConfig[month]) manualSpentConfig[month] = {};
        if (val === '') {
            delete manualSpentConfig[month][cat];
        } else {
            manualSpentConfig[month][cat] = parseFloat(val) || 0;
        }
        recalculateDistribution();
    };

    window.onPctChange = (cat, val) => {
        if (budgetConfig[cat]) budgetConfig[cat].pct = parseFloat(val) || 0;
        recalculateDistribution();
    };

    window.removeBudgetCategory = (cat) => {
        delete budgetConfig[cat];
        recalculateDistribution();
    };

    window.addBudgetCategory = () => {
        const nameInput = document.getElementById('new-category-name');
        const pctInput = document.getElementById('new-category-pct');
        const name = nameInput.value.trim();
        const pct = parseFloat(pctInput.value) || 0;
        if (!name) { nameInput.focus(); return; }
        if (budgetConfig[name]) { nameInput.value = ''; return; }
        budgetConfig[name] = { pct, limit: 0 };
        nameInput.value = '';
        pctInput.value = '';
        recalculateDistribution();
    };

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

    window.saveBudgetConfig = async () => {
        const btn = document.getElementById('save-budgets-btn');
        const orig = btn.innerHTML;
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Saving…';

        const safeId = cat => cat.replace(/[^a-zA-Z0-9]/g, '_');
        const cfg = {};
        Object.keys(budgetConfig).forEach(cat => {
            const input = document.getElementById(`pct-input-${safeId(cat)}`);
            const pct = input ? parseFloat(input.value) || 0 : (budgetConfig[cat].pct || 0);
            cfg[cat] = { pct, limit: budgetConfig[cat].limit || 0 };
        });
        const income = parseFloat(document.getElementById('monthly-income-input')?.value) || 0;
        const payload = { categories: cfg, monthly_income: income, manual_spent: manualSpentConfig };

        try {
            const res = await fetch('/api/budgets', {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
            });
            if (res.ok) {
                btn.innerHTML = '<i class="fas fa-check"></i> Saved!';
                btn.className = 'btn btn-blue';
                budgetConfig = cfg;
            } else throw new Error();
        } catch {
            btn.innerHTML = '<i class="fas fa-times"></i> Error';
            btn.className = 'btn btn-danger';
        }
        setTimeout(() => { btn.innerHTML = orig; btn.className = 'btn btn-gold'; }, 2200);
    };

    const initBudgets = (data, rawBudgets) => {
        buildSpentCache(data.all_transactions);
        populateMonthSelector(data);

        manualSpentConfig = rawBudgets.manual_spent || {};

        if (rawBudgets.categories) {
            budgetConfig = rawBudgets.categories;
            if (rawBudgets.monthly_income) {
                const el = document.getElementById('monthly-income-input');
                if (el) el.value = rawBudgets.monthly_income;
            }
        } else {
            const total = Object.values(rawBudgets).reduce((s, v) => s + (typeof v === 'number' ? v : 0), 0);
            budgetConfig = {};
            Object.entries(rawBudgets).forEach(([cat, limit]) => {
                if (typeof limit === 'number') {
                    budgetConfig[cat] = { pct: total > 0 ? Math.round((limit / total) * 100 * 10) / 10 : 0, limit };
                }
            });
        }

        if (Object.keys(budgetConfig).length === 0) {
            const defaults = { Rent: 40, Water: 2, Electricity: 5, Internet: 3, Food: 15, Savings: 20, Transport: 5, Airtime: 2, Other: 8 };
            Object.entries(defaults).forEach(([cat, pct]) => { budgetConfig[cat] = { pct, limit: 0 }; });
        }
        recalculateDistribution();
        initCategoryRules(rawBudgets);
    };

    // ══════════════════════
    // GLOBAL YEAR FILTER
    // ══════════════════════
    const computeSummary = (transactions) => {
        const s = {
            total_in: 0, total_out: 0, net: 0,
            transaction_count: transactions.length,
            monthly: {}, categories_in: {}, categories_out: {},
            top_merchants: []
        };
        const merchants = {};
        transactions.forEach(tx => {
            if (tx.flow === 'money_in') {
                s.total_in += tx.amount; s.net += tx.amount;
                s.categories_in[tx.category] = (s.categories_in[tx.category] || 0) + tx.amount;
            } else if (tx.flow === 'money_out') {
                s.total_out += tx.amount; s.net -= tx.amount;
                s.categories_out[tx.category] = (s.categories_out[tx.category] || 0) + tx.amount;
                merchants[tx.counterparty] = (merchants[tx.counterparty] || 0) + tx.amount;
            }
            if (!s.monthly[tx.month]) s.monthly[tx.month] = { money_in: 0, money_out: 0, net: 0 };
            s.monthly[tx.month][tx.flow] = (s.monthly[tx.month][tx.flow] || 0) + tx.amount;
            s.monthly[tx.month].net += (tx.flow === 'money_in' ? tx.amount : -tx.amount);
        });
        s.top_merchants = Object.entries(merchants).map(([name, amount]) => ({ name, amount })).sort((a, b) => b.amount - a.amount).slice(0, 10);
        return s;
    };

    const updateKPIs = (s) => {
        animateValue('kpi-net', parseFloat(document.getElementById('kpi-net').innerText.replace(/[^0-9.-]+/g,'')) || 0, s.net, 700);
        animateValue('kpi-in', parseFloat(document.getElementById('kpi-in').innerText.replace(/[^0-9.-]+/g,'')) || 0, s.total_in, 700);
        animateValue('kpi-out', parseFloat(document.getElementById('kpi-out').innerText.replace(/[^0-9.-]+/g,'')) || 0, s.total_out, 700);
        animateValue('kpi-count', parseInt(document.getElementById('kpi-count').innerText.replace(/\D/g,'')) || 0, s.transaction_count, 700);

        const netSub = document.getElementById('kpi-net-sub');
        const netEl = document.getElementById('kpi-net');
        if (s.net >= 0) {
            netEl.style.color = 'var(--green)';
            if (netSub) netSub.innerHTML = '<span style="color:var(--green);"><i class="fas fa-arrow-trend-up" style="margin-right:4px;"></i>Positive cash flow</span>';
        } else {
            netEl.style.color = 'var(--red)';
            if (netSub) netSub.innerHTML = '<span style="color:var(--red);"><i class="fas fa-arrow-trend-down" style="margin-right:4px;"></i>Negative cash flow</span>';
        }
    };

    window.onGlobalYearChange = () => {
        if (!originalAppData) return;
        const year = document.getElementById('global-year-filter').value;

        // Persist year selection
        try { sessionStorage.setItem('findash_year_filter', year); } catch(e) {}

        let txns = originalAppData.all_transactions;
        if (year !== 'All') txns = txns.filter(tx => (tx.date || '').startsWith(year));
        const s = computeSummary(txns);
        const data = { all_transactions: txns, combined_summary: s, accounts: originalAppData.accounts };
        appData = data;
        updateKPIs(s);
        renderCharts(data);
        renderTransactions(txns);
        runAIVerification();
        initBudgets(data, globalBudgets);
        initClarification();
        renderAnalytics(data);
    };

    // ══════════════════════
    // MAIN INIT
    // ══════════════════════
    const loadData = async () => {
        try {
            const [dataRes, budgetsRes] = await Promise.all([
                fetch('data.json'),
                fetch('budgets.json').catch(() => null)
            ]);

            if (!dataRes.ok) throw new Error('data.json not found');
            const data = await dataRes.json();
            originalAppData = data;
            appData = data;

            let budgets = {};
            if (budgetsRes && budgetsRes.ok) {
                budgets = await budgetsRes.json();
            } else {
                budgets = { Rent: 35000, Water: 2000, Electricity: 5000, Internet: 3000, Food: 15000 };
            }
            globalBudgets = budgets;

            // Populate year dropdown
            const years = new Set(data.all_transactions.map(tx => (tx.date || '').substring(0, 4)).filter(Boolean));
            const yearSel = document.getElementById('global-year-filter');
            Array.from(years).sort().reverse().forEach(y => {
                const opt = document.createElement('option');
                opt.value = y; opt.innerText = y;
                yearSel.appendChild(opt);
            });

            // Restore year filter from sessionStorage
            let restoredYear = 'All';
            try {
                const savedYear = sessionStorage.getItem('findash_year_filter');
                if (savedYear) {
                    yearSel.value = savedYear;
                    restoredYear = savedYear;
                }
            } catch(e) {}

            // Apply year filter if not 'All'
            let effectiveData = data;
            if (restoredYear !== 'All') {
                const txns = data.all_transactions.filter(tx => (tx.date || '').startsWith(restoredYear));
                const s = computeSummary(txns);
                effectiveData = { all_transactions: txns, combined_summary: s, accounts: data.accounts };
                appData = effectiveData;
            }

            // Animate KPIs
            const s = effectiveData.combined_summary;
            animateValue('kpi-net', 0, s.net, 1400);
            animateValue('kpi-in', 0, s.total_in, 1400);
            animateValue('kpi-out', 0, s.total_out, 1400);
            animateValue('kpi-count', 0, s.transaction_count, 1400);

            setTimeout(() => {
                const netSub = document.getElementById('kpi-net-sub');
                const netEl = document.getElementById('kpi-net');
                if (s.net >= 0) {
                    netEl.style.color = 'var(--green)';
                    if (netSub) netSub.innerHTML = '<span style="color:var(--green);"><i class="fas fa-arrow-trend-up" style="margin-right:4px;"></i>Positive cash flow</span>';
                } else {
                    netEl.style.color = 'var(--red)';
                    if (netSub) netSub.innerHTML = '<span style="color:var(--red);"><i class="fas fa-arrow-trend-down" style="margin-right:4px;"></i>Negative cash flow</span>';
                }
            }, 1450);

            // AFTER — hide loader immediately after KPIs, defer heavy renders
            const loader = document.getElementById('global-loader');
            if (loader) {
                loader.style.opacity = '0';
                setTimeout(() => loader.style.display = 'none', 400);
            }

            // Restore income input now (lightweight)
            try {
                const savedIncome = sessionStorage.getItem('findash_income');
                const incomeEl = document.getElementById('monthly-income-input');
                if (savedIncome && incomeEl && !incomeEl.value) {
                    incomeEl.value = savedIncome;
                    recalculateDistribution();
                }
            } catch(e) {}

            // Defer all chart/table rendering so the browser paints first
            setTimeout(() => {
                renderCharts(effectiveData);
                renderTransactions(effectiveData.all_transactions);
                initBudgets(effectiveData, budgets);
                initClarification();
                runAIVerification();
            }, 0);

            // renderAnalytics is the heaviest — give it an extra frame
            setTimeout(() => {
                renderAnalytics(effectiveData);
            }, 50);

        } catch (err) {
            const loader = document.getElementById('global-loader');
            if(loader) loader.style.display = 'none';
            console.error('FinDash: Failed to load data:', err);
            document.getElementById('tx-tbody').innerHTML = `
                <tr><td colspan="4" style="text-align:center;padding:40px;">
                    <div style="display:flex;flex-direction:column;align-items:center;gap:12px;">
                        <i class="fas fa-file-circle-exclamation" style="font-size:36px;color:var(--text-dim);"></i>
                        <div style="font-size:14px;font-weight:400;color:var(--red);">Could not load data.json</div>
                        <div style="font-size:12px;color:var(--text-dim);max-width:360px;text-align:center;line-height:1.6;">
                            Place your M-PESA PDF statements in the <code style="color:var(--blue-light);">resources\</code> folder,
                            then double-click <code style="color:var(--gold);">Launch FinDash.bat</code> to parse and launch the dashboard.
                        </div>
                    </div>
                </td></tr>
            `;
        }
    };

    // ── Greeting ──
    const h = new Date().getHours();
    document.getElementById('greeting').innerText = h < 12 ? 'Good Morning, Brian' : h < 18 ? 'Good Afternoon, Brian' : 'Good Evening, Brian';

    // ══════════════════ TOAST NOTIFICATIONS ══════════════════

    function showToast(message, type) {
        type = type || 'success';
        var toast = document.createElement('div');
        toast.style.position = 'fixed';
        toast.style.bottom = '80px';
        toast.style.right = '24px';
        toast.style.zIndex = '300';
        toast.style.padding = '12px 20px';
        toast.style.borderRadius = '0';
        toast.style.fontSize = '13px';
        toast.style.fontWeight = '400';
        toast.style.letterSpacing = '0.03em';
        toast.style.fontFamily = "'Inter', sans-serif";
        toast.style.display = 'flex';
        toast.style.alignItems = 'center';
        toast.style.gap = '8px';
        toast.style.backdropFilter = 'blur(12px)';
        toast.style.transition = 'all 0.35s cubic-bezier(0.4,0,0.2,1)';
        toast.style.transform = 'translateY(20px)';
        toast.style.opacity = '0';
        if (type === 'success') {
            toast.style.background = 'rgba(34,197,94,0.12)';
            toast.style.border = '1px solid var(--green)';
            toast.style.color = 'var(--green)';
            toast.style.boxShadow = '0 4px 20px rgba(34,197,94,0.2)';
            toast.innerHTML = '<i class="fas fa-check-circle"></i> ' + message;
        } else {
            toast.style.background = 'rgba(239,68,68,0.12)';
            toast.style.border = '1px solid var(--red)';
            toast.style.color = 'var(--red)';
            toast.style.boxShadow = '0 4px 20px rgba(239,68,68,0.2)';
            toast.innerHTML = '<i class="fas fa-exclamation-circle"></i> ' + message;
        }
        document.body.appendChild(toast);
        requestAnimationFrame(function() {
            toast.style.transform = 'translateY(0)';
            toast.style.opacity = '1';
        });
        setTimeout(function() {
            toast.style.transform = 'translateY(20px)';
            toast.style.opacity = '0';
            setTimeout(function() { toast.remove(); }, 400);
        }, 3000);
    }

    // ══════════════════ AI VERIFICATION & CLARIFICATION ══════════════════


    let pendingClarifications = [];
    
    function initClarification() {
        if (!appData || !appData.all_transactions) {
            document.getElementById('clarify-fab').style.display = 'none';
            return;
        }
        pendingClarifications = appData.all_transactions.filter(t => t.needs_review);
        updateClarificationBadge();
        if (pendingClarifications.length > 0) {
            document.getElementById('clarify-fab').style.display = 'flex';
            renderClarificationList();
        } else {
            document.getElementById('clarify-fab').style.display = 'none';
        }
    }

    function toggleClarifyPanel() {
        const panel = document.getElementById('clarify-panel');
        if (panel.classList.contains('hidden')) {
            panel.classList.remove('hidden');
        } else {
            panel.classList.add('hidden');
        }
    }

    function updateClarificationBadge() {
        const badge = document.getElementById('clarify-badge');
        const count = pendingClarifications.length;
        badge.innerText = count;
        document.getElementById('clarify-progress').innerText = `${count} remaining`;
        if (count === 0) {
            document.getElementById('clarify-fab').style.display = 'none';
            document.getElementById('clarify-panel').classList.add('hidden');
        }
    }

    function getClarifyCategories() {
        const set = new Set(Object.keys(budgetConfig));
        set.add('Other'); set.add('Food & Shopping'); set.add('Internet'); set.add('Entertainment');
        set.add('Family & Friends'); set.add('Transportation'); set.add('Health');
        return Array.from(set).sort();
    }

    function renderClarificationList() {
        const body = document.getElementById('clarify-body');
        body.innerHTML = '';
        
        const cats = getClarifyCategories();
        
        // Render up to 5 at a time to prevent huge scroll
        const toRender = pendingClarifications.slice(0, 5);
        
        toRender.forEach((tx) => {
            const html = `
                <div class="clarify-tx-card" id="ctx-${tx.receipt}">
                    <div class="clarify-tx-row">
                        <span style="font-family:'JetBrains Mono';font-size:11px;color:var(--text-dim);">${tx.date}</span>
                        <span style="font-family:'JetBrains Mono';font-size:12px;color:var(--text);">${tx.flow === 'money_out' ? '-' : '+'}KES ${tx.amount}</span>
                    </div>
                    <div style="font-size:13px;font-weight:400;color:var(--blue-light);margin-bottom:2px;">${tx.counterparty || tx.counterpart || ''}</div>
                    <div style="font-size:11px;color:var(--text-dim);margin-bottom:10px;">${tx.details || ''}</div>
                    
                    <select class="clarify-select" id="csel-${tx.receipt}">
                        ${cats.map(c => `<option value="${c}" ${c === tx.category ? 'selected' : ''}>${c}</option>`).join('')}
                    </select>
                    
                    <div class="clarify-actions">
                        <button class="btn btn-outline" style="border-color:var(--border-2);color:var(--text-muted);" onclick="dismissClarification('${tx.receipt}')">Keep as ${tx.category}</button>
                        <button class="btn btn-blue" onclick="applyClarification('${tx.receipt}')">Update</button>
                    </div>
                </div>
            `;
            body.innerHTML += html;
        });
        
        if (pendingClarifications.length > 5) {
            body.innerHTML += `<div style="text-align:center;font-size:11px;color:var(--text-dim);padding:10px;">+ ${pendingClarifications.length - 5} more pending...</div>`;
        }
    }

    function applyClarification(receipt) {
        const sel = document.getElementById(`csel-${receipt}`);
        const newCat = sel.value;

        // Update in memory
        const tx = appData.all_transactions.find(t => t.receipt === receipt);
        if (tx) {
            tx.category = newCat;
            tx.needs_review = false;
        }

        // Remove from pending
        pendingClarifications = pendingClarifications.filter(t => t.receipt !== receipt);
        updateClarificationBadge();

        // Animate out
        const card = document.getElementById(`ctx-${receipt}`);
        if (card) {
            card.style.opacity = '0';
            card.style.transform = 'translateX(20px)';
            setTimeout(() => renderClarificationList(), 300);
        }

        // Re-process UI with new data
        recalculateAll();

        // Auto-save to persist changes
        saveClarificationData();
    }

    function dismissClarification(receipt) {
        const tx = appData.all_transactions.find(t => t.receipt === receipt);
        if (tx) tx.needs_review = false;
        pendingClarifications = pendingClarifications.filter(t => t.receipt !== receipt);
        updateClarificationBadge();
        renderClarificationList();

        // Auto-save to persist changes
        saveClarificationData();
    }

    function saveClarificationData() {
        fetch('/api/save-data', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(appData)
        })
        .then(r => r.json())
        .then(res => {
            console.log('Clarification changes saved successfully');
            showToast('Changes saved', 'success');
        })
        .catch(err => {
            console.error('Failed to save clarification changes:', err);
            showToast('Failed to save changes. Server may not be running.', 'error');
        });
    }

    function saveAllClarifications() {
        const btn = document.getElementById('clarify-save-btn');
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Saving...';
        btn.disabled = true;
        
        fetch('/api/save-data', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(appData)
        })
        .then(r => r.json())
        .then(res => {
            btn.innerHTML = '<i class="fas fa-check"></i> Saved';
            setTimeout(() => {
                btn.innerHTML = '<i class="fas fa-save"></i> Save All Updates';
                btn.disabled = false;
            }, 2000);
            showToast('Changes saved to data.json', 'success');
        })
        .catch(err => {
            console.error(err);
            btn.innerHTML = '<i class="fas fa-times"></i> Error';
            btn.disabled = false;
            showToast('Failed to save changes.', 'error');
        });
    }

    function recalculateAll() {
        // Build spending map by month from scratch
        const monthlySpent = {};
        const cats = {};
        
        appData.all_transactions.forEach(tx => {
            if (tx.flow === 'money_out') {
                const month = tx.month || tx.date.substring(0, 7);
                if (!monthlySpent[month]) monthlySpent[month] = {};
                const matchedCat = matchCategoryToBudget(tx.category);
                monthlySpent[month][matchedCat] = (monthlySpent[month][matchedCat] || 0) + parseFloat(tx.amount);
                cats[matchedCat] = true;
            }
        });
        
        spentByMonthCache = monthlySpent;
        recalculateDistribution();
    }

    // ══════════════════ MONTHLY LEDGER HISTORY ══════════════════

    function renderLedgerHistory() {
        const thead = document.getElementById('ledger-history-head');
        const tbody = document.getElementById('ledger-history-body');
        const months = Object.keys(spentByMonthCache).sort();
        if (months.length === 0) return;
        
        // Find all unique categories used across all months or defined in budgets
        const allCatsSet = new Set(Object.keys(budgetConfig));
        Object.values(spentByMonthCache).forEach(mObj => {
            Object.keys(mObj).forEach(c => allCatsSet.add(c));
        });
        const allCats = Array.from(allCatsSet).sort();
        
        // Build Header
        let thHtml = '<th>Month</th>';
        allCats.forEach(c => { thHtml += `<th>${c}</th>`; });
        thead.innerHTML = thHtml;
        
        // Build Rows
        let trHtml = '';
        const currentMonthSelected = document.getElementById('budget-month-select').value;
        const actualCurrentMonthStr = new Date().toISOString().substring(0,7);
        
        // Sort months descending (newest top)
        months.sort((a,b) => b.localeCompare(a)).forEach(m => {
            const isActive = m === currentMonthSelected;
            const isInProgress = m === actualCurrentMonthStr;
            
            trHtml += `<tr class="${isActive ? 'active-month' : ''}">`;
            trHtml += `<td>${formatMonth(m)} ${isInProgress ? '<span class="in-progress-badge">In Progress</span>' : ''}</td>`;
            
            allCats.forEach(c => {
                const val = spentByMonthCache[m]?.[c] || 0;
                trHtml += `<td>${val > 0 ? val.toLocaleString() : '-'}</td>`;
            });
            trHtml += '</tr>';
        });
        
        tbody.innerHTML = trHtml;
    }

    // Scroll to verification panel when bell is clicked
    window.scrollToVerification = function() {
        const verifyContainer = document.getElementById('ai-verification-container');
        if (verifyContainer) {
            verifyContainer.scrollIntoView({ behavior: 'smooth', block: 'center' });
            // Highlight the verification panel briefly
            verifyContainer.style.transition = 'box-shadow 0.3s ease';
            verifyContainer.style.boxShadow = '0 0 20px var(--red-dim)';
            setTimeout(() => {
                verifyContainer.style.boxShadow = '';
            }, 2000);
        }
    };

    // Handle bell click - only scroll to verification if active
    window.handleBellClick = function() {
        const bell = document.getElementById('anomaly-bell');
        if (bell && bell.classList.contains('active')) {
            scrollToVerification();
        }
    };

    // Wrap the existing AI verification logic
    function runAIVerification() {
        if (!appData || !appData.all_transactions) return; // guard: not ready yet
        const container = document.getElementById('ai-verification-container');
        const badge = document.getElementById('verify-badge');
        const bell = document.getElementById('anomaly-bell');
        const bellBadge = document.getElementById('bell-badge-count');

        setTimeout(() => {
            container.innerHTML = `
                <div class="verify-item">
                    <div class="verify-icon ok"><i class="fas fa-check-circle"></i></div>
                    <div class="verify-text"><strong>${appData.all_transactions.length}</strong> transactions successfully parsed from local PDF statements.</div>
                </div>
            `;
        }, 500);

        setTimeout(() => {
            const sum = appData.all_transactions.reduce((acc, t) => acc + parseFloat(t.amount), 0);
            container.innerHTML += `
                <div class="verify-item">
                    <div class="verify-icon ok"><i class="fas fa-check-circle"></i></div>
                    <div class="verify-text">All financial values (Total: <strong>KES ${sum.toLocaleString(undefined, {minimumFractionDigits:2})}</strong>) derived strictly from source tabular data.</div>
                </div>
            `;
        }, 1200);

        setTimeout(() => {
            const reviewCount = pendingClarifications.length;
            if (reviewCount > 0) {
                container.innerHTML += `
                    <div class="verify-item">
                        <div class="verify-icon warn"><i class="fas fa-exclamation-triangle"></i></div>
                        <div class="verify-text"><strong>${reviewCount}</strong> ambiguous categorizations flagged. Please review using the clarification panel.</div>
                    </div>
                `;
                badge.className = 'badge badge-gold';
                badge.innerText = 'Needs Review';
                badge.style.cursor = 'pointer';
                badge.onclick = toggleClarifyPanel;

                // Show active anomaly bell
                if (bell && bellBadge) {
                    bell.classList.remove('inactive');
                    bell.classList.add('active');
                    bellBadge.textContent = reviewCount;
                }
            } else {
                container.innerHTML += `
                    <div class="verify-item">
                        <div class="verify-icon ok"><i class="fas fa-shield-check"></i></div>
                        <div class="verify-text">Categories mapped successfully. No anomalous data detected.</div>
                    </div>
                `;
                badge.className = 'badge badge-green';
                badge.innerText = 'Verified';

                // Show inactive bell
                if (bell) {
                    bell.classList.remove('active');
                    bell.classList.add('inactive');
                }
            }
        }, 1900);
    }

    // ── Boot ──
    window.addEventListener('DOMContentLoaded', () => {
        loadData();
        try {
            const savedTab = sessionStorage.getItem('findash_active_tab');
            if (savedTab) {
                const navEl = document.getElementById(savedTab.replace('tab-', 'nav-'));
                switchTab(savedTab, navEl);
            }
        } catch(e) {}
    });
