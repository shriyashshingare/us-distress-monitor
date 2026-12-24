"""
US Distress Monitor - automatic Points of View for every Severe and High company.

Builds the ten-bullet house-style Point of View from data already produced by the other scripts:
companies.json, events.json, news.json, profiles.json (build_data / statements), st_XX.json (XBRL statements)
and fl_XXX.json (10-Q / 10-K extracts from filings.py). All numbers are computed here.

Writes <out>/pv_00.json .. pv_31.json  ->  {cik: point_of_view}, a company lives in pv_<cik mod 32>.

Usage: python pov_auto.py --data app --filings fout --out app
"""
import argparse, datetime as dt, glob, json, os, re

MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
NSHARD = 32


# ------------------------------------------------------------------ formatting (house style)
def m(v):
    """$X.Xm with brackets for negatives."""
    if v is None:
        return "n/a"
    x = v / 1e6
    return f"(${abs(x):,.1f}m)" if x < 0 else f"${x:,.1f}m"


def chg(new, old, word=True):
    """'up 12.3% / $4.5m' or 'down (2.5%) / ($4.8m)'; percentage only when the base is positive."""
    d = new - old
    pct = None if old is None or old <= 0 else d / old * 100
    if d >= 0:
        return f"up {pct:,.1f}% / {m(d)}" if pct is not None else f"up {m(d)}"
    return f"down ({abs(pct):,.1f}%) / {m(d)}" if pct is not None else f"down {m(d)}"


def pc(x):
    return f"({abs(x) * 100:.1f}%)" if x < 0 else f"{x * 100:.1f}%"


def bps(a, b):
    if abs(a - b) > 0.5 or (a < 0) != (b < 0):
        return "swung " + ("up" if a > b else "down")
    d = int(round((a - b) * 1e4 / 10.0)) * 10
    return f"expanded {d:,} bps" if d > 0 else (f"contracted {abs(d):,} bps" if d < 0 else "flat")


def ddate(s):
    y, mo, d = map(int, s[:10].split("-"))
    return f"{d} {MON[mo - 1]} {y}"


def fiscal(end, fye_month):
    """('Q3', 26) for a quarter end given the fiscal year-end month."""
    y, mo, _ = map(int, end.split("-"))
    fy = y if mo <= fye_month else y + 1
    start = fye_month % 12 + 1
    q = ((mo - start) % 12) // 3 + 1
    return q, fy % 100


def fye_month(prof):
    f = (prof or {}).get("fye") or "Dec 31"
    try:
        return MON.index(f[:3]) + 1
    except ValueError:
        return 12


# ------------------------------------------------------------------ helpers on data
def series(block, name):
    for sec in ("pl", "bs", "cf"):
        for n, vals in block.get(sec, []):
            if n == name:
                return vals
    return None


def year_apart(a, b):
    da, db = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
    return 330 <= (da - db).days <= 400


SENT = re.compile(r"(?<=[.;])\s+(?=[A-Z(•])")


def sentences(text):
    if not text:
        return []
    if isinstance(text, list):
        text = " ".join(text)
    return [s.strip(" •") for s in SENT.split(text.replace("\n", " ")) if 40 <= len(s.strip()) <= 420]


def first_sentence(text, pat, n=1):
    out = []
    for s in sentences(text):
        if re.search(pat, s, re.I) and s not in out:
            out.append(s if s.endswith(".") else s + ".")
            if len(out) >= n:
                break
    return out


EVENT_ORDER = ["chapter11", "rsa", "missed_interest", "acceleration", "forbearance", "covenant_breach",
               "covenant_waiver", "going_concern", "late_filing", "delisting", "rating_filing"]
EVENT_TXT = {"chapter11": "a bankruptcy 8-K (Item 1.03)", "rsa": "a restructuring support agreement",
             "missed_interest": "a skipped interest payment", "acceleration": "a debt-acceleration 8-K (Item 2.04)",
             "forbearance": "a forbearance agreement", "covenant_breach": "covenant breach language",
             "covenant_waiver": "a covenant waiver or amendment", "going_concern": "going-concern doubt",
             "late_filing": "a late-filing notice (NT 10-K/10-Q)", "delisting": "an exchange listing notice (8-K Item 3.01)",
             "rating_filing": "credit-rating language"}
