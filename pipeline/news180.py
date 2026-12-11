"""Six months of Google News headlines for every company in the screen.

Writes nw_00.json .. nw_31.json (shard = cik mod 32). Each shard maps a CIK to a list of
[date, title, source, url, negative, rating], newest first, at most 20 headlines in each of
the windows 0-30, 31-90 and 91-180 days (negative headlines are kept first when a window
is full). Also writes nw_meta.json with the run date and counts.

usage: python news180.py --companies companies.json --out DIR [--threads 4] [--days 180]
"""
import argparse, concurrent.futures as cf, datetime as dt, html, json, os, re, threading, time
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET

NEG = re.compile(r"downgrad|default|bankrupt|chapter 11|restructur|layoff|lay off|job cuts|covenant|going concern|"
                 r"delist|lawsuit|sued|probe|investigation|subpoena|plunge|tumble|slump|sinks|warns|"
                 r"missed payment|forbearance|distress|liquidity|refinanc|debt load|junk|default risk|"
                 r"cuts guidance|lowers guidance|profit warning|impairment|write-?down|creditors|lenders|"
                 r"short seller|fraud|recall|strike|closes stores|store closures|cash burn", re.I)
RATING = re.compile(r"downgrad|cut to|lower(s|ed) .{0,30}rating|rating .{0,20}(cut|lowered)|junk|"
                    r"\bCCC|\bCaa|negative outlook|creditwatch negative|review for downgrade", re.I)
SUFFIX = re.compile(r"[,\.]?\s+(inc|corp|corporation|co|company|ltd|plc|llc|lp|holdings?|group|n\.?v|s\.?a|"
                    r"incorporated|limited|/de/|/md/|/new/|/co/|/ma/)\b\.?", re.I)
WINDOWS = ((0, 30), (31, 90), (91, 180))
PER_WINDOW = 20


def clean_name(n):
    n = re.sub(r"/[A-Z]{2,}/?", "", n)
    prev = None
    while prev != n:
        prev = n
        n = SUFFIX.sub("", n).strip(" ,.")
    return n.title() if n.isupper() else n


def get(url, tries=3, pause=0.4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal feed reader)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                b = r.read()
            time.sleep(pause)
            return b
        except Exception as e:
            code = getattr(e, "code", None)
            time.sleep(pause * (6 if code == 429 else 2) * (k + 1))
    return None


def news_for(name, ticker, days, today):
    q = f'"{clean_name(name)}" ({ticker} OR stock OR shares OR debt OR bonds OR lenders) when:{days}d'
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    b = get(url)
    if not b:
        return None
    try:
        root = ET.fromstring(b)
    except ET.ParseError:
        return None
    seen, items = set(), []
    for it in root.iter("item"):
        title = html.unescape(it.findtext("title") or "")
        src = it.find("source")
        source = src.text if src is not None else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        try:
            d = dt.datetime.strptime(it.findtext("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").date()
        except Exception:
            continue
        age = (today - d).days
        if age < 0 or age > days or title.lower() in seen:
            continue
        seen.add(title.lower())
        items.append([d.isoformat(), title, source, it.findtext("link"), bool(NEG.search(title)), bool(RATING.search(title)), age])
    keep = []
    for lo, hi in WINDOWS:
        w = [x for x in items if lo <= x[6] <= hi]
        w = sorted(w, key=lambda x: (x[4], x[0]), reverse=True)[:PER_WINDOW]
        keep += w
    keep.sort(key=lambda x: x[0], reverse=True)
    return [x[:6] for x in keep]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--companies", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    cos = json.load(open(a.companies))
    cos.sort(key=lambda r: ({"Defaulted": 0, "Restructuring": 0, "Distressed": 0, "Severe": 0, "Stressed": 1, "High": 1, "Funding: critical": 1, "Watch": 2}.get(r.get("tier"), 3), -(r.get("total_debt") or 0)))
    if a.limit:
        cos = cos[: a.limit]
    today = dt.datetime.now(dt.timezone.utc).date()
    os.makedirs(a.out, exist_ok=True)
    shards = {i: {} for i in range(32)}
    lock, done, failed, n_items = threading.Lock(), [0], [0], [0]

    def work(r):
        res = news_for(r["name"], r["ticker"], a.days, today)
        with lock:
            done[0] += 1
            if res is None:
                failed[0] += 1
            elif res:
                shards[int(r["cik"]) % 32][str(r["cik"])] = res
                n_items[0] += len(res)
            if done[0] % 250 == 0:
                print(f"  {done[0]}/{len(cos)} companies, {failed[0]} failed, {n_items[0]} headlines", flush=True)

    with cf.ThreadPoolExecutor(a.threads) as ex:
        list(ex.map(work, cos))
    for i, d in shards.items():
        json.dump(d, open(os.path.join(a.out, f"nw_{i:02d}.json"), "w"), separators=(",", ":"), ensure_ascii=False)
    covered = sum(len(d) for d in shards.values())
    json.dump({"as_of": today.isoformat(), "days": a.days, "companies": len(cos), "with_news": covered,
               "failed": failed[0], "headlines": n_items[0]}, open(os.path.join(a.out, "nw_meta.json"), "w"))
    print(f"written {covered} companies with news, {n_items[0]} headlines, {failed[0]} failed")
    if failed[0] > len(cos) * 0.2:
        print("WARNING: more than 20% of requests failed")


if __name__ == "__main__":
    main()
