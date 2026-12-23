'use client';

import { useCallback, useEffect, useState } from 'react';

type View = 'atlas' | 'research' | 'markets' | 'opportunities' | 'liquidators' | 'rewards' | 'delta' | 'economics' | 'evidence' | 'observatory' | 'gas' | 'capital';

const nav: { id: View; label: string; index: string }[] = [
  { id: 'atlas', label: 'Atlas', index: '00' },
  { id: 'research', label: 'Research', index: '01' },
  { id: 'markets', label: 'Morpho Markets', index: '02' },
  { id: 'opportunities', label: 'Liquidations', index: '03' },
  { id: 'liquidators', label: 'Liquidators', index: '04' },
  { id: 'rewards', label: 'Rewards', index: '05' },
  { id: 'economics', label: 'Economics', index: '06' },
  { id: 'delta', label: 'Delta', index: '07' },
  { id: 'evidence', label: 'Evidence', index: '08' },
  { id: 'observatory', label: 'Observatory', index: '09' },
  { id: 'gas', label: 'Polygon Gas', index: '10' },
  { id: 'capital', label: 'Protocol Coverage', index: '11' },
];

const fmt = (v: unknown) => v == null ? '—' : String(v);
const num = (v: unknown) => v == null ? '—' : Number(v).toLocaleString('en-US');
const money = (v: unknown) => v == null ? '—' : '$' + Number(v).toFixed(4);
const date = (v: unknown) => v ? new Date(String(v)).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }) : '—';
const duration = (v: unknown) => v == null ? '—' : Number(v) < 60 ? Number(v) + 's' : Math.floor(Number(v) / 60) + 'm ' + Number(v) % 60 + 's';
const short = (v: unknown) => v ? String(v).slice(0, 8) + '…' + String(v).slice(-6) : '—';
const sumRows = (rows: any[], key: string) => rows.reduce((n: number, row: any) => n + Number(row[key] || 0), 0);
const gwei = (v: unknown) => v == null ? '—' : Number(v).toFixed(2) + ' GWEI';

