"""
US Distress Monitor - 10-Q / 10-K extraction.

For each company, downloads its latest 10-Q and 10-K (primary HTML document), splits it into
Items, pulls the distress-relevant passages and every data table, and writes compact JSON,
grouped into 160 files: <out>/fl_<cik mod 160>.json  ->  {cik: {"q": filing, "k": filing}}

Usage:
  python filings.py --email you@x.com --profiles app/profiles.json --companies app/companies.json --out app
        [--since-days 8]   only companies whose latest 10-Q/10-K was filed in the last N days
        [--ciks 1811210,...]
"""
import argparse, datetime as dt, json, os, re, sys, time, threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import lxml.html

UA = None
NSHARD = 160  # output files fl_000..fl_159.json; a company lives in fl_<cik mod 160>
_lock = threading.Lock()
_last = [0.0]


def fetch(url, tries=4):
    for i in range(tries):
        with _lock:  # global pacing: SEC asks for < 10 requests per second
            wait = _last[0] + 0.15 - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(3 * (i + 1))
        except Exception:
            time.sleep(3 * (i + 1))
    return None


# ------------------------------------------------------------------ document walk
WS = re.compile(r"\s+")
NUM = re.compile(r"^\(?-?\$?\s*[\d,]+(\.\d+)?\s*\)?%?$")
DASH = {"—", "–", "-", "—%"}
BLOCK = {"div", "p", "table", "li", "h1", "h2", "h3", "h4", "h5", "h6", "center", "ul", "ol", "section", "blockquote"}


def cut(txt, cap):
    return txt if len(txt) <= cap else txt[:cap].rsplit(" ", 1)[0] + " …"


def clean(t):
    return WS.sub(" ", (t or "").replace("\xa0", " ").replace("​", "")).strip()


def hidden(el):
    st = (el.get("style") or "").replace(" ", "").lower()
    return "display:none" in st


def blocks(root):
    """Yield ('p', text) for leaf text blocks and ('t', element) for tables, in document order."""
    out = []

    def walk(el):
        for ch in el:
            tag = ch.tag if isinstance(ch.tag, str) else ""
            tag = tag.split("}")[-1].lower()
            if not tag or tag in ("script", "style", "head", "title"):
                continue
            if tag == "header" or tag.endswith("header") and tag.startswith("ix"):
                continue
            if hidden(ch):
                continue
            if tag == "table":
                out.append(("t", ch))
                continue
            has_block = any(isinstance(g.tag, str) and g.tag.split("}")[-1].lower() in BLOCK for g in ch.iterdescendants())
            if tag in BLOCK and not has_block:
                t = clean(ch.text_content())
                if t:
                    out.append(("p", t))
            else:
                walk(ch)
    body = root.find(".//body")
    walk(body if body is not None else root)
    # merge consecutive fragments that are clearly one sentence split across divs
    merged = []
    for kind, v in out:
        if kind == "p" and merged and merged[-1][0] == "p" and len(merged[-1][1]) < 400 \
                and not re.search(r"[.:;)]$", merged[-1][1]) and (v[:1].islower() or merged[-1][1] in ("Not", "None", "No")):
            merged[-1] = ("p", merged[-1][1] + " " + v)
        else:
            merged.append((kind, v))
    return merged


# ------------------------------------------------------------------ tables (same logic as extract_tables.py)
def isnum(t):
    return bool(t) and (NUM.match(t.replace(" ", "")) is not None or t.strip() in DASH)


