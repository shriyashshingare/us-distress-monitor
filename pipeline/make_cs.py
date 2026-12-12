"""Capital structure and liquidity package (debt instruments, liquidity and covenant sentences) for every
Point of View company, read from the fl_ filing extracts. Writes cs_00.json .. cs_31.json (cik mod 32).
usage: python make_cs.py --data out --out out
"""
import argparse, glob, json, os, re, sys

FOUT = '/home/claude/distress/fout'
DEBT_NOTE = re.compile(r'debt|borrowing|financing|notes payable|credit (facilit|agreement)', re.I)
TOTAL = re.compile(r'^(total (long[- ]term )?debt|total borrowings|total long[- ]term debt|long[- ]term debt(, net)?$|total debt, net|total)', re.I)
NUM = re.compile(r'^\(?\$?\s*[\d,]+(\.\d+)?\)?$|^[—–-]$')
DATE = re.compile(r'(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s*\d{4}', re.I)

def numcells(row): return [c for c in row[1:] if c and NUM.match(c.replace(' ', ''))]

def score_table(t):
    rows = t.get('r') or []
    if len(rows) < 4: return -1
    ctx = ' '.join([t.get('n') or '', t.get('t') or ''])
    if not DEBT_NOTE.search(ctx): return -1
    labels = [(r[0] or '').strip() for r in rows if r]
    if not any(TOTAL.match(l) for l in labels): return -1
    if re.search(r'matur(ities|ity) (of|schedule)|fair value|interest expense|year ending|20\d\d\s*$', ctx, re.I) and not re.search(r'consisted of|following', ctx, re.I): return -1
    numeric = sum(1 for r in rows if numcells(r))
    if numeric < 3: return -1
    s = numeric + (5 if re.search(r'debt consisted|long-term debt (consisted|was|is) |following:', ctx, re.I) else 0)
    s += 3 if any(re.search(r'notes?|term loan|bonds?|revolv|credit facility|debentures?', l, re.I) for l in labels) else 0
    s -= 4 if any(re.match(r'^(20\d\d|thereafter|remainder)', l, re.I) for l in labels) else 0  # maturity ladder
    return s

def to_raw(t):
    rows = t['r']; out = []
    heads = []
    for r in rows[:4]:
        heads += [m.group(0) for c in r for m in [DATE.search(c or '')] if m]
    heads = list(dict.fromkeys(heads))
    ncol = max((len(numcells(r)) for r in rows), default=0)
    if len(heads) < ncol:
        # header rows before the first numeric row: years or registrant names
        cand = []
        for r in rows:
            if numcells(r) and not re.match(r'^(19|20)\d\d$', (numcells(r)[0] or '').strip()): break
            cells = [c.strip() for c in r[1:] if c and c.strip() and c.strip() not in ('$', '%')]
            if len(cells) >= len(cand): cand = cells
        cand = [c for c in cand if not re.search(r'maturit|interest\s*rate|rate\b|due', c, re.I)] or cand
        if len(cand) >= ncol: heads = cand[-ncol:] if len(cand) > ncol else cand
    if any(re.match(r'^[\d,.—–-]+$', h.strip()) and not re.match(r'^(19|20)\d\d$', h.strip()) for h in heads): heads = []
    if heads: out.append('#cols\t' + '\t'.join(h.replace('\t', ' ') for h in heads))
    for r in rows:
        lab = (r[0] or '').strip(); vals = [c.replace('$', '').strip() for c in r[1:] if c and c.strip() not in ('$', '%', ')')]
        vals = [v for v in vals if NUM.match(v.replace(' ', '')) and not re.match(r'^(19|20)\d\d$', v.strip())]
        if not lab and not vals: continue
        if DATE.search(lab) and not vals: continue
        if not lab and vals and all(re.match(r'^(19|20)\d\d$', v) for v in vals): continue
        out.append('\t'.join([lab] + vals))
    return '\n'.join(out)

def unit_of(t, form_tables):
    ctx = ' '.join([t.get('t') or '', t.get('n') or ''] + [' '.join(r) for r in t['r'][:3]])
    if re.search(r'in millions|\(millions\)|\$ ?millions', ctx, re.I): return 'm'
    if re.search(r'in thousands|\(thousands\)|\$ ?thousands|000s', ctx, re.I): return 'k'
    return None

