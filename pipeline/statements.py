"""
Financial statements for flagged companies (P&L, balance sheet, cash flow),
last 5 quarters and last 5 fiscal years, from SEC XBRL company facts.

Usage: python statements.py --email you@example.com --companies out/companies.json --out out
Writes out/profiles.json and out/st_00.json .. out/st_31.json, sharded by CIK % 32: {cik: {q: {...}, a: {...}}}
"""
import argparse, datetime as dt, json, os, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

SHARDS = 32
UA = None
SCALE = {1809616: .001}      # Universe Pharmaceuticals files dollars as if they were thousands
GAPS = {}
BOOK = {}      # debt_book.json: companies whose debt lines are read off their own balance sheet (see debt_book.py)

# (label, [concepts in priority order], kind) kind: flow | inst | eps
PL = [
    ("Revenue", ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax", "RegulatedAndUnregulatedOperatingRevenue", "SalesRevenueNet", "RevenuesNetOfInterestExpense", "Revenue", "RevenueFromContractsWithCustomers"], "flow"),
    ("Cost of revenue", ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices", "CostOfSales"], "flow"),
    ("Gross profit", ["GrossProfit"], "flow"),
    ("SG&A", ["SellingGeneralAndAdministrativeExpense", "GeneralAndAdministrativeExpense", "SellingGeneralAndAdministrativeExpense", "AdministrativeExpense"], "flow"),
    ("R&D", ["ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost", "ResearchAndDevelopmentExpense"], "flow"),
    ("Depreciation & amortisation", ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortisationExpense", "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss"], "flow"),
    ("Operating income", ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"], "flow"),
    ("Interest expense", ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense", "InterestExpenseOperating", "FinanceCosts", "InterestExpenseOnBorrowings"], "flow"),
    ("Pre-tax income", ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments", "ProfitLossBeforeTax"], "flow"),
    ("Income tax", ["IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"], "flow"),
    ("Net income", ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLossAttributableToOwnersOfParent"], "flow"),
    ("EPS (diluted)", ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic", "DilutedEarningsLossPerShare", "BasicEarningsLossPerShare"], "eps"),
]
BS = [
    ("Cash & equivalents", ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash", "CashAndDueFromBanks", "CashAndCashEquivalents"], "inst"),
    ("Receivables", ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent", "TradeAndOtherCurrentReceivables", "CurrentTradeReceivables"], "inst"),
    ("Inventory", ["InventoryNet", "Inventories"], "inst"),
    ("Total current assets", ["AssetsCurrent", "CurrentAssets"], "inst"),
    ("PP&E, net", ["PropertyPlantAndEquipmentNet", "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization", "PropertyPlantAndEquipment"], "inst"),
    ("Goodwill", ["Goodwill"], "inst"),
    ("Intangibles", ["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet", "IntangibleAssetsOtherThanGoodwill"], "inst"),
    ("Total assets", ["Assets"], "inst"),
    ("Accounts payable", ["AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent", "TradeAndOtherCurrentPayables"], "inst"),
    ("Short-term debt", ["LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings", "LongTermDebtAndCapitalLeaseObligationsCurrent", "CurrentBorrowings", "CurrentPortionOfLongtermBorrowings", "ShorttermBorrowings"], "inst"),
    ("Total current liabilities", ["LiabilitiesCurrent", "CurrentLiabilities"], "inst"),
    ("Long-term debt", ["LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations", "SeniorNotes", "ConvertibleNotesPayable", "LongTermLineOfCredit", "NoncurrentPortionOfNoncurrentBorrowings", "LongtermBorrowings", "NoncurrentBorrowings"], "inst"),
    ("Operating lease liabilities", ["OperatingLeaseLiabilityNoncurrent", "OperatingLeaseLiability", "NoncurrentLeaseLiabilities", "LeaseLiabilities"], "inst"),
    ("Total liabilities", ["Liabilities"], "inst"),
    ("Shareholders' equity", ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "EquityAttributableToOwnersOfParent", "Equity"], "inst"),
]
CF = [
    ("Net income", ["ProfitLoss", "NetIncomeLoss"], "flow"),
    ("Depreciation & amortisation", ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortisationExpense", "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss"], "flow"),
    ("Stock-based compensation", ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense", "AdjustmentsForSharebasedPayments"], "flow"),
    ("Operating cash flow", ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CashFlowsFromUsedInOperatingActivities"], "flow"),
    ("Capital expenditure", ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "PurchaseOfPropertyPlantAndEquipment"], "flow"),
    ("Acquisitions", ["PaymentsToAcquireBusinessesNetOfCashAcquired", "CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities"], "flow"),
    ("Investing cash flow", ["NetCashProvidedByUsedInInvestingActivities", "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations", "CashFlowsFromUsedInInvestingActivities"], "flow"),
    ("Debt issued", ["ProceedsFromIssuanceOfLongTermDebt", "ProceedsFromIssuanceOfDebt", "ProceedsFromIssuanceOfSeniorLongTermDebt", "ProceedsFromBorrowingsClassifiedAsFinancingActivities", "ProceedsFromNoncurrentBorrowings"], "flow"),
    ("Debt repaid", ["RepaymentsOfLongTermDebt", "RepaymentsOfDebt", "RepaymentsOfSeniorDebt", "RepaymentsOfBorrowingsClassifiedAsFinancingActivities", "RepaymentsOfNoncurrentBorrowings"], "flow"),
    ("Share buybacks", ["PaymentsForRepurchaseOfCommonStock", "PaymentsToAcquireOrRedeemEntitysShares"], "flow"),
    ("Dividends paid", ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "DividendsPaidClassifiedAsFinancingActivities", "DividendsPaid"], "flow"),
    ("Financing cash flow", ["NetCashProvidedByUsedInFinancingActivities", "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations", "CashFlowsFromUsedInFinancingActivities"], "flow"),
]


def fetch(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=60) as r:
                b = r.read()
            time.sleep(0.5)
            return json.loads(b)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 * (i + 1))
        except Exception:
            time.sleep(2 * (i + 1))
    return None


def d(s):
    return dt.date.fromisoformat(s)


def series(gaap, concept, kind):
    """Return (quarterly {end: val}, annual {end: val}) for one concept."""
    node = gaap.get(concept)
    if not node:
        return {}, {}
    unit = "USD/shares" if kind == "eps" else "USD"
    facts = node.get("units", {}).get(unit)
    if not facts:
        return {}, {}
    # keep latest-filed value per (start, end)
    best = {}
    for f in facts:
        if not str(f.get("form", "")).startswith(("10-K", "10-Q", "20-F", "40-F", "6-K", "8-K")):
            continue
        key = (f.get("start"), f["end"])
        if key not in best or f.get("filed", "") > best[key].get("filed", ""):
            best[key] = f
    q, a = {}, {}
    if kind == "inst":
        for (s, e), f in best.items():
            if s is None:
                q[e] = f["val"]
                if str(f.get("fp")) == "FY" or str(f.get("form", "")).startswith("10-K"):
                    a.setdefault(e, f["val"])
        return q, a
    by_start = {}
    for (s, e), f in best.items():
        if s is None:
            continue
        days = (d(e) - d(s)).days
        if 80 <= days <= 100:
            q[e] = f["val"]
        elif 350 <= days <= 380:
            a[e] = f["val"]
        by_start.setdefault(s, []).append((e, f["val"]))
    if kind == "flow":  # derive missing quarters from year-to-date differences
        for s, lst in by_start.items():
            lst.sort()
            for (e0, v0), (e1, v1) in zip(lst, lst[1:]):
                gap = (d(e1) - d(e0)).days
                if 80 <= gap <= 100 and e1 not in q:
                    q[e1] = v1 - v0
    return q, a


def build(cik):
    j = fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
    if not j:
        return cik, None
    gaap = {**j.get("facts", {}).get("ifrs-full", {}), **j.get("facts", {}).get("us-gaap", {})}  # IFRS filers (20-F, 40-F) reporting in US dollars
    for c, x in GAPS.get(str(int(cik)), {}).items():      # quarters the summary data leaves out (gap_facts.json, see gaps.py)
        gaap[c] = {"units": {**gaap.get(c, {}).get("units", {}), "USD": gaap.get(c, {}).get("units", {}).get("USD", []) + x}}
    out = {"q": {}, "a": {}}
    tables = {"pl": PL, "bs": BS, "cf": CF}
    raw = {}
    for t, items in tables.items():
        for label, concepts, kind in items:
            qm, am = {}, {}
            for c in concepts:  # first concept wins per period
                q1, a1 = series(gaap, c, kind)
                for m, x in ((qm, q1), (am, a1)):
                    for k, v in x.items():
                        if k not in m or (label == "Revenue" and v and not m[k]):      # a zero under one revenue label gives way to a figure under another
                            m[k] = v
            raw[(t, label)] = (qm, am)

    k = SCALE.get(int(cik))
    if k:
        raw = {n: tuple({e: v * k for e, v in m.items()} for m in x) for n, x in raw.items()}
    b = BOOK.get(str(int(cik)))
    if b and b.get("w") and b.get("h"):      # the label-based figure is wrong here: use the sheet's own lines, or nothing
        st = {e: v[0] for e, v in b["h"].items() if v[0] or b.get("k")}
        lt = {e: v[1] for e, v in b["h"].items()}
        raw[("bs", "Short-term debt")], raw[("bs", "Long-term debt")] = (st, st), (lt, lt)

    def pick_periods(which, anchors, n, min_gap):
        ends = set()
        for key in anchors:
            ends |= set(raw[key][0 if which == "q" else 1].keys())
        ends = sorted(ends, reverse=True)
        chosen = []
        for e in ends:
            if all(abs((d(e) - d(c)).days) > min_gap for c in chosen):
                chosen.append(e)
            if len(chosen) == n:
                break
        return sorted(chosen)

    anchors_q = [("pl", "Revenue"), ("pl", "Net income"), ("bs", "Total assets"), ("cf", "Operating cash flow")]
    qe = pick_periods("q", anchors_q, 5, 45)
    ae = pick_periods("a", [("pl", "Net income"), ("pl", "Revenue"), ("cf", "Operating cash flow")], 5, 200)
    if not qe and not ae:
        return cik, None

    def near(m, e, tol):
        if e in m:
            return m[e]
        for k, v in m.items():
            if abs((d(k) - d(e)).days) <= tol:
                return v
        return None

    for which, ends, idx in (("q", qe, 0), ("a", ae, 1)):
        block = {"end": ends}
        for t, items in tables.items():
            rows = []
            for label, _c, kind in items:
                m = raw[(t, label)][idx] if kind != "inst" else raw[(t, label)][0]
                vals = [near(m, e, 7) for e in ends]
                if any(v is not None for v in vals):
                    rows.append([label, vals])
            if t == "cf":
                ocf = dict(rows).get("Operating cash flow")
                capex = dict(rows).get("Capital expenditure")
                if ocf:
                    rows.append(["Free cash flow", [None if o is None else o - (c or 0) for o, c in zip(ocf, capex or [None] * len(ocf))]])
            block[t] = rows
        out[which] = block
    return cik, out


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def profile(cik):
    j = fetch(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
    if not j:
        return cik, None
    biz = (j.get("addresses") or {}).get("business") or {}
    fye = j.get("fiscalYearEnd") or ""
    rec = (j.get("filings") or {}).get("recent") or {}
    latest = {}
    for form, acc, doc, date in zip(rec.get("form", []), rec.get("accessionNumber", []),
                                    rec.get("primaryDocument", []), rec.get("filingDate", [])):
        key = "10-K" if form in ("10-K", "20-F", "40-F") else form
        if key in ("10-K", "10-Q", "8-K") and key not in latest:
            latest[key] = {"date": date, "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"}
        if len(latest) == 3:
            break
    former = [f.get("name") for f in (j.get("formerNames") or [])][:2]
    return cik, {
        "industry": j.get("sicDescription"), "category": j.get("category"),
        "inc": j.get("stateOfIncorporationDescription") or j.get("stateOfIncorporation"),
        "city": (biz.get("city") or "").title(), "state": biz.get("stateOrCountryDescription") or biz.get("stateOrCountry"),
        "fye": (MONTHS[int(fye[:2]) - 1] + " " + str(int(fye[2:]))) if len(fye) == 4 and fye[:2].isdigit() and 1 <= int(fye[:2]) <= 12 else None,
        "website": j.get("website") or None, "former": former, "latest": latest,
    }


def profiles(ciks, out_dir):
    res = {}
    with ThreadPoolExecutor(5) as ex:
        for cik, p in ex.map(profile, ciks):
            if p:
                res[str(cik)] = p
    with open(os.path.join(out_dir, "profiles.json"), "w") as f:
        json.dump(res, f, separators=(",", ":"))
    print("profiles", len(res), flush=True)


def main():
    global UA, BOOK, GAPS
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--debt-book", default=None, help="debt_book.json written by build_data.py")
    ap.add_argument("--gap-facts", default=None, help="gap_facts.json written by build_data.py")
    ap.add_argument("--companies", default="out/companies.json")
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-score", type=float, default=4)
    ap.add_argument("--profiles-only", action="store_true")
    ap.add_argument("--ciks", default="", help="file with one CIK per line: only these companies, merged into the existing shards and profiles")
    a = ap.parse_args()
    UA = f"DistressMonitor {a.email}"
    if a.debt_book and os.path.exists(a.debt_book):
        BOOK = json.load(open(a.debt_book))["co"]
    if a.gap_facts and os.path.exists(a.gap_facts):
        GAPS = json.load(open(a.gap_facts))
    comps = json.load(open(a.companies))
    ciks = [c["cik"] for c in comps if (c.get("score") or 0) >= a.min_score]
    only = None
    if a.ciks:
        only = {int(x) for x in open(a.ciks).read().split() if x.strip().isdigit()}
        ciks = [c for c in ciks if int(c) in only]
    print(len(ciks), "companies", flush=True)
    if only is None:
        profiles(ciks, a.out)
    if a.profiles_only:
        return
    shards = [dict() for _ in range(SHARDS)]
    if only is not None:  # merge into what is already there
        for i in range(SHARDS):
            p = os.path.join(a.out, f"st_{i:02d}.json")
            if os.path.exists(p):
                shards[i] = json.load(open(p))
    done = 0
    with ThreadPoolExecutor(5) as ex:
        for cik, res in ex.map(build, ciks):
            done += 1
            if res:
                shards[int(cik) % SHARDS][str(cik)] = res
            if done % 200 == 0:
                print(done, flush=True)
    for i, s in enumerate(shards):
        with open(os.path.join(a.out, f"st_{i:02d}.json"), "w") as f:
            json.dump(s, f, separators=(",", ":"))
    print("done", sum(len(s) for s in shards), "companies with statements", flush=True)


if __name__ == "__main__":
    main()