export default function AtlasPage() {
  const [view, setView] = useState<View>('atlas');
  const [data, setData] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState(true);
  const [lastRefresh, setLastRefresh] = useState<Date | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [selectedArtifact, setSelectedArtifact] = useState<any>(null);
  const [error, setError] = useState('');

  const refresh = useCallback(async (quiet = false) => {
    if (!quiet) setRefreshing(true);
    try {
      const keys = ['overview', 'gas', 'morpho', 'rewards'];
      const viewSource: Partial<Record<View, string>> = {
        research: 'research',
        delta: 'delta',
        evidence: 'evidence',
        observatory: 'observatory',
      };
      const activeSource = viewSource[view];
      if (activeSource) keys.push(activeSource);
      const results: { key: string; payload: any; error?: string }[] = await Promise.all(keys.map(async (key) => {
        try {
          const response = await fetch('/api/' + key, { cache: 'no-store' });
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return { key, payload: await response.json() };
        } catch (e) {
          return { key, payload: null, error: e instanceof Error ? e.message : 'source read failed' };
        }
      }));
      let network: any = null;
      let networkError = '';
      try {
        const response = await fetch('/api/network', { cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        network = await response.json();
      } catch (e) {
        networkError = e instanceof Error ? e.message : 'network status unavailable';
      }
      setData((previous) => {
        const next = { ...previous };
        for (const result of results) if (result.payload !== null) next[result.key] = result.payload;
        if (network !== null) next.network = network;
        return next;
      });
      setLastRefresh(new Date());
      const failures = results.filter((result) => result.error).map((result) => result.key);
      if (networkError) failures.push('network');
      setError(failures.length ? 'Partial refresh; unavailable sources: ' + failures.join(', ') : '');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Refresh failed');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [view]);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(() => refresh(true), 20000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const overview = data.overview || {};
  const runs = data.research?.runs || [];
  const artifacts = data.evidence?.artifacts || [];
  const rpc = overview.rpc || [];
  const latest = overview.latestRun || {};
  const comparison = {
    ...(data.delta?.comparison || {}),
    baseline_only: data.delta?.baseline_only,
    note: data.delta?.note,
  };
  const sources = data.delta?.sources || [];
  const morpho = data.morpho || {};
  const rewards = data.rewards || {};
  const candidateRows = morpho.candidates || [];
  const unhealthyRows = candidateRows.filter((row: any) => row.status === 'unhealthy_candidate' && row.is_healthy === false);
  const freshUnhealthy = sumRows(unhealthyRows, 'fresh');
  const staleUnhealthy = sumRows(unhealthyRows, 'stale');
  const planRows = morpho.plans || [];
  const simulationRows = morpho.simulations || [];
  const attemptRows = morpho.attempts || [];
  const recentPlans = morpho.recentPlans || [];
  const planCount = sumRows(planRows, 'plans');
  const grossPositivePlans = sumRows(planRows, 'gross_positive');
  const netPositivePlans = sumRows(planRows, 'net_positive');
  const simulationCount = sumRows(simulationRows, 'simulations');
  const positiveSimulations = sumRows(simulationRows, 'positive_net');
  const attemptCount = sumRows(attemptRows, 'attempts');
  const latestPlan = recentPlans.find((row: any) => row.net_profit_usd != null) || recentPlans[0] || null;
  const completedAt = overview.lastCompletedRun?.finished_at;
  const age = completedAt ? Math.max(0, Math.floor((Date.now() - new Date(completedAt).getTime()) / 60000)) : null;
  const freshness = age == null ? 'NO RUN' : age < 90 ? 'RECENT' : age < 420 ? 'AGING' : 'STALE';
  const claimCheck = rewards.latestClaimCheck || {};
  const claimableRecords = Number(rewards.claimableRecords || 0);
  const claimEconomics = rewards.claimEconomics || {};
  const claimGas = Number(claimEconomics.assessments || 0) > 0 ? money(claimEconomics.gasCostUsd) : 'NOT ESTIMATED';
  const claimNet = Number(claimEconomics.assessments || 0) > 0 ? money(claimEconomics.netClaimValueUsd) : 'NOT CALCULATED';
  const claimValue = claimableRecords > 0 ? money(rewards.claimableValueUsd) : 'NO CLAIMS';
  const gasSnapshot = rewards.liveGas || data.gas?.chains?.[0] || {};
  const protocolSummary = morpho.protocolSummary || {};
  const marketSummary = morpho.markets || {};
  const borrowerSummary = morpho.borrowers || {};
  const liquidationHistory = morpho.liquidationHistory || {};

  const openArtifact = async (id: number) => {
    try {
      const response = await fetch('/api/evidence?id=' + id, { cache: 'no-store' });
      const payload = await response.json();
      if (payload.artifact) setSelectedArtifact(payload.artifact);
    } catch {
      setError('Artifact could not be opened.');
    }
  };

  return (
    <main className="atlas-shell">
      <aside className="rail">
        <div className="brand"><span className="brand-mark">K</span><div><strong>KRATOS</strong><small>RESEARCH ATLAS</small></div></div>
        <div className="rail-caption">INSTRUMENT INDEX</div>
        <nav>
          {nav.map((item) => (
            <button key={item.id} className={'nav-item ' + (view === item.id ? 'active' : '')} onClick={() => { setView(item.id); setSelectedArtifact(null); }}>
              <span className="nav-index">{item.index}</span><span>{item.label}</span><span className="nav-arrow">↗</span>
            </button>
          ))}
        </nav>
        <div className="rail-bottom"><div className="rail-rule" /><span className="rail-label">POLYGON / CHAIN 137</span><span className="rail-label">EVIDENCE FIRST</span><span className="rail-foot">No signal is stronger<br />than its provenance.</span></div>
      </aside>

      <section className="workbench">
        <header className="topline">
          <div className="breadcrumb"><span>KRATOS</span><i>/</i><b>{nav.find((item) => item.id === view)?.label.toUpperCase()}</b></div>
          <div className="top-actions">
            <span className="live-mark"><i /> LIVE READ</span>
            <span className="refresh-time">UPDATED {lastRefresh ? lastRefresh.toLocaleTimeString('en-GB', { hour12: false }) : '—'}</span>
            <span className="network-button">POLYGON · 137 / FIXED SCOPE</span>
            <button className="refresh-button" onClick={() => refresh()}>↻ <span>{refreshing ? 'READING' : 'REFRESH'}</span></button>
          </div>
        </header>

        {error && <div className="error-strip">READ FAILURE · {error} · Previously loaded evidence is retained on screen.</div>}

        <div className="page-content">
          {view === 'atlas' && <>
            <section className="hero">
              <div className="eyebrow"><span>FIELD NOTE 001</span><span>POLYGON DEFI INTELLIGENCE</span><span>EST. 2026</span></div>
              <div className="hero-title-wrap"><h1>The shape<br /><em>of evidence.</em></h1><div className="hero-aside"><div className="orbital"><span className="orbit orbit-a" /><span className="orbit orbit-b" /><span className="orbit-core">K</span><span className="orbit-point" /></div><p>A live instrument for separating what has been observed from what has been established.</p></div></div>
              <div className="hero-foot"><span>RESEARCH ATLAS / VOL. 01</span><span>DISCOVERY → REVALIDATION → ECONOMICS → EXECUTION READINESS</span></div>
            </section>

            <section className="state-band">
              <div className="state-main"><span className="micro">LATEST MORPHO DISCOVERY</span><strong>{fmt(latest.status || (loading ? 'READING' : 'NO RECORD'))}</strong><span className="state-meta">{latest.run_id ? String(latest.run_id).slice(0, 18) + '…' : 'Awaiting durable run record'}</span></div>
              <div className="state-fresh"><span className="micro">DISCOVERY FRESHNESS</span><strong className={'freshness ' + freshness.toLowerCase().replace(' ', '-')}>{freshness}</strong><span className="state-meta">{age == null ? 'No completed Morpho discovery pass recorded' : age + ' minutes since last finish'}</span></div>
              <div className="state-next"><span className="micro">ACTIVE RESEARCH SCOPE</span><strong>POLYGON / 137</strong><span className="state-meta">{data.network?.rpc_configured ? 'RPC ready' : 'RPC status unavailable'} · {num(marketSummary.total_markets)} Morpho markets indexed</span></div>
            </section>

            <section className="section-block">
              <div className="section-heading"><div><span className="section-no">I — MARKET UNIVERSE</span><h2>What is being watched.</h2></div><p>Market and borrower counts describe indexed state, not liquidation opportunities.</p></div>
              <div className="measure-grid">
                <Measure label="MORPHO BLUE MARKETS" value={num(marketSummary.total_markets)} note="Polygon isolated markets in inventory" index="01" large />
                <Measure label="ACTIVE BORROWERS" value={num(borrowerSummary.active_borrowers)} note="Known borrowers with active positions" index="02" />
                <Measure label="LIQUIDATION EVENTS" value={num(liquidationHistory.liquidation_events)} note="Historical on-chain event records" index="03" />
                <Measure label="FRESH UNHEALTHY" value={num(freshUnhealthy)} note="Observed within the last 30 minutes" index="04" />
              </div>
            </section>

            <section className="section-block">
              <div className="section-heading"><div><span className="section-no">II — ECONOMIC FILTER</span><h2>What survived the numbers.</h2></div><p>Plans, simulations and realized transactions are separate states.</p></div>
              <div className="measure-grid">
                <Measure label="LIQUIDATION PLANS" value={num(planCount)} note="Persisted plan records" index="01" large />
                <Measure label="GROSS-POSITIVE PLANS" value={num(grossPositivePlans)} note="Before gas and exit costs" index="02" />
                <Measure label="NET-POSITIVE SIMULATIONS" value={num(positiveSimulations)} note="Exact fork simulations" index="03" />
                <Measure label="REALIZED ATTEMPTS" value={num(attemptCount)} note="Recorded on-chain outcomes" index="04" />
              </div>
            </section>

            <section className="section-block">
              <div className="section-heading"><div><span className="section-no">III — LATEST PLAN</span><h2>Economics without disguise.</h2></div><p>Indicative plan values are not realized profit or execution approval.</p></div>
              <div className="economics-plate">
                <div><span className="measure-label">LATEST PRICED PLAN NET</span><strong className={Number(latestPlan?.net_profit_usd) < 0 ? 'negative' : ''}>{money(latestPlan?.net_profit_usd)}</strong><span className="estimate-grade">{latestPlan?.status || 'NO PLAN RECORDED'}</span></div>
                <div className="equation"><span>GROSS REWARD</span><b>{money(latestPlan?.gross_profit_usd)}</b><i>−</i><span>ESTIMATED GAS</span><b>{money(latestPlan?.gas_cost_usd)}</b><i>=</i><span>NET ESTIMATE</span></div>
                <div className="economics-warning">No realized liquidation PnL is recorded. Execution remains disabled during the research and database audit.</div>
              </div>
            </section>

            <section className="section-block">
              <div className="section-heading"><div><span className="section-no">IV — INFRASTRUCTURE</span><h2>The instrument has a machine.</h2></div><p>RPC reachability, research freshness and execution readiness are different signals.</p></div>
              <div className="lab-grid"><div className="lab-stat"><span className="measure-label">MORPHO SIMULATIONS RECORDED</span><strong>{num(simulationCount)}</strong><span>{num(positiveSimulations)} net-positive · {num(attemptCount)} realized attempts</span></div><div className="lab-stat"><span className="measure-label">RPC ENDPOINTS · LATEST PER CHAIN</span><div className="rpc-list">{rpc.map((item: any) => <div className="rpc-row" key={item.chain_key}><i className={'dot ' + (item.success ? 'good' : 'bad')} /><b>{item.chain_key}</b><span>{item.actual_chain_id == null ? 'CHAIN UNKNOWN' : 'CHAIN ' + item.actual_chain_id}</span><em>{item.latency_ms == null ? '—' : Math.round(Number(item.latency_ms)) + ' ms'}</em></div>)}</div></div></div>
            </section>
            <footer className="atlas-footer"><span>KRATOS / RESEARCH ATLAS</span><span>TRUTH BEFORE SIGNAL.</span><span>BUILD 002 · {lastRefresh ? date(lastRefresh) : '—'}</span></footer>
          </>}

          {view === 'research' && <>
            <PageIntro code="01 / CYCLE RECORD" title="Research, in sequence." desc="Every cycle is a bounded collection of source reads, network probes and isolated fork tests. A run is not a continuous stream." />
            <div className="table-wrap"><table><thead><tr><th>RUN / STARTED</th><th>STATUS</th><th>DURATION</th><th>RPC</th><th>OBSERVATIONS</th><th>SIMS</th><th>ARTIFACTS</th></tr></thead><tbody>{runs.map((row: any) => <tr key={row.run_id}><td><b>{String(row.run_id).slice(0, 8)}</b><small>{date(row.started_at)}</small></td><td><Status value={row.status} /></td><td>{duration(row.duration_seconds)}</td><td>{num(row.rpc_count)}</td><td>{num(row.protocol_rows)}</td><td>{num(row.simulation_count)}</td><td>{num(row.artifact_count)}</td></tr>)}</tbody></table></div>
            <p className="footnote">The database contains {num(overview.runs?.total)} runs. This view displays the most recent 30. Interrupted runs remain visible as interruptions.</p>
          </>}

          {view === 'markets' && <>
            <PageIntro code="02 / MORPHO BLUE MARKET MAP" title="The isolated market universe." desc="Polygon Morpho markets are inventoried separately from borrower health. Market count is coverage; it is not evidence of a liquidatable position." />
            <div className="measure-grid">
              <Measure label="MARKETS INDEXED" value={num(marketSummary.total_markets)} note="Polygon market inventory" index="01" large />
              <Measure label="MARKETS SEEN · 24H" value={num(marketSummary.seen_24h)} note="Recent inventory observations" index="02" />
              <Measure label="ACTIVE BORROWER MARKETS" value={num(borrowerSummary.active_markets)} note="Markets with known active borrowers" index="03" />
              <Measure label="ACTIVE BORROWERS" value={num(borrowerSummary.active_borrowers)} note="Known borrower records" index="04" />
            </div>
            <div className="source-table"><h3>LLTV distribution</h3>{(morpho.marketTiers || []).map((tier: any) => <div className="source-row" key={String(tier.lltv_tier)}><b>{tier.lltv_tier == null ? 'UNCLASSIFIED' : String(tier.lltv_tier).replaceAll('_', ' ').toUpperCase()}</b><span>{num(tier.markets)} markets</span><small>POLYGON / MORPHO BLUE</small></div>)}</div>
            <p className="footnote">Latest market inventory observation: {date(marketSummary.latest)}. Market discovery is bounded to 100 markets per pass and rotates through the persisted market cursor.</p>
          </>}

          {view === 'opportunities' && <>
            <PageIntro code="03 / LIQUIDATION OPPORTUNITY FILTER" title="Unhealthy is not profitable." desc="A candidate must be revalidated against current Polygon state, simulated, and priced after live gas and exit costs before it can qualify." />
            <div className="measure-grid">
              <Measure label="FRESH UNHEALTHY" value={num(freshUnhealthy)} note="Last 30 minutes" index="01" large />
              <Measure label="STALE UNHEALTHY" value={num(staleUnhealthy)} note="Queued for current-block revalidation" index="02" />
              <Measure label="GROSS-POSITIVE PLANS" value={num(grossPositivePlans)} note="Before gas and exit costs" index="03" />
              <Measure label="NET-POSITIVE PLANS" value={num(netPositivePlans)} note="After estimated costs" index="04" />
            </div>
            <div className="table-wrap"><table><thead><tr><th>MARKET</th><th>BORROWER</th><th>DEBT TOKEN</th><th>DEBT UNITS</th><th>MAX REPAY UNITS</th><th>OBSERVED</th><th>VERIFIED BLOCK</th></tr></thead><tbody>{(morpho.freshCandidates || []).map((row: any) => <tr key={row.market_id + row.borrower_address}><td><b>{short(row.market_id)}</b></td><td>{short(row.borrower_address)}</td><td>{row.debt_token || '—'}</td><td>{row.debt_units == null ? '—' : Number(row.debt_units).toFixed(8)}</td><td>{row.max_borrow_units == null ? '—' : Number(row.max_borrow_units).toFixed(8)}</td><td>{date(row.observed_at)}</td><td>{fmt(row.verified_block)}</td></tr>)}</tbody></table></div>
            <div className="source-table"><h3>Plan state ledger</h3>{planRows.map((row: any) => <div className="source-row" key={row.status}><b>{String(row.status).replaceAll('_', ' ')}</b><span>{num(row.plans)} plans</span><span>{num(row.gross_positive)} gross-positive</span><span>{num(row.net_positive)} net-positive</span><small>LAST {date(row.latest)}</small></div>)}</div>
            <div className="source-table"><h3>Simulation state ledger</h3>{simulationRows.map((row: any) => <div className="source-row" key={row.status}><b>{String(row.status).replaceAll('_', ' ')}</b><span>{num(row.simulations)} simulations</span><span>{num(row.positive_net)} net-positive</span><small>LAST {date(row.latest)}</small></div>)}</div>
            <p className="footnote">Stale candidates are priority hints only. KRATOS re-reads their current position before creating a new plan. No execution-ready opportunity or realized profit is implied by an unhealthy status.</p>
          </>}

          {view === 'liquidators' && <>
            <PageIntro code="04 / HISTORICAL LIQUIDATOR FIELD" title="Who is actually liquidating?" desc="Historical Morpho Blue liquidation events are grouped by caller address, market coverage and borrower reach. Counts are on-chain observations, not proof of profit." />
            <div className="measure-grid">
              <Measure label="LIQUIDATION EVENTS" value={num(liquidationHistory.liquidation_events)} note="Indexed Polygon events" index="01" large />
              <Measure label="MARKETS WITH LIQUIDATIONS" value={num(liquidationHistory.markets)} note="Distinct market IDs" index="02" />
              <Measure label="BORROWERS LIQUIDATED" value={num(liquidationHistory.borrowers)} note="Distinct borrower addresses" index="03" />
              <Measure label="LIQUIDATOR ADDRESSES" value={num(liquidationHistory.liquidators)} note="Distinct caller addresses" index="04" />
            </div>
            <div className="table-wrap"><table><thead><tr><th>LIQUIDATOR</th><th>EVENTS</th><th>MARKETS</th><th>BORROWERS</th><th>LATEST BLOCK</th></tr></thead><tbody>{(morpho.topLiquidators || []).map((row: any) => <tr key={row.address}><td><b>{short(row.address)}</b></td><td>{num(row.liquidations)}</td><td>{num(row.markets)}</td><td>{num(row.borrowers)}</td><td>{fmt(row.latest_block)}</td></tr>)}</tbody></table></div>
            <div className="table-wrap"><table><thead><tr><th>MARKET</th><th>LOAN TOKEN</th><th>COLLATERAL TOKEN</th><th>LIQUIDATIONS</th><th>LIQUIDATORS</th><th>BORROWERS</th></tr></thead><tbody>{(morpho.topMarkets || []).map((row: any) => <tr key={row.market_id}><td><b>{short(row.market_id)}</b></td><td>{short(row.loan_token)}</td><td>{short(row.collateral_token)}</td><td>{num(row.liquidations)}</td><td>{num(row.liquidators)}</td><td>{num(row.borrowers)}</td></tr>)}</tbody></table></div>
            <p className="footnote">Latest indexed liquidation block: {fmt(liquidationHistory.latest_block)}. Profitability attribution requires transaction receipts, token prices, seized-asset disposal and gas; event counts alone are not PnL.</p>
          </>}

          {view === 'rewards' && <>
            <PageIntro code="05 / POLYGON REWARD ECONOMICS" title="Claimable is not the same as valuable." desc="Only wallet-confirmed Polygon Merkl records enter claim economics. Gross reward, claim gas and net value remain separate; no record is treated as zero-cost profit." />
            <div className="measure-grid">
              <Measure label="MERKL RECORDS" value={num(rewards.campaigns?.records)} note="Persisted Polygon reward observations" index="01" large />
              <Measure label="WALLET CLAIMABLES" value={num(claimableRecords)} note="Latest source-confirmed check" index="02" />
              <Measure label="CLAIMABLE VALUE" value={claimValue} note="USD estimate only when records exist" index="03" />
              <Measure label="NET CLAIM VALUE" value={claimNet} note="After assessed claim gas" index="04" />
            </div>
            <div className="economics-plate">
              <div><span className="measure-label">LATEST WALLET CHECK</span><strong>{claimCheck.status === 'no_records_returned' ? 'NO CLAIMS' : fmt(claimCheck.status)}</strong><span className="estimate-grade">{date(claimCheck.checked_at)}</span></div>
              <div className="equation"><span>GROSS REWARD</span><b>{money(claimEconomics.grossRewardUsd)}</b><i>−</i><span>CLAIM GAS</span><b>{claimGas}</b><i>=</i><span>NET VALUE</span><b>{claimNet}</b></div>
              <div className="economics-warning">{rewards.interpretation || 'No claimability result is available.'} Beefy harvest research is disabled by scope. No signing, approvals or claims are performed.</div>
            </div>
            <div className="source-table"><h3>Live Polygon gas context</h3><div className="source-row"><b>{String(gasSnapshot.chain || 'polygon').toUpperCase()} · {fmt(gasSnapshot.chainId || 137)}</b><span>{gwei(gasSnapshot.gasPriceGwei)}</span><span>NATIVE {gasSnapshot.nativePriceUsd == null ? '—' : money(gasSnapshot.nativePriceUsd)}</span><small>300 GWEI EXECUTION CEILING</small></div></div>
            <div className="source-table"><h3>Reward observations</h3>{(rewards.recentRewards || []).length ? rewards.recentRewards.map((row: any) => <div className="source-row" key={row.reward_id}><b>{row.protocol || row.reward_id}</b><span>{row.reward_token_symbol || '—'} · {money(row.amount_usd)}</span><span>{row.eligibility_status || row.status}</span><small>{date(row.observed_at)}</small></div>) : <p>No Polygon Merkl reward records are currently persisted. The latest wallet check returned {num(claimableRecords)} claimable records.</p>}</div>
          </>}

          {view === 'economics' && <>
            <PageIntro code="06 / LIQUIDATION VALUE DECOMPOSITION" title="Economics without disguise." desc="Every stored Morpho plan retains gross reward, live gas cost and net estimate. Exact simulation outcomes remain a separate evidence layer." />
            <div className="economics-list">{recentPlans.map((row: any) => <article className="estimate-row" key={row.plan_id}>
              <div className="estimate-head"><span>PLAN {row.plan_id} · {date(row.created_at)}</span><Status value={row.status} /></div>
              <h3>{row.debt_token || short(row.market_id)} · {Number(row.repay_bps || 0) / 100}% repayment</h3>
              <div className="estimate-equation"><div><small>GROSS REWARD</small><b>{money(row.gross_profit_usd)}</b></div><span>−</span><div><small>GAS COST</small><b>{money(row.gas_cost_usd)}</b></div><span>=</span><div><small>NET ESTIMATE</small><b className={Number(row.net_profit_usd) < 0 ? 'negative' : ''}>{money(row.net_profit_usd)}</b></div></div>
              <p>Gas {gwei(row.gas_price_wei == null ? null : Number(row.gas_price_wei) / 1e9)} · gas limit {num(row.gas_limit_estimate)} · {short(row.borrower_address)}</p>
            </article>)}</div>
            <div className="principle-note">No annualization. No inferred realized PnL. No positive opportunity label while gas, exit liquidity and transaction simulation do not support it.</div>
          </>}

          {view === 'delta' && <>
            <PageIntro code="07 / SNAPSHOT DIFFERENCE" title="Change is not discovery." desc="Compare the two latest run snapshots by source, chain and product identity. A changed payload is recorded as change—not promoted to an opportunity." />
            <DeltaPanel cmp={comparison} />
            <div className="source-table"><h3>Source fingerprint ledger</h3>{sources.map((row: any) => <div className="source-row" key={row.source}><b>{row.source}</b><span>{num(row.observations)} observations</span><span>{num(row.product_ids)} product IDs</span><span>{num(row.payload_fingerprints)} payload fingerprints</span><small>LAST {date(row.last_observed)}</small></div>)}</div>
          </>}

          {view === 'evidence' && <>
            <PageIntro code="08 / PROVENANCE ARCHIVE" title="Every claim has a trail." desc="Raw artifacts are immutable research outputs. Inspect the content and its digest rather than relying on a dashboard summary." />
            <div className="artifact-list">{artifacts.map((row: any) => <button className="artifact-row" key={row.artifact_id} onClick={() => openArtifact(row.artifact_id)}><span className="artifact-id">#{row.artifact_id}</span><span className="artifact-name"><b>{row.artifact_name}</b><small>{row.artifact_type} · {date(row.observed_at)}</small></span><span className="artifact-size">{num(row.byte_length)} bytes</span><span className="artifact-open">OPEN ↗</span></button>)}</div>
            {selectedArtifact && <div className="artifact-inspector"><div className="inspector-head"><div><span className="section-no">ARTIFACT #{selectedArtifact.artifact_id}</span><h3>{selectedArtifact.artifact_name}</h3></div><button onClick={() => setSelectedArtifact(null)}>CLOSE ×</button></div><div className="digest">SHA-256 · {selectedArtifact.content_sha256}</div><pre>{selectedArtifact.content_text}</pre></div>}
          </>}

          {view === 'observatory' && <>
            <PageIntro code="09 / INFRASTRUCTURE OBSERVATORY" title="The instrument has a machine." desc="Service reachability, process state and research freshness are different signals. This page keeps them separate." />
            <div className="infra-grid"><InfraCard label="RENDER / HEALTH" data={data.observatory?.health} /><InfraCard label="RENDER / PROCESS STATE" data={data.observatory?.processStatus} /></div>
            <div className="source-table"><h3>Operational semantics</h3><p>Morpho discovery processes up to 100 markets and 25 event histories per pass, on a 120-second schedule. Planning runs independently every 30 seconds; simulation checks run every 15 seconds. Slow borrower pagination cannot hold up opportunity planning.</p><p>Live execution, contract deployment and startup allowlist synchronization are disabled during this audit. The dashboard refreshes its read model every twenty seconds while open. A successful /ping proves only that the HTTP process responded; it does not prove a research cycle completed.</p></div>
          </>}

          {view === 'gas' && <>
            <PageIntro code="10 / POLYGON EXECUTION COSTS" title="The price of operating." desc="Live Polygon gas is read independently from the research database. The 300 Gwei ceiling blocks execution, not discovery or research." />
            <div className="measure-grid">
              <Measure label="LIVE GAS PRICE" value={gwei(gasSnapshot.gasPriceGwei)} note="Polygon eth_gasPrice / live source" index="01" large />
              <Measure label="NATIVE TOKEN USD" value={money(gasSnapshot.nativePriceUsd)} note="POL market reference" index="02" />
              <Measure label="EXECUTION CEILING" value="300 GWEI" note="Hard maximum; cannot be raised by environment setting" index="03" />
              <Measure label="EXECUTION STATE" value="DISABLED" note="Research and simulation remain read-only" index="04" />
            </div>
            <div className="source-table"><h3>Live fee source</h3><div className="source-row"><b>POLYGON · CHAIN 137</b><span>{gasSnapshot.status || '—'}</span><span>{gasSnapshot.rpcSource || gasSnapshot.endpointHost || 'PUBLIC RPC'}</span><small>OBSERVED {date(gasSnapshot.observedAt)}</small></div></div>
            <p className="delta-caveat">Gas cost is transaction-specific: gas units × live gas price × native-token USD price. No generic benchmark is treated as an execution estimate.</p>
          </>}

          {view === 'capital' && <>
            <PageIntro code="11 / POLYGON PROTOCOL COVERAGE" title="Coverage is not integration." desc="Only adapters with borrower discovery enabled appear below. Metadata-only and historical protocols remain distinguishable from working discovery paths." />
            <div className="measure-grid">
              <Measure label="CATALOGUED TARGETS" value={num(protocolSummary.total_targets)} note="Polygon protocol catalogue" index="01" large />
              <Measure label="BORROWER SCANNERS" value={num(protocolSummary.borrower_scanners)} note="Discovery enabled" index="02" />
              <Measure label="PARTIAL ADAPTERS" value={num(protocolSummary.partial_adapters)} note="Require deeper verification" index="03" />
              <Measure label="EXECUTION ENABLED" value={num(protocolSummary.execution_enabled)} note="No protocol is execution-approved" index="04" />
            </div>
            <div className="table-wrap"><table><thead><tr><th>PROTOCOL</th><th>ADAPTER</th><th>LIQUIDATION MODEL</th><th>TVL USD</th><th>DISCOVERY</th><th>EXECUTION</th></tr></thead><tbody>{(morpho.protocols || []).map((row: any) => <tr key={row.protocol_name}><td><b>{row.protocol_name}</b></td><td>{row.adapter_family}</td><td>{row.liquidation_model}</td><td>{money(row.tvl_usd)}</td><td><Status value={row.adapter_status} /></td><td>{row.execution_enabled ? 'ENABLED' : 'OFF'}</td></tr>)}</tbody></table></div>
            <p className="footnote">All listed borrower adapters are currently marked partial. The remaining catalogue includes {num(protocolSummary.metadata_only)} metadata-only and {num(protocolSummary.historical_only)} historical-only targets. A catalogue entry does not establish complete borrower coverage, verified liquidation mechanics or execution readiness.</p>
          </>}
        </div>
      </section>
    </main>
  );
}

function Measure({ label, value, note, index, large = false }: { label: string; value: string; note: string; index: string; large?: boolean }) {
  return <div className={'measure ' + (large ? 'measure-large' : '')}><span className="measure-label">{label}</span><strong>{value}</strong><span className="measure-note">{note}</span><span className="measure-index">{index}</span></div>;
}

function PageIntro({ code, title, desc }: { code: string; title: string; desc: string }) {
  return <section className="page-intro"><span className="section-no">{code}</span><h1>{title}</h1><p>{desc}</p></section>;
}

function Status({ value }: { value: unknown }) {
  const status = String(value || 'unknown');
  const color = /completed|passed|connected|healthy|live/i.test(status) ? 'status-good' : /failed|error|negative|stale|blocked/i.test(status) ? 'status-bad' : 'status-neutral';
  return <span className={'status ' + color}>{status.replaceAll('_', ' ')}</span>;
}

function DeltaPanel({ cmp }: { cmp: any }) {
  return <div className="delta-panel"><div className="delta-title"><span>LAST TWO RECORDED RUNS</span><span>{cmp.prior_at ? date(cmp.prior_at) + ' → ' + date(cmp.current_at) : 'INSUFFICIENT HISTORY'}</span></div><div className="delta-numbers"><div><strong>{num(cmp.added)}</strong><span>ADDED</span></div><div><strong>{num(cmp.changed)}</strong><span>PAYLOAD CHANGED</span></div><div><strong>{num(cmp.unchanged)}</strong><span>UNCHANGED</span></div><div><strong>{num(cmp.removed)}</strong><span>NOT PRESENT</span></div></div><div className="delta-caveat">{cmp.baseline_only ? cmp.note : 'A payload difference can reflect metadata, APY, TVL, or source formatting. It is not automatically a newly discovered strategy.'}</div></div>;
}

function InfraCard({ label, data }: { label: string; data: any }) {
  return <article className="infra-card"><span className="measure-label">{label}</span><div className="infra-state"><i className={'dot ' + (data?.ok ? 'good' : 'bad')} /><b>{data?.ok ? 'RESPONDING' : 'UNAVAILABLE'}</b><span>{data?.status ?? '—'} · {data?.latencyMs ?? '—'} ms</span></div><pre>{data?.body ? JSON.stringify(data.body, null, 2) : data?.error || 'No response received'}</pre><small>CHECKED {date(data?.checkedAt)}</small></article>;
}