SENT = re.compile(r'(?<=[.;])\s+(?=[A-Z(])')
LIQ = re.compile(r'(available|availability|undrawn|unused|borrowing capacity|remaining capacity|letters? of credit).{0,160}(\$[\d,.]+\s*(million|billion)?)|(\$[\d,.]+\s*(million|billion)).{0,160}(available|availability|undrawn|unused|borrowing capacity)', re.I)
COV = re.compile(r'(covenant|ratio).{0,200}(not (to )?exceed|no (more|greater) than|at least|minimum|maximum|in compliance|compliance with|waiver|amend)', re.I)

def sentences(txt):
    txt = re.sub(r'\s+', ' ', txt or '')
    return [s.strip() for s in SENT.split(txt) if 40 <= len(s.strip()) <= 420]

def pick(txts, rx, k):
    out, seen = [], set()
    for t in txts:
        for s in sentences(t):
            key = s[:80]
            if rx.search(s) and key not in seen:
                seen.add(key); out.append(s)
            if len(out) >= k: return out
    return out

def first_val(row):
    for c in row[1:]:
        c = (c or '').replace('$', '').replace(' ', '')
        if re.match(r'^\(?[\d,]+(\.\d+)?\)?$', c):
            v = float(c.strip('()').replace(',', '')); return -v if c.startswith('(') else v
    return None

def reconcile(t, targets):
    '''best match of a total-like row's latest value against screen debt figures; returns (err, unit, label)'''
    best = None
    debtnote = bool(DEBT_NOTE.search(t.get('n') or ''))
    for r in t.get('r') or []:
        lab = (r[0] or '').strip()
        ok = re.search(r'debt|borrowings|notes', lab, re.I) or (debtnote and re.match(r'^total\b', lab, re.I))
        if not ok or re.search(r'assets|liabilities|equity|capitalization|interest', lab, re.I): continue
        vals = []
        for c in r[1:]:
            c = (c or '').replace('$', '').replace(' ', '')
            if re.match(r'^[\d,]+(\.\d+)?$', c): vals.append(float(c.replace(',', '')))
        for v in vals[:6]:
          if not v: continue
          for u, mult in (('k', 1e3), ('m', 1e6), ('u', 1)):
            for tgt in targets:
                if tgt:
                    err = abs(v * mult / tgt - 1) + (0.03 if v != vals[0] else 0)
                    if best is None or err < best[0]: best = (err, u, lab)
    return best

FL_DIRS = []  # extra folders with fl_ shards (e.g. the filing extracts of companies that are not flagged)
_FLC = {}
def fl_get(cik):
    k = cik % 160
    if k not in _FLC:
        if len(_FLC) > 3: _FLC.clear()
        d = {}
        for root in [FOUT] + FL_DIRS:
            p = f'{root}/fl_{k:03d}.json'
            if os.path.exists(p):
                d.update(json.load(open(p)))
        _FLC[k] = d
    return _FLC[k].get(str(cik)) or {}