def grid(tbl):
    raw = []
    for tr in tbl.iter("tr"):
        col, cells = 0, []
        for td in tr:
            if not isinstance(td.tag, str) or td.tag.lower() not in ("td", "th"):
                continue
            try:
                span = int(td.get("colspan", 1) or 1)
            except ValueError:
                span = 1
            span = max(1, min(span, 40))
            cells.append((col, col + span - 1, clean(td.text_content())))
            col += span
        raw.append(cells)
    w = max((c[-1][1] + 1 for c in raw if c), default=0)
    if w == 0 or w > 120:
        return []
    numcols = {b for cells in raw for a, b, t in cells if isnum(t) and a > 0}
    rows = []
    for cells in raw:
        r = [""] * w
        for a, b, t in cells:
            if not t:
                continue
            if isnum(t) and a > 0:
                pos = b
            else:
                inside = [c for c in range(a, b + 1) if c in numcols]
                pos = inside[0] if inside and a > 0 else a
            r[pos] = (r[pos] + " " + t).strip() if r[pos] else t
        rows.append(r)
    for r in rows:
        for j, c in enumerate(r):
            if c == "$":
                r[j] = ""
            elif c in (")", "%", ")%") and j > 0:
                k = j - 1
                while k > 0 and r[k] == "":
                    k -= 1
                r[k] = r[k] + c
                r[j] = ""
    datacols = {j for r in rows for j in range(1, w) if r[j] and isnum(r[j])}
    for r in rows:
        if any(isnum(c) for c in r[1:] if c):
            continue
        for j in range(1, w):
            if r[j] and j not in datacols and datacols:
                left = [c for c in datacols if c < j and not r[c]]
                right = [c for c in datacols if c > j and not r[c]]
                tgt = max(left) if left and (not right or j - max(left) <= min(right) - j) else (min(right) if right else None)
                if tgt is not None:
                    r[tgt], r[j] = r[j], ""
    keep = [j for j in range(w) if any(r[j] for r in rows)]
    rows = [[r[j] for j in keep] for r in rows]
    rows = [r for r in rows if any(r)]
    changed = True
    while changed and rows:
        changed = False
        n = len(rows[0])
        for j in range(1, n - 1):
            if all(not (r[j] and r[j + 1]) for r in rows):
                for r in rows:
                    r[j] = r[j] or r[j + 1]
                    del r[j + 1]
                changed = True
                break
    return rows


# ------------------------------------------------------------------ sections and passages
ITEM = re.compile(r"^(?:PART\s+(I{1,3}|IV)\b[\s.,:—–-]*)?ITEM\s*(\d{1,2}[A-C]?)\s*[.:—–-]?\s*(.{0,140})$", re.I)
PART = re.compile(r"^PART\s+(I{1,3}|IV)\b(?!.*\d{1,3}\s*$)", re.I)
NOTE_H = re.compile(r"^(?:Note\s+\d{1,2}|NOTE\s+\d{1,2}|\d{1,2}\.)\s*[.:—–-]?\s*[A-Z(]", re.S)
UNIT = re.compile(r"^\((?:in |unaudited|dollars|amounts)", re.I)


def split(bl):
    """Attach each block to (part, item) and the latest note heading. Returns annotated list and item spans."""
    part, item, note = "", "", ""
    ann = []
    for kind, v in bl:
        if kind == "p" and len(v) < 200:
            m = ITEM.match(v)
            pm = PART.match(v)
            if m:
                if m.group(1):
                    part = m.group(1).upper()
                item = m.group(2).upper()
                note = ""
            elif pm and len(v) < 120:
                part = pm.group(1).upper()
                item, note = "", ""
            elif NOTE_H.match(v) and len(v) < 150 and not v.endswith("."):
                note = v
        ann.append((kind, v, part, item, note))
    return ann


def section_text(ann, part, item, cap):
    """Text of the occurrence of an Item with the most body text (skips the table of contents)."""
    runs, cur = [], None
    for kind, v, p, it, _ in ann:
        key = (p if part else "", it)
        want = (part if part else "", item)
        if key == want:
            if cur is None:
                cur = []
                runs.append(cur)
            if kind == "p":
                cur.append(v)
        else:
            cur = None
    if not runs:
        return ""
    best = max(runs, key=lambda r: sum(len(x) for x in r))
    txt = "\n\n".join(best[1:] if len(best) > 1 else best)
    return cut(txt, cap)


def paras(ann, pat, n, minlen=120, maxlen=1500, where=None):
    out, seen = [], set()
    for kind, v, p, it, note in ann:
        if kind != "p" or len(v) < minlen:
            continue
        if where and not where(p, it, note):
            continue
        if pat.search(v):
            k = v[:120]
            if k in seen:
                continue
            seen.add(k)
            out.append(v if len(v) <= maxlen else v[:maxlen].rsplit(" ", 1)[0] + " …")
            if len(out) >= n:
                break
    return out


def after_heading(ann, head, n_chars, where=None):
    """Paragraphs that follow a short heading matching `head` (best occurrence)."""
    best = []
    for i, (kind, v, p, it, note) in enumerate(ann):
        if kind == "p" and len(v) < 120 and head.search(v) and (where is None or where(p, it, note)):
            got, size = [], 0
            for kind2, v2, *_ in ann[i + 1:]:
                if kind2 != "p":
                    continue
                if len(v2) < 90 and not v2.endswith(".") and got:
                    if size > 400:
                        break
                    continue
                got.append(v2)
                size += len(v2)
                if size >= n_chars:
                    break
            if sum(map(len, got)) > sum(map(len, best)):
                best = got
    txt = "\n\n".join(best)
    return cut(txt, n_chars) if txt else ""


