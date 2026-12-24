#!/usr/bin/env node
// US Distress Monitor - apply the first-principles stage classification to out/companies.json and recompute sectors.json.
// Same code as the app (index.html), so the pipeline and the page agree.
// Usage: node stage_apply.js OUTDIR
const fs = require('fs'), path = require('path'); const window = globalThis;
const d3 = { sum: (a, f) => a.reduce((t, x) => t + (f ? f(x) : x), 0) };
window.DMSTAGE = (() => {
  const RF = 0.050, HY_OAS = 0.036, IG_SPREAD = 0.012, R_HY = RF + HY_OAS, R_IG = RF + IG_SPREAD;
  const REG = new Set(['Utilities & Power', 'REITs', 'Real Estate']);
  const RANK = { 'Defaulted': 8, 'Restructuring': 7, 'Distressed': 6, 'Funding: critical': 5, 'Stressed': 4, 'Funding: tight': 3, 'Watch': 2, 'Performing': 1, 'Not assessed': 0 };
  const nz = (v) => v != null && v === v;
  const one = (r) => {
    const debt = r.total_debt || 0, cash = r.cash || 0, assets = r.assets || 0, ebitda = r.ebitda_ttm, fcf = r.fcf, ocf = r.ocf, std = r.st_debt || 0, d24 = r.due_24m;
    const reg = REG.has(r.sector), rm = reg ? R_IG : R_HY, sig = (k) => !!r[k], why = [], sic = Number(r.sic) || 0, nm = r.name || '';
    const bdc = !sic && /capital corp|lending|credit (fund|corp|co)|bdc|investment corp|specialty finance|private credit/i.test(nm);
    const mreit = sic === 6798 && /mortgage|capital|finance|lending|credit|arbor realty|ares commercial real|acres commercial|adamas trust|chimera|rithm property|terra property trust|seven hills|nexpoint real estate fin|claros|granite point|franklin bsp realty|ready capital|redwood trust|advanced flower|chicago atlantic|sachem|agnc|annaly|two harbors|orchid island|dynex|ellington|mfa financial|armour residential|invesco mortgage|starwood property|ladder/i.test(nm);
    if (!sic || (sic >= 6000 && sic <= 6799 && sic !== 6798) || bdc || mreit) return ['Not assessed', ['financial company: leverage is its business, so these credit tests do not apply']];
    { const carry0 = nz(ebitda) && debt > 0 ? ebitda / (debt * rm) : null, cf0 = nz(ocf) ? ocf : 0;
      const healthy = carry0 != null && carry0 >= 2 && cf0 > 0 && (std <= 0 || (cash + cf0) / std >= 1);
      const hits = [['sig_chapter11', 'a bankruptcy'], ['sig_missed_interest', 'missed interest'], ['sig_acceleration', 'a default or early repayment trigger'], ['sig_forbearance', 'a forbearance agreement'], ['sig_rsa', 'a restructuring agreement']].filter(([k]) => sig(k));
      if (hits.length && healthy) return ['Watch', [`filings mention ${hits.map((x) => x[1]).join(' and ')}, but earnings cover interest ${carry0.toFixed(1)}x at today's rates and cash covers near-term debt: it may concern one loan or one subsidiary, check the filing`]]; }
    if (sig('sig_chapter11') || sig('sig_missed_interest') || sig('sig_acceleration')) return ['Defaulted', [['sig_chapter11', 'bankruptcy filing (8-K Item 1.03)'], ['sig_missed_interest', 'missed interest payment'], ['sig_acceleration', 'default or early repayment of debt triggered (8-K Item 2.04)']].filter(([k]) => sig(k)).map((x) => x[1])];
    const prop = (r.sector === 'REITs' || r.sector === 'Real Estate') && sig('sig_forbearance'); if ((sig('sig_forbearance') && !prop) || sig('sig_rsa')) return ['Restructuring', [['sig_forbearance', 'forbearance agreement with lenders'], ['sig_rsa', 'restructuring support agreement']].filter(([k]) => sig(k)).map((x) => x[1])];
    if (!debt && !assets && !cash && !nz(r.revenue_ttm) && !nz(r.net_income_ttm)) return ['Not assessed', ['no figures in the SEC data this screen reads, usually a foreign company that reports under IFRS']];
    const meaningful = debt >= 25e6 && (!assets || debt >= 0.05 * assets);
    if (meaningful && !nz(ebitda) && !nz(ocf) && !nz(fcf)) return ['Not assessed', ['debt is on file, but the SEC data has no earnings or cash flow for this company yet']];
    let burn = nz(ocf) && ocf < 0 ? -ocf : 0; const fburn = nz(fcf) && fcf < 0 ? -fcf : 0;
    if (!meaningful) { burn = burn || fburn; const rw = burn ? cash / burn * 12 : null;
      if (rw != null && rw < 12) return ['Funding: critical', [`cash covers about ${Math.round(rw)} months of burn, with no debt capacity to lean on`]];
      if (rw != null && rw < 24) return ['Funding: tight', [`cash covers about ${Math.round(rw)} months of burn: needs new equity or a partner within two years`]];
      if (sig('sig_going_concern') && burn) return ['Watch', ['going-concern language in filings while burning cash']];
      return ['Performing', []]; }
    const rw = burn ? cash / burn * 12 : null;
    const carry = nz(ebitda) ? ebitda / (debt * rm) : null;
    const cf = nz(ocf) ? ocf : (nz(fcf) ? fcf : 0);
    const liq12 = std > 0 ? (cash + cf) / std : null, liq24 = nz(d24) && d24 > 0 ? (cash + 2 * cf) / d24 : null;
    const lev = r.net_leverage, thr = reg ? 8 : 6, canRefi = carry != null && carry >= 1.5, pc = (x) => (x * 100).toFixed(1) + '%';
    if (nz(ebitda) && ebitda <= 0 && (burn || (liq12 != null && liq12 < 1))) why.push('EBITDA is negative: the business does not earn its interest at any rate');
    if (liq12 != null && liq12 < 1 && std > 0.1 * debt && !canRefi) why.push(liq12 > 0 ? `debt due within a year is ${(1 / liq12).toFixed(1)}x cash plus a year of operating cash flow, and earnings are too weak to refinance it` : 'debt due within a year with no cash or operating cash flow to meet it');
    if (rw != null && rw < 12) why.push(`cash runway about ${Math.round(rw)} months at the current operating burn`);
    if (carry != null && carry > 0 && carry < 0.75 && nz(fcf) && fcf < 0) why.push(`EBITDA covers only ${carry.toFixed(2)}x interest at today's ${pc(rm)} refinancing rate, and free cash flow is negative`);
    if (sig('sig_going_concern') && (burn || (carry != null && carry < 1))) why.push('going-concern doubt with weak cash generation');
    if (why.length) return ['Distressed', why];
    if (carry != null && carry < 1.5) why.push(`EBITDA would cover interest only ${carry.toFixed(2)}x if the debt were refinanced at today's ${pc(rm)}`);
    if (nz(lev) && lev > thr) why.push(`net leverage ${lev.toFixed(1)}x, above the ${thr}x the sector can carry`);
    if (liq24 != null && liq24 < 1 && !canRefi) why.push('debt due within 24 months exceeds cash plus two years of operating cash flow');
    if (sig('sig_covenant_breach') || sig('sig_covenant_waiver')) why.push('covenant breach or waiver'); if (prop) why.push('forbearance agreement on one or more property loans');
    if (rw != null && rw < 24) why.push(`cash runway about ${Math.round(rw)} months`);
    if (why.length && (r.assets_jump || 0) >= 1.5 && nz(ebitda) && ebitda > 0 && cf > 0 && !sig('sig_covenant_breach') && !sig('sig_covenant_waiver') && !sig('sig_going_concern')) return ['Watch', [...why, `total assets grew ${Math.round((r.assets_jump - 1) * 100)}% in the last three quarters, so these ratios do not yet hold a full year of the added earnings`]];
    if (why.length >= 2 || (why.length && (sig('sig_covenant_breach') || (carry != null && carry < 1)))) return ['Stressed', why];
    if (liq12 != null && liq12 < 1 && std > 0.1 * debt && canRefi) why.push('large maturity in the next 12 months: needs refinancing, which its earnings should support');
    const z = r.altman_z2, rg = r.rev_growth, om = r.op_margin, omp = r.op_margin_prev;
    if (nz(z) && z < 1.1) why.push("Altman Z'' in the distress zone");
    if (nz(rg) && rg < -0.10) why.push(`revenue down ${Math.round(Math.abs(rg) * 100)}% year on year`);
    if (nz(om) && nz(omp) && om - omp < -0.05) why.push('operating margin down more than 5 points');
    if (sig('sig_late_filing') || sig('sig_delisting')) why.push('late filing or exchange listing notice');
    if ((r.news_negative || 0) >= 3) why.push('negative news flow');
    return why.length ? ['Watch', why] : ['Performing', []]; };
  const apply = (rows) => { rows.forEach((r) => { if (r.tier_old != null) return; const [st, why] = one(r); r.tier_old = r.tier; r.reasons_old = r.reasons;
    r.tier = st; r.stage_n = RANK[st]; r.reasons = why.join('; '); }); return rows; };
  const SEV = new Set(['Defaulted', 'Restructuring', 'Distressed']);
  return { apply, RANK, rates: { RF, HY_OAS, R_HY, R_IG }, sev: (c) => !!c && SEV.has(c.tier), flag: (c) => !!c && (SEV.has(c.tier) || c.tier === 'Stressed'), fund: (c) => !!c && /^Funding/.test(c.tier || '') };
})();
// recompute the sector aggregates on the new stages
window.DMSECT = (store) => { const c = store.companies, s = store.sectors; if (!Array.isArray(c) || !Array.isArray(s) || !c.length || c[0].tier_old == null) return;
  const by = {}; c.forEach((r) => { const k = r.sector || 'Unclassified'; (by[k] = by[k] || { n: 0, fl: 0, sv: 0, d: 0 }); const b = by[k]; b.n++; if (DMSTAGE.flag(r)) { b.fl++; b.d += r.total_debt || 0; } if (DMSTAGE.sev(r)) b.sv++; });
  s.forEach((r) => { const b = by[r.sector]; if (!b) return; r.flagged = b.fl; r.severe = b.sv; r.stressed_debt = b.d; r.flagged_share = b.n ? b.fl / b.n : 0; }); };
const dir = process.argv[2] || 'out';
const comp = JSON.parse(fs.readFileSync(path.join(dir, 'companies.json'), 'utf8'));
const sect = JSON.parse(fs.readFileSync(path.join(dir, 'sectors.json'), 'utf8'));
DMSTAGE.apply(comp); DMSECT({ companies: comp, sectors: sect });
fs.writeFileSync(path.join(dir, 'companies.json'), JSON.stringify(comp));
fs.writeFileSync(path.join(dir, 'sectors.json'), JSON.stringify(sect));
const n = {}, d = {}; comp.forEach((c) => { n[c.tier] = (n[c.tier] || 0) + 1; d[c.tier] = (d[c.tier] || 0) + (c.total_debt || 0); });
Object.keys(DMSTAGE.RANK).forEach((t) => console.log(t.padEnd(18), String(n[t] || 0).padStart(5), ('$' + ((d[t] || 0) / 1e9).toFixed(0) + 'bn').padStart(9)));
console.log('done');