def extract(cik, targets=()):
    sh = fl_get(cik)
    res = {'cik': cik}
    for form in ('q', 'k'):
        f = sh.get(form)
        if not f: continue
        if 'raw' not in res:
            cands = []
            for t in f.get('tables') or []:
                if len(t.get('r') or []) < 3: continue
                labs = ' | '.join((r[0] or '') for r in t['r'])
                hdr = ' '.join(' '.join(c or '' for c in r) for r in t['r'][:2])
                if len(re.findall(r'\b20[2-4]\d\b', hdr)) >= 4 or re.search(r'thereafter', hdr + labs, re.I): continue  # maturity ladder
                if re.search(r'total (current )?assets|total liabilities|total equity|operating revenues?|net income|retained earnings|paid-in|common stock|interest on (long-term )?debt|operating leases|purchase obligations|ratio of debt|fuel and purchased', labs, re.I): continue  # statements, obligations or capitalisation tables
                inst = sum(1 for r in t['r'] if re.search(r'notes?\b|bonds?|loans?\b|facilit|debentures?|term loan|due \d{4}|\d%|credit agreement|commercial paper|mortgage', r[0] or '', re.I))
                rc = reconcile(t, targets)
                # a debt-note table whose total row matches reported debt is kept even when its rows are named by issuer or currency
                if inst < 2 and not (rc and rc[0] <= 0.05 and DEBT_NOTE.search((t.get('n') or '') + ' ' + (t.get('t') or '')) and len(t['r']) >= 4): continue
                if rc and rc[0] <= 0.25:
                    sc = score_table(t); ctx = (t.get('n') or '') + ' ' + (t.get('t') or '')
                    if re.search(r'fair value|acquisition|investment|segment|lease|interest expense|pension|tax', ctx, re.I) and not DEBT_NOTE.search(t.get('n') or ''): continue
                    cands.append((rc[0] - 0.02 * max(sc, 0) - (0.05 if DEBT_NOTE.search(ctx) else 0), rc, t))
            if not cands:
                for t in f.get('tables') or []:
                    if not re.search(r'debt|capitaliz|financing', t.get('n') or '', re.I) or len(t.get('r') or []) < 3: continue
                    rows = t['r']; start = next((i for i, r in enumerate(rows) if re.search(r'debt|notes?\b|bonds?', r[0] or '', re.I) and not re.search(r'equity|stock', r[0] or '', re.I)), None)
                    if start is None: continue
                    t2 = {**t, 'r': rows[:2] + rows[start:]}
                    inst = sum(1 for r in t2['r'] if re.search(r'notes?\b|bonds?|loans?\b|facilit|debentures?|due \d{4}|\d%|mortgage', r[0] or '', re.I))
                    rc = reconcile(t2, targets)
                    if inst >= 2 and rc and rc[0] <= 0.25: cands.append((rc[0] + 0.1, rc, t2))
            if cands:
                _, rc, best = min(cands, key=lambda x: x[0])
                u = unit_of(best, f) or rc[1]
                res.update(raw=to_raw(best), unit=u, match=round(rc[0], 3), match_row=rc[2], source=f"{best.get('n') or 'Debt note'}, Form {f['form']} filed {f['date']}")
        sec = f.get('sections') or {}
        cov = sec.get('covenants'); cov = cov if isinstance(cov, list) else [cov or '']
        txts_liq = [sec.get('liquidity') or '', sec.get('debt') or '']
        res.setdefault('liq', []); res.setdefault('cov', [])
        if len(res['liq']) < 4: res['liq'] += [s for s in pick(txts_liq, LIQ, 4) if s not in res['liq']][:4 - len(res['liq'])]
        if len(res['cov']) < 3: res['cov'] += [s for s in pick(cov + [sec.get('debt') or ''], COV, 3) if s not in res['cov']][:3 - len(res['cov'])]
        res.setdefault('forms', []).append(f"{f['form']} {f['date']}")
    return res



NUMV = re.compile(r"^\(?-?[\d,]+(\.\d+)?\)?$")
SKIP2 = re.compile(r"^(long[- ]term debt|debt|borrowings)\b.*(excluding|net\b|noncurrent|non-current|less|portion|total|consolidated)|^(long[- ]term debt|total debt|debt)$|outstanding (debt|borrowings)$", re.I)
SKIP = re.compile(r"^(total|sub-?total|less\b|unamorti[sz]ed|current (portion|maturities)|net (of|debt)|long[- ]term debt(,? net| excluding.*| noncurrent.*)?$|"
                  r"debt,? net|carrying|.*discount|.*premium|.*issuance (costs|expenses)|fair value (hedge|adj)|\(in (thousands|millions)|"
                  r"in (thousands|millions)|amount due within|securities due within|currently payable|short-term (notes payable|money pool)|"
                  r"long-term debt of|total long-term|deferred financing|debt issuance)", re.I)
DATEISH = re.compile(r"(19|20)\d\d|january|february|march|april|may|june|july|august|september|october|november|december", re.I)


def num(c):
    c = (c or "").replace("$", "").replace(" ", "").strip()
    if c in ("—", "–", "-", ""):
        return 0.0
    if not NUMV.match(c):
        return None
    v = float(c.strip("()").replace(",", ""))
    return -v if c.startswith("(") else v


def klass(label):
    l = label.lower()
    if re.search(r"junior|subordinat|convertible|exchangeable|hybrid|preferred", l):
        return "sub"
    if re.search(r"lease", l) and not re.search(r"sale[- ]?leaseback", l):
        return "lease"
    if re.search(r"secured|first mortgage|mortgage bond|first lien|second lien|asset[- ]based|\babl\b|securiti[sz]|recovery bond|"
                 r"non-?recourse|limited-recourse|\bffb\b|equipment|sale[- ]?leaseback|vessel|aircraft|project|tugboat|turbine|"
                 r"receivables|a/r facility|financing obligation|fmb", l):
        return "sec"
    if re.search(r"revolv|credit (facility|agreement)|commercial paper|term loan|bank|borrowings|\btlb\b|line of credit|loan", l):
        return "bank"
    if re.search(r"notes?\b|debentures?|bonds?", l):
        return "unsec"
    return "other"


