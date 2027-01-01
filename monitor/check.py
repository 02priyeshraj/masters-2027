"""Weekly check of every official page the site links to: colleges, courses, fees, scholarships and open points.

For each address it keeps only the lines that carry a date, a fee or an entry rule and compares them with last week's.
It never edits the site's facts. It writes
  updates.json        what the site shows under "Not confirmed > Changed pages" (changes stay for four weeks)
  monitor/state.json  last week's lines
  monitor/report.md   the full report, and monitor/issue.md, a version short enough for a GitHub issue
LIMIT=50 python monitor/check.py  checks only the first 50 pages and writes to monitor/try/ (for testing)."""
import datetime as dt, hashlib, json, os, pathlib, re, sys, threading, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
import requests
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).resolve().parent.parent
LIMIT = int(os.environ.get("LIMIT", "0"))
OUT = ROOT / "monitor" / "try" if LIMIT else ROOT / "monitor"
UPDATES = OUT / "updates.json" if LIMIT else ROOT / "updates.json"
STATE = OUT / "state.json"
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
KEEP_DAYS = 28
# a plain browser name: nothing about the site or its owner is sent to the pages
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0 Safari/537.36", "Accept-Language": "en"}
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
FACT = re.compile(r"(?i)\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?%s\b|\b%s\s+\d{1,2}\b|\b\d{1,2}[./-]\d{1,2}[./-]20\d\d|\b20(?:27|28)\b|(?:[£$€¥₹]|\b(?:chf|eur|usd|gbp|sek|dkk|rmb|cny|krw|twd|hkd|aud|cad|sar|inr|jpy|myr|rm|hk\$|s\$))\s?\d[\d,. ]{2,}|\b\d[\d,.]{3,}\s?(?:€|eur|chf|sek|dkk|krw|won|yen)|\b(?:ielts|toefl|gre|gmat|gate|cgpa|gpa)\b.{0,60}\d" % (MONTH, MONTH))
WORD = re.compile(r"(?i)deadline|clos(?:e|es|ing)\b|apply|application|admission|intake|round\b|tuition|\bfees?\b|deposit|scholarship|award|stipend|ielts|toefl|\bgre\b|gmat|\bgate\b|gpa|minimum|requirement|eligib|semester|start date")
NOISE = re.compile(r"(?i)cookie|©|copyright|last (?:updated|modified)|webinar|seminar|workshop|newsletter|open day|info(?:rmation)? session|posted on|published on|read more|press release|event\b")
COUNT = re.compile(r"(?i)\b\d+\s+(?:days?|hours?|weeks?)\s+(?:remaining|left|to go|ago)\b")
NEW = re.compile(r"2027\s?[-–/]\s?(?:20)?28|(?i:(?:fall|autumn|september|october|spring|summer|winter)\s+(?:semester\s+)?202[78])")
Y28 = re.compile(r"(?i)(?<!\d[-–/])(?<!\d [-–/] )(?:\bAY\s?)?2028\s?[-–/]\s?(?:20)?29|\b(?:fall|autumn|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?)\s+(?:semester\s+)?2028\b|(?<![-–/])\b2028\s+(?:entry|intake|admissions?|applications?|cohort)\b|\bentry in 2028\b|\bin 2028\b")
NEXT = re.compile(r"(?i)\bre-?open|\bnext (?:application |admissions? )?(?:round|window|cycle|call)\b.{0,80}\b(?:open|start|begin|2027|2028)|\b(?:applications?|admissions?|portal) (?:for .{0,40} )?will (?:next )?open\b")   # when a closed round comes back, even without a date
Y28_NOT = re.compile(r"(?i)juniors?\b|20(?:25|26|27)\s?/\s?\d\d to academic year|estimate|defer|January 2028|second year|tuition|through to|residency|class of 2028|– August 2028|ordinary passport")   # not news about a new round
HOST = defaultdict(lambda: threading.Semaphore(2))   # at most two requests at a time to one site


def facts(html, anchor):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "template"]):
        t.decompose()
    node = soup
    if anchor:
        el = soup.find(id=anchor)
        if el is not None:
            node = el.parent if el.name in ("a", "span") and el.parent else el
    ls = [COUNT.sub("", re.sub(r"\s+", " ", l)).strip() for l in node.get_text("\n").split("\n")]
    ls = [l for l in ls if l and len(l) < 500]
    out = []
    for i, l in enumerate(ls):
        if not FACT.search(l) or NOISE.search(l):
            continue
        if WORD.search(l):
            out.append(l)
        else:   # a table puts the label and the value on separate lines
            lab = next((p for p in reversed(ls[max(0, i - 2):i]) if WORD.search(p) and not NOISE.search(p)), None)
            if lab:
                out.append(lab[:120] + ": " + l)
    return list(dict.fromkeys(out))[:80]