GC = re.compile(r"going concern", re.I)
GC2 = re.compile(r"substantial doubt|raise[sd]? doubt|alleviat", re.I)
COV = re.compile(r"financial covenant|covenants? (?:under|in|contained)|in compliance with|not in compliance|"
                 r"event of default|forbearance|waiver|cross-default|minimum liquidity|leverage ratio|"
                 r"fixed charge coverage|springing", re.I)
DEBT = re.compile(r"credit (?:agreement|facility)|term loan|revolving|senior (?:secured |unsecured )?notes|"
                  r"convertible (?:senior )?notes|indenture|maturit", re.I)
MW = re.compile(r"(?:identified|disclosed|existence of|previously reported|remediat\w*|constitutes?|represents?|resulted in)[^.]{0,120}material weakness|"
                r"material weakness(?:es)? (?:existed|exists|was identified|were identified|has been|have been|remains?|that (?:existed|was|were|we))", re.I)
MW_BOILER = re.compile(r"risk that a material weakness exists|define[sd]? (?:a )?material weakness|critical audit matter|A material weakness is a deficiency|we conducted our audit|"
                       r"if we (?:identify|fail)|may (?:identify|not be able)|could result in", re.I)
GC_BOILER = re.compile(r"^In accordance with ASU|evaluates? whether (?:there are )?conditions", re.I)
EFFECTIVE = re.compile(r"(?:were|was|are|is) (?:not )?effective", re.I)
SUBSEQ = re.compile(r"^(?:Note\s+\d+\s*[.:—–-]?\s*|\d{1,2}\.\s*)?Subsequent Events?\b", re.I)
LIQ = re.compile(r"^(?:[A-H0-9]{1,2}\.\s*(?:[A-H]\.\s*)?)?Liquidity and Capital Resources\b", re.I)
EXH_KEY = re.compile(r"credit|loan|indenture|amendment|waiver|forbearance|restructuring|support agreement|"
                     r"security agreement|guarant|note purchase|exchange agreement|intercreditor|"
                     r"supplemental|warrant|financing|merger|purchase agreement", re.I)
EXH_NO = re.compile(r"^\d{1,3}(?:\.\d{1,3}){0,2}\*?\+?#?$")
NONE_ = re.compile(r"^(?:none|not applicable|n/a)\.?$", re.I)


DEBT_NOTE = re.compile(r"\b(DEBT|BORROWINGS?|NOTES PAYABLE|CREDIT (?:FACILIT|AGREEMENT)|FINANCING ARRANGEMENTS|LONG-TERM OBLIGATIONS)", re.I)


def note_text(ann, head, cap, where=None):
    """Opening paragraphs of the note whose heading matches `head` (e.g. the Debt note)."""
    best, cur, curnote = [], None, None
    for kind, v, p, it, note in ann:
        if where and not where(p, it, note):
            continue
        if note and head.search(note):
            if note != curnote:
                cur, curnote = [], note
            if kind == "p" and v != note:
                cur.append(v)
                if sum(map(len, cur)) > sum(map(len, best)):
                    best = cur
        else:
            curnote = None
    txt = "\n\n".join(best)
    return cut(txt, cap) if txt else ""


ACC = [""]


def exhibits(root_tables):
    rows = []
    for tbl in root_tables:
        for tr in tbl.iter("tr"):
            cells = [td for td in tr if isinstance(td.tag, str) and td.tag.lower() in ("td", "th")]
            txt = [clean(c.text_content()) for c in cells]
            txt = [t for t in txt if t]
            if len(txt) < 2 or not EXH_NO.match(txt[0]):
                continue
            desc = max(txt[1:], key=len)
            if len(desc) < 15 or not EXH_KEY.search(desc) or not re.match(r"^(2|4|10|99)\.", txt[0] + "."):
                continue
            if re.search(r"^Certification|Inline XBRL|Cover Page|Specimen|Form of (?:Stock|Restricted|Option|Performance)", desc, re.I):
                continue
            link = None
            for a in tr.iter("a"):
                h = a.get("href")
                if h:
                    link = h
                    break
            rows.append({"no": txt[0].rstrip("*+#"), "desc": desc[:300], "url": link,
                         "new": bool(link) and (not link.startswith("http") or (ACC[0] and ACC[0] in link))})
    seen, out = set(), []
    rows.sort(key=lambda r: 0 if r.get("new") else 1)
    for r in rows:
        if r["no"] in seen:
            continue
        seen.add(r["no"])
        out.append(r)
    return out[:30]