def parse(raw, unit):
    mult = {"k": 1e3, "m": 1e6, "u": 1.0}.get(unit or "m", 1e6)
    lines = (raw or "").split("\n")
    cols = []
    if lines and lines[0].startswith("#cols"):
        cols = [c.strip() for c in lines[0].split("\t")[1:]]
        lines = lines[1:]
    dated = len(cols) >= 2 and DATEISH.search(cols[0] or "") and DATEISH.search(cols[1] or "")
    rows, group, stated = [], "", None
    for ln in lines:
        parts = ln.split("\t")
        lab = parts[0].strip()
        vals = [num(c) for c in parts[1:] if c.strip() and c.strip() not in ("$", "%")]
        vals = [v for v in vals if v is not None]
        if not vals:
            if lab and not DATEISH.fullmatch(lab.strip(":")):
                group = lab.rstrip(":")
            continue
        if not lab:
            continue
        if re.match(r"^total\b", lab, re.I) and stated is None and re.search(r"debt|borrowings|principal", lab, re.I):
            stated = vals[0] * mult
        if SKIP.match(lab) or SKIP2.search(lab):
            continue
        name = lab
        if re.fullmatch(r"(19|20)\d\d(\s*\(.*\))?", lab) or len(lab) < 6:
            name = f"{group} {lab}".strip()
        cur = vals[0] * mult
        pri = vals[1] * mult if dated and len(vals) > 1 else None
        if cur <= 0 and not (pri and pri > 0):
            continue
        rate = re.search(r"(\d{1,2}(?:\.\d{1,3})?)\s*%", name)
        due = re.findall(r"(?:due|matur\w*|through|until|expir\w*)\D{0,20}((?:19|20)\d\d)", name, re.I)
        rows.append([re.sub(r"\s+", " ", name)[:110], round(cur), round(pri) if pri is not None else None,
                     klass(f"{group} {name}"), float(rate.group(1)) if rate else None, int(due[-1]) if due else None])
    # drop a hidden subtotal: a row equal to the sum of the others
    for _ in range(2):
        if len(rows) < 3:
            break
        big = max(rows, key=lambda r: r[1])
        rest = sum(r[1] for r in rows if r is not big)
        if rest and abs(big[1] / rest - 1) <= 0.1:
            rows.remove(big)
        else:
            break
    return rows, (cols[:2] if dated else cols[:1]), stated



CURATED = {"1749723": {"source": "Note 17 (Debt), Form 10-Q filed 16 Nov 2026", "terms": ["CoreCo Senior Term Loans: $607.8m principal ($571.3m take-back + $36.5m new money at a 4.0% discount), carried at $543.2m. Term SOFR + 6.125% cash, or PIK at +1.50% for the first 18 months. Amortisation about $1.5m a quarter from Dec 2026. Matures 11 Sep 2031.", "CoreCo Junior Term Loans: $103.0m principal (new money at a 3.0% discount), carried at $127.7m. Term SOFR + 8.125% cash, or PIK at +2.00% for the first 18 months. Amortisation about $0.3m a quarter from Dec 2026. Matures 11 Sep 2031. Make-whole for two years, then 3.0% and 1.5% prepayment premiums.", "Both CoreCo loans: first-priority liens on substantially all assets of the CoreCo Loan Parties; the CoreCo LC Facility ranks senior on shared collateral.", "FLNG 2 Loan Note: $400.0m principal, carried at $330.5m. Term SOFR + 3.00%, all PIK, compounding quarterly. No amortisation; matures 11 Sep 2029. Secured on the FLNG 2 assets; back-to-back with $400.0m of non-recourse term loans at the unconsolidated FLNG 2 Parent.", "Carrying values include contingent and future interest for lenders treated as troubled debt restructuring, so they differ from principal: $1,001.4m carried vs $1,110.8m face across the three new facilities.", "Gain on restructuring of debt in Q3 FY26: $1,180.3m = $1,113.8m on the terminated debt + $66.5m on the EB-5 loan. Gain on extinguishment of debt: $384.7m. Both non-recurring."]}}  # hand-checked key terms, kept on every run