MGMT = re.compile(r"\b(CEO|CFO|COO|chief (executive|financial|operating) officer|president)\b.*\b(resign|step(s|ped)? down|depart|exit|leav|appoint|name[sd]|hire|replace|successor|interim|retire|fired|ousted)|"
                  r"\b(resign|step(s|ped)? down|depart|appoint|name[sd]|interim|retire)\w*\b.*\b(CEO|CFO|COO|chief executive|chief financial)\b", re.I)
RESTR = re.compile(r"restructuring (plan|program|programme|initiative|activities)|workforce reduction|reduction in force|reduced (its|our) workforce|"
                   r"cost[- ](reduction|savings) (plan|program|initiative)|plant clos|facility clos|exit activit|strategic alternatives|wind[- ]down", re.I)


def num(x):
    x = (x or "").replace("$", "").replace(",", "").replace(" ", "")
    neg = x.startswith("(")
    x = x.strip("()")
    try:
        v = float(x)
    except ValueError:
        return None
    return -v if neg else v


def pick_scale(v, ref):
    """Units of a filing table when the heading does not say: the scale that puts the value nearest a known magnitude."""
    if not ref or ref <= 0:
        return None
    import math
    return min((1, 1e3, 1e6), key=lambda sc: abs(math.log10(max(v * sc, 1)) - math.log10(ref)))


def table_revenue(f, ref=None):
    """(current quarter, prior-year quarter) revenue from the 10-Q income statement table, in dollars."""
    for t in (f or {}).get("tables", [])[:12]:
        ttl = t.get("t", "").upper()
        if not re.search(r"OPERATIONS|INCOME|EARNINGS", ttl) or "COMPREHENSIVE" in ttl and "OPERATIONS" not in ttl:
            continue
        hdr = " ".join(" ".join(r) for r in t["r"][:4]).lower()
        if "three months" not in hdr and "quarter" not in hdr and "13 weeks" not in hdr:
            continue
        unit = (t.get("t", "") + " " + hdr).lower()
        scale = 1e6 if "in millions" in unit else (1e3 if "in thousands" in unit else None)
        for r in t["r"]:
            if re.match(r"^(total (net )?revenues?|revenues?|net revenues?|net sales|total net sales|sales|operating revenues?|total operating revenues?)\b", r[0].strip(), re.I):
                vals = [num(x) for x in r[1:] if num(x) is not None]
                if len(vals) >= 2 and vals[0] > 0 and vals[1] > 0:
                    sc = scale or pick_scale(vals[0], ref)
                    return (vals[0] * sc, vals[1] * sc) if sc else (None, None)
    return None, None


def bs_date(per, ends):
    """Quarter-end date of the screen's balance-sheet period; uses the company's own period end when it maps to the same quarter."""
    if not per:
        return None
    y, qn = int(per[:4]), int(per[-1])
    cal = dt.date(y, 3 * qn, 31 if qn in (1, 4) else 30)
    for e in reversed(ends or []):
        d = dt.date.fromisoformat(e)
        if abs((d - cal).days) <= 45:
            return d
    return cal