def extract(html_bytes, form, url):
    root = lxml.html.fromstring(html_bytes)
    bl = blocks(root)
    ann = split(bl)
    is_q = form == "10-Q"
    base = url.rsplit("/", 1)[0] + "/"
    ACC[0] = url.rsplit("/", 2)[-2]
    head = " ".join(v for k, v in bl[:60] if k == "p")[:6000].upper()
    real_form = "20-F" if "FORM 20-F" in head else "40-F" if "FORM 40-F" in head else form

    # tables
    tables, exh_tables = [], []
    tcount = 0
    for i, (kind, v, p, it, note) in enumerate(ann):
        if kind != "t":
            continue
        try:
            g = grid(v)
        except Exception:
            g = []
        nums = sum(1 for r in g for c in r[1:] if isnum(c))
        is_exh = any(EXH_NO.match(clean(td.text_content())) for td in v.iter("td") if True) and "xhibit" in clean(v.text_content())[:400].lower()
        if is_exh or (it in ("6",) and is_q) or (it in ("15",) and not is_q):
            exh_tables.append(v)
        if len(g) < 2 or nums < 2:
            continue
        # financial statement notes filed under Item 15 (Oracle and others) are kept; exhibit lists are not
        if (is_q and p == "II" and it == "6") or (not is_q and it == "15" and (is_exh or not note)) or not it:
            continue
        title, unit = "", ""
        for kind2, v2, *_ in reversed(ann[max(0, i - 8):i]):
            if kind2 != "p":
                continue
            if UNIT.match(v2) and len(v2) < 160:
                unit = unit or v2
                continue
            if len(v2) <= 300 and not isnum(v2):
                title = v2
                break
        if unit and len(title) < 140:
            title = f"{title} {unit}".strip()
        if re.search(r"\bINDEX\b|TABLE OF CONTENTS", title, re.I) and len(title) < 60:
            continue
        sec = f"Part {p}, Item {it}" if p and it else (f"Item {it}" if it else "")
        tables.append({"t": title[:200], "s": sec, "n": note[:100], "r": [r[:12] for r in g[:80]]})
        tcount += 1
        if tcount >= 250:
            break

    # sections
    S = {}
    if is_q:
        S["risk"] = section_text(ann, "II", "1A", 2500)
        S["legal"] = section_text(ann, "II", "1", 1500)
        S["defaults"] = section_text(ann, "II", "3", 800)
        S["equity"] = section_text(ann, "II", "2", 1200)
        S["other"] = section_text(ann, "II", "5", 1500)
        S["controls"] = section_text(ann, "I", "4", 1500)
        S["market"] = section_text(ann, "I", "3", 1200)
        mdna = lambda p, it, n: it == "2" and p != "II"
    else:
        S["business"] = section_text(ann, "", "1", 2000)
        S["legal"] = section_text(ann, "", "3", 1500)
        S["controls"] = section_text(ann, "", "9A", 1500)
        S["market"] = section_text(ann, "", "7A", 1200)
        S["equity"] = section_text(ann, "", "5", 1200)
        mdna = lambda p, it, n: it == "7"
    S["liquidity"] = after_heading(ann, LIQ, 3500, where=mdna) or after_heading(ann, LIQ, 3500)
    not_risk = lambda p, it, n: it != "1A"
    fin = (lambda p, it, n: p != "II" and it in ("1", "2")) if is_q else (lambda p, it, n: it in ("7", "8"))
    gc = paras(ann, GC, 4, minlen=80, where=not_risk)
    S["going_concern"] = [x for x in gc if GC2.search(x) and not GC_BOILER.search(x)][:3]
    gtxt = " ".join(S["going_concern"])
    if re.search(r"(?:raises?|is|exists?|there is) substantial doubt|explanatory paragraph", gtxt, re.I):
        S["gc_flag"] = "alleviated" if re.search(r"alleviat|no longer|not (?:raise|exist)", gtxt, re.I) and not re.search(r"not (?:been )?alleviat", gtxt, re.I) else "doubt"
    S["covenants"] = paras(ann, COV, 6, minlen=160, where=fin)
    S["debt"] = note_text(ann, DEBT_NOTE, 4500, where=fin)
    S["weakness"] = [x for x in paras(ann, MW, 6, where=not_risk) if not MW_BOILER.search(x)][:3]
    S["subsequent"] = after_heading(ann, SUBSEQ, 2000)
    S["controls_verdict"] = ""
    vre = re.compile(r"[^.]*disclosure controls and procedures[^.]{0,200}?(?:were|was|are|is) (?:not )?effective[^.]*\.", re.I)
    for src in [S.get("controls") or ""] + [v for kind, v, p, it, n in ann if kind == "p" and it != "1A" and "effective" in v]:
        m = vre.search(src)
        if m:
            S["controls_verdict"] = clean(m.group(0))[:400]
            S["ctl_flag"] = "not effective" if re.search(r"not effective|ineffective", S["controls_verdict"], re.I) else "effective"
            break
    ex = exhibits(exh_tables)
    for e in ex:
        if e["url"] and not e["url"].startswith("http"):
            e["url"] = base + e["url"].lstrip("./")
    S = {k: v for k, v in S.items() if v}
    return {"sections": S, "exhibits": ex, "tables": tables, "form": real_form}