def fit(rows, d):
    """Make the parsed instrument rows add up to reported debt, or give up. Tries the table as read, a units slip
    (thousands against millions), and dropping subtotal rows that repeat the rows above them."""
    labs = [x[0].strip().lower() for x in rows if x[1]]
    if labs and len(set(labs)) < 0.7 * len(labs):  # rows named by issuer, not instrument: not a usable stack
        return []
    ok = lambda rs: rs and 0.65 <= sum(x[1] for x in rs) / d <= 1.35
    if ok(rows):
        return rows
    for k in (1000.0, 0.001):
        rs = [[x[0], x[1] * k, (x[2] * k if isinstance(x[2], (int, float)) else x[2])] + list(x[3:]) for x in rows]
        if ok(rs):
            return rs
    # drop rows equal (within 1%) to the sum of a run of rows directly above them: hidden subtotals
    rs = list(rows); changed = True
    while changed and len(rs) > 2:
        changed = False
        for i in range(2, len(rs)):
            for j in range(0, i - 1):
                s_ = sum(x[1] for x in rs[j:i])
                if s_ and abs(rs[i][1] - s_) <= 0.01 * abs(s_):
                    rs = rs[:i] + rs[i + 1:]; changed = True; break
            if changed:
                break
    if ok(rs):
        return rs
    # a table that also lists the prior period or a second registrant in the same column set: keep the largest rows that fit
    srt = sorted(rs, key=lambda x: -x[1]); acc = []; t = 0
    for x in srt:
        if t + x[1] <= 1.05 * d:
            acc.append(x); t += x[1]
    if acc and len(acc) >= 2 and 0.9 <= t / d <= 1.05 and len(acc) >= 0.5 * len(rs):
        order = {id(x): i for i, x in enumerate(rs)}
        return sorted(acc, key=lambda x: order[id(x)])
    return []

def main():
    ap = argparse.ArgumentParser(description="Capital structure package for every Point of View company -> cs_00..31.json")
    ap.add_argument("--data", required=True, help="folder with companies.json, fl_*.json and pv_*.json (and povs.json if present)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fl-extra", action="append", default=[], help="another folder with fl_ shards (repeatable)")
    ap.add_argument("--all", action="store_true", help="every company in companies.json, not only Point of View companies")
    a = ap.parse_args()
    global FOUT
    FOUT = a.data
    FL_DIRS.extend(a.fl_extra)
    co = {r["cik"]: r for r in json.load(open(os.path.join(a.data, "companies.json")))}
    ciks = set()
    for f in glob.glob(os.path.join(a.data, "pv_*.json")):
        ciks |= {int(k) for k in json.load(open(f))}
    if os.path.exists(os.path.join(a.data, "povs.json")):
        ciks |= {int(p["key"]) for p in json.load(open(os.path.join(a.data, "povs.json"))) if p.get("scope") == "company"}
    if a.all:
        ciks |= set(co)
    shards = {i: {} for i in range(32)}
    n_inst = dropped = err = 0
    for c in sorted(ciks, key=lambda x: (x % 160, x)):
        r = co.get(c)
        if not r:
            continue
        try:
            v = extract(c, (r.get("total_debt"), r.get("lt_debt"), (r.get("lt_debt") or 0) + (r.get("st_debt") or 0)))
        except Exception:
            err += 1
            continue
        rows, cols, stated = parse(v.get("raw"), v.get("unit")) if v.get("raw") else ([], [], None)
        d = r.get("total_debt")
        if rows and d:
            rows = fit(rows, d)
            if not rows:
                dropped += 1
        e = {}
        if rows:
            e.update(inst=rows, cols=cols, isrc=v.get("source")); n_inst += 1
            if stated:
                e["stated"] = round(stated)
        liq = [s for s in (v.get("liq") or []) if len(s) < 400][:4]
        cov = [s for s in (v.get("cov") or []) if len(s) < 400][:3]
        if str(c) in CURATED:
            e["terms"] = CURATED[str(c)]["terms"]
            if e.get("inst"): e["isrc"] = CURATED[str(c)].get("source") or e["isrc"]
        if liq: e["liq"] = liq
        if cov: e["cov"] = cov
        if not e:  # no debt table or liquidity text could be read: the section is built from the balance sheet and statements
            e["basis"] = "statements"
        shards[c % 32][str(c)] = e
    os.makedirs(a.out, exist_ok=True)
    for i, d in shards.items():
        json.dump(d, open(os.path.join(a.out, f"cs_{i:02d}.json"), "w"), separators=(",", ":"), ensure_ascii=False)
    print(f"written {sum(len(d) for d in shards.values())} companies, {n_inst} with instrument tables, {dropped} dropped as not reconciling, errors {err}")


if __name__ == "__main__":
    main()