def fetch(url):
    page, _, anchor = url.partition("#")
    with HOST[urlsplit(page).netloc]:
        for attempt in (0, 1):
            try:
                r = requests.get(page, headers=UA, timeout=35)
                break
            except requests.RequestException as e:
                if attempt:   # a timeout or a certificate quirk is usually a firewall against servers abroad, not a dead page
                    quiet = isinstance(e, (requests.Timeout, requests.exceptions.SSLError))
                    return {"status": "blocked" if quiet else "broken", "why": type(e).__name__}
                time.sleep(4)
    if r.status_code in (401, 403, 405, 406, 412, 429, 503) or "Just a moment" in r.text[:3000]:
        return {"status": "blocked", "why": "HTTP %d" % r.status_code}
    if r.status_code >= 400:
        return {"status": "broken", "why": "HTTP %d" % r.status_code}
    if "pdf" in r.headers.get("content-type", "") or page.lower().endswith(".pdf"):
        return {"status": "ok", "pdf": hashlib.sha256(r.content).hexdigest()[:16], "lines": []}
    lines = facts(r.content, "" if anchor.startswith(":~") or "=" in anchor else anchor)
    soup = BeautifulSoup(r.content, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "header"]):
        t.decompose()
    nx = [l for l in (re.sub(r"\s+", " ", x).strip() for x in soup.get_text("\n").split("\n")) if NEXT.search(l) and len(l) < 500 and not NOISE.search(l)]
    return {"status": "ok", "lines": lines, **({"nx": list(dict.fromkeys(nx))[:5]} if nx else {})}


def collect():
    where, open_ = defaultdict(list), set()
    d = json.loads((ROOT / "colleges.json").read_text(encoding="utf8"))
    s = json.loads((ROOT / "scholarships.json").read_text(encoding="utf8"))

    def add(u, t, i, l, p):
        w = {"t": t, "id": i, "l": l, "p": p}
        if u.startswith("http") and w not in where[u]:
            where[u].append(w)
    for c in d["colleges"]:
        for x in c["courses"]:
            for l in x["links"]:
                add(l["u"], "course", x["id"], x["name"] + ", " + c["short"], l["t"])
            if x.get("nx", {}).get("u"):
                add(x["nx"]["u"], "course", x["id"], x["name"] + ", " + c["short"], "Next round (2028)")
        for f in [c["fees"]] + c.get("feesMore", []):
            for l in f["links"]:
                add(l["u"], "college", c["id"], c["short"] + ", fees", l["t"])
        for r in c.get("recheck", []):
            add(r["u"], "college", c["id"], c["short"] + ", not confirmed", r["w"]); open_.add(r["u"])
        for g in c.get("pages", []):
            for l in g["items"]:
                add(l["u"], "college", c["id"], c["short"] + ", " + g["cat"].lower(), l["t"])
    for x in s["scholarships"]:
        for l in x["links"]:
            add(l["u"], "schol", x["id"], x["name"], l["t"])
        if x.get("nx", {}).get("u"):
            add(x["nx"]["u"], "schol", x["id"], x["name"], "Next round (2028)")
        for r in x.get("recheck", []):
            add(r["u"], "schol", x["id"], x["name"], r["w"]); open_.add(r["u"])
    for w in s.get("work", []):
        add(w["u"], "guide", "", "Part-time work, " + w["r"], "Official page")
    return dict(where), open_


def snip(l, n=220):
    """The part of a long line that stands around the 2028 mention."""
    m = Y28.search(l)
    a = max(0, m.end() - n + 40) if m and m.end() > n else 0
    return ("…" if a else "") + l[a:a + n]


def y28(state, where, prev, day):
    """Every page that mentions entry in 2028 or says when it reopens, with the day it was first seen: the site's 2028 backup page lists them."""
    old = {x["u"]: x["d"] for x in prev.get("y28", [])}; out = []
    for u, p in sorted(state.items()):
        ls = list(dict.fromkeys([snip(l) for l in p.get("lines", []) + p.get("nx", []) if Y28.search(l) and not Y28_NOT.search(l)] + [l[:220] for l in p.get("nx", []) if re.search(r"(?i)\bre-?open", l) and not re.search(r"2026|doors", l)]))
        if ls and u in where:
            out.append({"u": u, "d": old.get(u, day), "now": ls[:3], "where": where[u][:6]})
    return sorted(out, key=lambda x: (x["d"], x["u"]), reverse=True)