def one(item):
    cik, prof = item
    res = {}
    for key, form in (("q", "10-Q"), ("k", "10-K")):
        f = (prof.get("latest") or {}).get(form)
        if not f:
            continue
        b = fetch(f["url"])
        if not b:
            continue
        try:
            x = extract(b, form, f["url"])
        except Exception as e:  # keep going on odd documents
            print("ERR", cik, form, repr(e)[:120], flush=True)
            continue
        x.update({"date": f["date"], "url": f["url"]})
        res[key] = x
    return cik, res


def main():
    global UA
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--profiles", required=True)
    ap.add_argument("--companies", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--since-days", type=int, default=0)
    ap.add_argument("--ciks", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--all", action="store_true", help="every company with a profile, not only flagged ones")
    ap.add_argument("--ciks-file", default="", help="file with one CIK per line: only these companies, merged into the extracts already there")
    ap.add_argument("--shards", default="", help="only companies whose cik mod 160 falls in this range, e.g. 0-39; only those fl_ files are written (keeps memory down)")
    ap.add_argument("--rest-out", default="", help="with --all: write companies that are not flagged here instead of --out")
    a = ap.parse_args()
    UA = f"US Distress Monitor research {a.email}"
    prof = json.load(open(a.profiles))
    comp = json.load(open(a.companies))
    flagged = {str(r["cik"]) for r in comp if r.get("tier") in ("Severe", "High", "Defaulted", "Restructuring", "Distressed", "Stressed")}
    todo = {c: p for c, p in prof.items() if a.all or c in flagged}
    if a.ciks:
        want = set(a.ciks.split(","))
        todo = {c: p for c, p in prof.items() if c in want}
    if a.since_days:
        cut = (dt.date.today() - dt.timedelta(days=a.since_days)).isoformat()
        todo = {c: p for c, p in todo.items()
                if any((p.get("latest") or {}).get(f, {}).get("date", "") >= cut for f in ("10-Q", "10-K"))}
    if a.ciks_file:
        keep = {x.strip() for x in open(a.ciks_file).read().split()}
        todo = {c: p for c, p in todo.items() if str(c) in keep}
    rng = range(NSHARD)
    if a.shards:
        lo, hi = (int(x) for x in a.shards.split("-")); rng = range(lo, hi + 1)
        todo = {c: p for c, p in todo.items() if int(c) % NSHARD in rng}
    print("companies", len(todo), flush=True)
    shards, done, t0 = {}, 0, time.time()
    with ThreadPoolExecutor(a.workers) as ex:
        for cik, res in ex.map(one, todo.items()):
            done += 1
            if res:
                shards.setdefault(int(cik) % NSHARD, {})[cik] = res
            if done % 25 == 0:
                print(f"{done}/{len(todo)} {time.time() - t0:.0f}s", flush=True)
    n = 0
    outs = [(a.out, lambda c: True)]
    if a.rest_out:
        os.makedirs(a.rest_out, exist_ok=True)
        outs = [(a.out, lambda c: c in flagged), (a.rest_out, lambda c: c not in flagged)]
    for root, keep in outs:
        for k in rng:
            part = {c: v for c, v in shards.get(k, {}).items() if keep(c)}
            fp = os.path.join(root, f"fl_{k:03d}.json")
            if (a.ciks or a.ciks_file) and os.path.exists(fp):  # targeted run: merge into the extracts already there
                old = json.load(open(fp)); old.update(part); part = old
            with open(fp, "w") as f:
                json.dump(part, f, separators=(",", ":"), ensure_ascii=False)
            n += len(part)
    print("written", n, "companies in", NSHARD, "files", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