# ------------------------------------------------------------------ one Point of View
def build(c, st, fl, prof, evs, news, today):
    fm = fye_month(prof)
    q = (st or {}).get("q") or {}
    a = (st or {}).get("a") or {}
    fq = (fl or {}).get("q") or {}
    fk = (fl or {}).get("k") or {}
    latest = fq if fq else fk
    S = (fq.get("sections") if fq else {}) or {}
    K = (fk.get("sections") if fk else {}) or {}
    ends = q.get("end") or []
    b = {}

    # period / source
    period, qlab, ylab = "", "the latest quarter", "the prior year"
    if ends:
        qn, fy = fiscal(ends[-1], fm)
        e = dt.date.fromisoformat(ends[-1])
        qlab = f"Q{qn} FY{fy:02d}"
        ylab = f"Q{qn} FY{(fy - 1) % 100:02d}"
        period = f"{qlab}, quarter ended {e.day} {MON[e.month - 1]} {e.year}"
    source = f"Form {latest.get('form', '10-Q' if fq else '10-K')} filed {ddate(latest['date'])}" if latest else "SEC XBRL data"

    def yoy(name):
        v = series(q, name) if ends else None
        if not v or len(v) < 5 or v[-1] is None or v[0] is None or not year_apart(ends[-1], ends[0]):
            return None, None
        return v[-1], v[0]

    aends = a.get("end") or []
    def fy(name):
        v = series(a, name) if aends else None
        if not v or len(v) < 2 or v[-1] is None or v[-2] is None:
            return None, None, None, None
        y1, y0 = (fiscal(aends[-1], fm)[1], fiscal(aends[-2], fm)[1])
        return v[-1], v[-2], f"FY{y1:02d}", f"FY{y0:02d}"

    # Top-line (with a sanity check: a quarter far above the last full year means bad XBRL)
    r1, r0 = yoy("Revenue")
    ya, yb, la, lb = fy("Revenue")
    bad = lambda x, y: x is None or y is None or x <= 0 or y <= 0 or (ya and ya > 0 and x > 1.5 * ya and x > 5e6)
    if bad(r1, r0) and fq:
        ref = (c.get("revenue_ttm") or 0) / 4 or None
        r1, r0 = table_revenue(fq, ref)
    if bad(r1, r0):
        r1 = r0 = None
    t = []
    if r1 is not None and r1 > 0 and r0 > 0:
        verb = "increased" if r1 >= r0 else "declined"
        t.append(f"Revenue {verb} to {m(r1)} in {qlab} from {m(r0)} in {ylab}, {chg(r1, r0)} YoY.")
        if r0 and abs(r1 / r0 - 1) > 1.5:
            t.append("A change this large usually reflects an acquisition, disposal or reverse merger; check the filing.")
    if ya is not None and ya > 0 and yb > 0:
        t.append(f"Full-year revenue was {m(ya)} in {la} vs {m(yb)} in {lb}, {chg(ya, yb)}.")
    b["Top-Line Performance"] = " ".join(t) or "Revenue is not tagged consistently in the company's XBRL data; see the filing tables."

    # Profitability
    t = []
    if r1 and r0 and r1 > 0 and r0 > 0 and yoy("Revenue")[0] == r1:
        gp1, gp0 = yoy("Gross profit")
        if gp1 is None:
            c1, c0 = yoy("Cost of revenue")
            if c1 is not None:
                gp1, gp0 = r1 - c1, r0 - c0
        if gp1 is not None:
            g1, g0 = gp1 / r1, gp0 / r0
            t.append(f"Gross margin was {pc(g1)} in {qlab} vs {pc(g0)} in {ylab} ({bps(g1, g0)}).")
        o1, o0 = yoy("Operating income")
        if o1 is not None:
            t.append(f"Operating {'income' if o1 >= 0 else 'loss'} was {m(o1)} vs {m(o0)}, an operating margin of {pc(o1 / r1)} vs {pc(o0 / r0)} ({bps(o1 / r1, o0 / r0)}).")
    else:
        o1, o0 = yoy("Operating income")
        if o1 is not None:
            t.append(f"Operating {'income' if o1 >= 0 else 'loss'} was {m(o1)} in {qlab} vs {m(o0)} in {ylab}.")
    i1, i0 = yoy("Interest expense")
    if i1 is not None and i0 and i0 > 0:
        t.append(f"Interest expense was {m(i1)} vs {m(i0)}, {chg(i1, i0)}.")
    n1, n0 = yoy("Net income")
    if n1 is not None:
        t.append(f"Net {'income' if n1 >= 0 else 'loss'} was {m(n1)} vs {m(n0)}.")
    b["Profitability"] = " ".join(t) or "Quarterly profit lines are not available in XBRL; see the filing."

    # Cash flows
    t = []
    oc1, oc0 = yoy("Operating cash flow")
    cx1, _ = yoy("Capital expenditure")
    f1, f0 = yoy("Free cash flow")
    if oc1 is not None:
        t.append(f"Operating cash flow was {m(oc1)} in {qlab} vs {m(oc0)} in {ylab}" + (f"; after capex of {m(cx1)}, free cash flow was {m(f1)} vs {m(f0)}." if f1 is not None and cx1 is not None else "."))
    ocv = series(q, "Operating cash flow") if ends else None
    if ocv and len(ocv) >= 3 and all(v is not None and v < 0 for v in ocv[-3:]):
        t.append(f"Operating cash flow has been negative for at least three straight quarters, about {m(sum(ocv[-3:]))} in total.")
    fa, fb, la, lb = fy("Free cash flow")
    if fa is not None:
        t.append(f"Free cash flow was {m(fa)} in {la} vs {m(fb)} in {lb}.")
    b["Cash Flows"] = " ".join(t) or "Cash flow lines are not available in XBRL; see the filing."

    # Liquidity and debt
    t = []
    cash = c.get("cash")
    e = bs_date(c.get("bs_period"), ends)
    if cash is not None and e:
        dp = c.get("debt_period")
        dnote = f" (the latest quarter that tags debt, Q{dp[-1]} {dp[:4]})" if dp and dp != c.get("bs_period") else ""
        t.append(f"Cash was {m(cash)} at {e.day} {MON[e.month - 1]} {e.year}" + (f" against total debt of {m(c['total_debt'])}{dnote}" if c.get("total_debt") else "") + ".")
        if c.get("debt_x"):
            t.append(f"That leaves out {m(c['debt_x'])} of floor-plan, vehicle, finance-arm or securitisation debt shown separately on the balance sheet.")
    if c.get("due_24m"):
        t.append(f"Debt maturities within 24 months per the latest 10-K schedule: {m(c['due_24m'])}.")
    if c.get("equity") is not None:
        t.append(f"Shareholders' equity was {m(c['equity'])}" + (" (negative)." if c["equity"] < 0 else "."))
    if c.get("net_leverage") is not None and 0 < c["net_leverage"] < 100:
        t.append(f"Net leverage is {c['net_leverage']:.1f}x trailing-twelve-month EBITDA.")
    if c.get("int_coverage") is not None:
        ic = c["int_coverage"]
        t.append("Trailing-twelve-month interest coverage is negative because of an operating loss." if ic < 0 else
                 f"Trailing-twelve-month interest coverage is {ic:.1f}x" + (", so operating profit over the last four quarters does not cover interest." if ic < 1 else "."))
        if c.get("int_note") and ic >= 0:
            t.append({"o": "One quarter of interest is estimated from the other three.", "t": "Two quarters of interest are estimated from the other two.", "c": "Interest here is cash interest paid in the last fiscal year.", "n": "Interest here is net of interest income."}.get(c["int_note"].split(": ")[1][0], ""))
    t += [f"The filing states: “{s}”" for s in first_sentence(S.get("liquidity") or K.get("liquidity"), r"\$[\d,.]+ ?(million|billion)?[^.]{0,160}(availab|undrawn|borrowing capacity|remaining capacity|liquidity)|(availab|undrawn|borrowing capacity|total liquidity)[^.]{0,160}\$[\d,.]+", 1)]
    b["Liquidity and Debt Position"] = " ".join(t) or "Not enough balance-sheet data in XBRL; see the filing."

    # Working capital
    t = []
    if c.get("current_ratio") is not None:
        t.append(f"The current ratio was {c['current_ratio']:.2f}x" + (", below 1.0x." if c["current_ratio"] < 1 else "."))
    days = [(k, c.get(k)) for k in ("dso", "dio", "dpo")]
    parts = [f"days {lbl} of about {v:.0f}" for (k, v), lbl in zip(days, ("receivable", "inventory", "payable")) if v is not None and 0 <= v < 1000]
    if c.get("ccc") is None or abs(c["ccc"]) > 1000:
        c = dict(c, ccc=None, ccc_change=None)
    elif c.get("ccc_change") is not None and abs(c["ccc_change"]) > 1000:
        c = dict(c, ccc_change=None)
    if parts:
        t.append(parts[0][0].upper() + ", ".join(parts)[1:] + (f" give a cash conversion cycle of about {c['ccc']:.0f} days" if c.get("ccc") is not None else "") +
                 (f", {abs(c['ccc_change']):.0f} days {'longer' if c['ccc_change'] > 0 else 'shorter'} than a year earlier." if c.get("ccc_change") is not None and abs(c["ccc_change"]) >= 1 else "."))
    b["Working Capital"] = " ".join(t) or "Working-capital lines are not available in XBRL."

    # Operational restructuring
    txt = " ".join(str(v) if isinstance(v, str) else " ".join(v) for v in list(S.values()) + list(K.values()) if v)
    rs = first_sentence(txt, RESTR.pattern, 1)
    ev_rsa = [e for e in evs if e["signal"] == "rsa"]
    t = [f"The filing describes: “{rs[0]}”"] if rs else []
    if ev_rsa:
        t.append(f"A restructuring support agreement appears in a filing dated {ddate(ev_rsa[0]['date'])}.")
    b["Operational Restructuring Plan"] = " ".join(t) or "None identified in the filing passages reviewed."

    # Going concern
    gq, gk = S.get("gc_flag"), K.get("gc_flag")
    ev_gc = [e for e in evs if e["signal"] == "going_concern"]
    if gq == "doubt" or gk == "doubt" or ev_gc:
        src = S.get("going_concern") or K.get("going_concern")
        s1 = first_sentence(src, r"substantial doubt", 1)
        where = "the latest 10-Q" if gq == "doubt" else ("the latest 10-K" if gk == "doubt" else f"a filing dated {ddate(ev_gc[0]['date'])}")
        t = [f"Substantial doubt about the going concern is disclosed in {where}."] + ([f"The filing states: “{s1[0]}”"] if s1 else [])
        if gq == "alleviated" or gk == "alleviated":
            t.append("Management says its plans alleviate the doubt.")
    elif gq == "alleviated" or gk == "alleviated":
        t = ["Conditions raising substantial doubt were disclosed, but management says its plans alleviate the doubt."]
    else:
        t = ["No substantial-doubt statement found in the latest 10-Q or 10-K."]
    if S.get("ctl_flag") == "not effective" or K.get("ctl_flag") == "not effective":
        t.append("Disclosure controls are reported not effective" + (", with a material weakness." if (S.get("weakness") or K.get("weakness")) else "."))
    b["Going Concern"] = " ".join(t)

    # Management change (headlines only)
    mg = [n for n in news if MGMT.search(n.get("title", ""))][:2]
    b["Management Change"] = " ".join(f"Headline ({ddate(n['date'])}): “{n['title'][:140]}”." for n in mg) if mg else "None identified in the filings or headlines reviewed."

    # Delayed filing
    lf = [e for e in evs if e["signal"] == "late_filing"]
    b["Delayed SEC Filing"] = (f"Flagged. A late-filing notice (NT 10-K/10-Q) was filed on {ddate(lf[0]['date'])}" +
                               (f"; the latest report followed on {ddate(latest['date'])}." if latest and latest["date"] >= lf[0]["date"] else ".")) if lf else "Not flagged."

    # Other key issues
    t = []
    seen = set()
    for sig in ("chapter11", "missed_interest", "acceleration", "forbearance", "covenant_breach", "covenant_waiver", "delisting", "rating_filing"):
        for e in evs:
            if e["signal"] == sig and sig not in seen:
                seen.add(sig)
                t.append(f"{EVENT_TXT[sig][0].upper() + EVENT_TXT[sig][1:]} in {'an' if (e.get('form') or 'filing')[:1] in '8AEIO' else 'a'} {e.get('form') or 'filing'} dated {ddate(e['date'])}.")
    df = (S.get("defaults") or "").strip()
    if df and not re.match(r"^(none|not applicable|n/a)\.?$", df, re.I):
        t.append(f"Part II, Item 3 (defaults on senior securities) of the 10-Q reports: “{df[:260]}”.")
    newex = [x for x in (latest.get("exhibits") or []) if x.get("new")] if latest else []
    if newex:
        t.append("New financing exhibits filed with the report: " + "; ".join(x["desc"][:110] for x in newex[:2]) + ".")
    neg = [n for n in news if n.get("negative")]
    if neg:
        t.append(f"{len(neg)} negative headline{'s' if len(neg) > 1 else ''} in the last 30 days, most recently “{neg[0]['title'][:120]}” ({ddate(neg[0]['date'])}).")
    b["Other Key Issues"] = " ".join(t[:5]) or "None identified."

    # summary
    sig = [e["signal"] for e in evs]
    hooks = [EVENT_TXT[s] for s in EVENT_ORDER if s in sig][:2]
    reasons = [r for r in (c.get("reasons") or "").split("; ") if r]
    metric = [r for r in reasons if not any(w in r for w in ("agreement", "filing", "notice", "news", "doubt", "breach", "waiver", "acceleration", "default", "downgrade"))][:2]
    lead = hooks + metric
    if c.get("tier_old") is not None:  # first-principles stage: the reasons are already sentences
        if reasons:
            summary = f"Classed {c['tier']}: " + reasons[0] + (", and " + reasons[1] if len(reasons) > 1 else "") + "."
        elif c.get("tier") == "Performing":
            summary = f"Classed Performing: {c.get('name') or 'the company'} passes every credit test, covering its interest at today's refinancing rates and its near-term debt from cash and cash flow."
        else:
            summary = f"Classed {c['tier']}."
    else:
        summary = f"{c['tier']} tier on {len(reasons)} signals" + (", led by " + ", ".join(lead[:-1]) + (" and " if len(lead) > 1 else "") + lead[-1] if lead else "") + "."

    heads = ["Top-Line Performance", "Profitability", "Cash Flows", "Liquidity and Debt Position", "Working Capital",
             "Operational Restructuring Plan", "Going Concern", "Management Change", "Delayed SEC Filing", "Other Key Issues"]
    return {"scope": "company", "key": str(c["cik"]), "label": c["ticker"], "as_of": today, "period": period, "source": source,
            "summary": summary, "why": summary, "auto": True, "bullets": [[h, b[h]] for h in heads]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="folder with companies/events/news/profiles/st_XX json")
    ap.add_argument("--filings", required=True, help="folder with fl_XXX.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--filings-extra", action="append", default=[], help="another folder with fl_ shards (repeatable)")
    ap.add_argument("--all", action="store_true", help="write a Point of View for every company, not only flagged ones")
    a = ap.parse_args()
    J = lambda n: json.load(open(os.path.join(a.data, n)))
    comp = [c for c in J("companies.json") if a.all or c.get("tier") in ("Severe", "High", "Defaulted", "Restructuring", "Distressed", "Stressed")]
    comp.sort(key=lambda c: (int(c["cik"]) % 160, int(c["cik"])))
    prof = J("profiles.json")
    evs, news = {}, {}
    for e in J("events.json"):
        evs.setdefault(e["cik"], []).append(e)
    for n in J("news.json"):
        news.setdefault(n["cik"], []).append(n)
    st = {}
    for f in glob.glob(os.path.join(a.data, "st_*.json")):
        st.update(json.load(open(f)))
    _flc = {}
    def flget(k):  # one shard at a time: the extracts for every company do not fit in memory at once
        i = int(k) % 160
        if i not in _flc:
            _flc.clear(); d = {}
            for root in [a.filings] + a.filings_extra:
                p = os.path.join(root, f"fl_{i:03d}.json")
                if os.path.exists(p):
                    d.update(json.load(open(p)))
            _flc[i] = d
        return _flc[i].get(k)
    today = dt.date.today().isoformat()
    shards, n, errs = {}, 0, 0
    for c in comp:
        k = str(c["cik"])
        try:
            p = build(c, st.get(k), flget(k), prof.get(k), sorted(evs.get(c["cik"], []), key=lambda e: e["date"], reverse=True),
                      sorted(news.get(c["cik"], []), key=lambda x: x.get("date") or "", reverse=True), today)
        except Exception as e:  # keep going
            errs += 1
            print("ERR", k, repr(e)[:160])
            continue
        shards.setdefault(int(k) % NSHARD, {})[k] = p
        n += 1
    for i in range(NSHARD):
        with open(os.path.join(a.out, f"pv_{i:02d}.json"), "w") as f:
            json.dump(shards.get(i, {}), f, separators=(",", ":"), ensure_ascii=False)
    print("written", n, "errors", errs)
    print("done")


if __name__ == "__main__":
    main()