def main():
    where, open_ = collect()
    urls = sorted(where)[:LIMIT] if LIMIT else sorted(where)
    OUT.mkdir(exist_ok=True)
    old = json.loads(STATE.read_text(encoding="utf8")) if STATE.exists() else {}
    first = old.get("v") != 2
    old = {} if first else old["pages"]
    with ThreadPoolExecutor(16) as ex:
        res = dict(zip(urls, ex.map(fetch, urls)))
        suspects = [u for u, r in res.items() if r["status"] == "ok" and "lines" in old.get(u, {}) and (r["lines"] != old[u]["lines"] or r.get("pdf") != old[u].get("pdf"))]
        again = dict(zip(suspects, ex.map(fetch, suspects)))   # read twice: pages that shuffle their content don't count
    state, changed, broken, blocked = {}, [], [], []
    for u, r in res.items():
        p = old.get(u, {})
        if r["status"] != "ok":
            n = p.get("miss", 0) + 1 if r["status"] == "broken" else 0
            state[u] = {**p, "miss": n} if n else p
            (broken if r["status"] == "broken" else blocked).append({"u": u, "why": r["why"], "n": n, "where": where[u][:6]})
            continue
        state[u] = {k: v for k, v in r.items() if k != "status"}
        if u in again:
            a = again[u]
            if a["status"] != "ok" or a["lines"] != r["lines"] or a.get("pdf") != r.get("pdf"):
                state[u] = p
                continue
            gone = [l for l in p["lines"] if l not in r["lines"]]; came = [l for l in r["lines"] if l not in p["lines"]]
            if r.get("pdf") != p.get("pdf"):
                came = ["The PDF was replaced with a new version."]
            if gone or came:
                changed.append({"u": u, "d": TODAY.isoformat(), "before": [l[:220] for l in gone[:4]], "now": [l[:220] for l in came[:4]],
                                "np": u in open_ and any(NEW.search(l) for l in came), "y": any(Y28.search(l) and not Y28_NOT.search(l) for l in came), "where": where[u][:6]})
    changed.sort(key=lambda x: (not x["y"], not x["np"], not x["now"], x["where"][0]["l"]))
    prev = json.loads(UPDATES.read_text(encoding="utf8")) if UPDATES.exists() else {}
    seen = {x["u"] for x in changed}
    kept = [x for x in prev.get("changed", []) if x["u"] not in seen and x["u"] in where and (TODAY - dt.date.fromisoformat(x["d"])).days < KEEP_DAYS]
    dead = [x for x in broken if x["n"] >= 2]   # two weeks in a row, so a short outage doesn't count
    UPDATES.write_text(json.dumps({"checked": TODAY.isoformat(), "pages": len(res), "blocked": len(blocked), "changed": changed + kept, "y28": y28(state, where, prev, TODAY.isoformat()),
                                   "broken": [{k: x[k] for k in ("u", "why", "where")} for x in dead]}, ensure_ascii=False, indent=0), encoding="utf8")
    STATE.write_text(json.dumps({"v": 2, "pages": state}, indent=0, ensure_ascii=False, sort_keys=True), encoding="utf8")

    q = lambda t: "`" + t.replace("`", "'") + "`"
    head = ["# Weekly page check, %s" % TODAY.strftime("%d %b %Y"), "", "%d official pages: %d with a changed date, fee or rule, %d that didn't open, %d that can't be read automatically." % (len(res), len(changed), len(broken), len(blocked)), "",
            "The site shows these under Not confirmed > Changed pages. Read the official page before changing a detail.", ""]
    if first:
        head += ["First run in this format: this week's lines were saved, and changes are reported from the next run.", ""]
    body = []
    for x in changed:
        body.append("- **%s** (%s)%s  \n  %s" % (x["where"][0]["l"], x["where"][0]["p"], (" **mentions 2028**" if x["y"] else "") + (" **may answer a not-confirmed item**" if x["np"] else ""), x["u"]))
        body += ["  - before: " + q(l) for l in x["before"]] + ["  - now: " + q(l) for l in x["now"]]
    if broken:
        body += ["", "## Didn't open", ""] + ["- %s: %s, %d in a row  \n  %s" % (x["where"][0]["l"], x["why"], x["n"], x["u"]) for x in broken]
    full = "\n".join(head + body + ["", "## Couldn't be read automatically", ""] + ["- %s (%s)" % (x["u"], x["why"]) for x in blocked]) + "\n"
    (OUT / "report.md").write_text(full, encoding="utf8")
    short = "\n".join(head)
    for l in body:
        if len(short) + len(l) > 55000:   # GitHub refuses an issue longer than 65,536 characters
            short += "\n\nThe rest is in monitor/report.md."
            break
        short += "\n" + l
    (OUT / "issue.md").write_text(short + "\n", encoding="utf8")
    print("ATTENTION=%s" % ("true" if (changed or dead) and not first else "false"))
    print(head[2])


if __name__ == "__main__":
    sys.exit(main())
