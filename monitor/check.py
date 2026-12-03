"""Weekly check of every official page linked on the site.

For each URL in colleges.json it fetches the page (or the #section the link points to),
keeps only the lines that matter for admissions (dates, fees, deadlines, test scores,
requirements) and compares a fingerprint with last week's. It never edits the site data.

Writes monitor/state.json (fingerprints) and monitor/report.md (what changed).
Exit code is always 0; the workflow decides whether to open an issue.
"""
import hashlib, json, re, sys, time, pathlib
from concurrent.futures import ThreadPoolExecutor
import requests
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / "monitor" / "state.json"
REPORT = ROOT / "monitor" / "report.md"
UA = "Mozilla/5.0 (compatible; masters-2027-link-check; +https://02priyeshraj.github.io/masters-2027/)"
KEY = re.compile(r"(?i)deadline|closes?|closing|open(s|ing)? on|round|intake|fee|tuition|deposit|cost|"
                 r"ielts|toefl|gre\b|gmat|gate\b|english|requirement|minimum|first.class|2:1|cgpa|gpa|"
                 r"[£$€]\s?\d|chf\s?\d|s\$\s?\d|\b20(2[6-9])\b|january|february|march|april|may|june|july|"
                 r"august|september|october|november|december")
# a line that is only today's date (some pages print it), which would otherwise change every week
import datetime as _dt
_t = _dt.date.today()
BAREDATE = re.compile(r"(?i)^\W*0?%d\s+%s[a-z]*\s+%d\W*$" % (_t.day, _t.strftime("%b"), _t.year))
NOISE = re.compile(r"(?i)cookie|©|copyright|last (updated|modified)|skip to|javascript")


def relevant_text(html, anchor):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        t.decompose()
    node = soup
    if anchor:
        el = soup.find(id=anchor)
        if el is None:
            return None, "section #%s not found" % anchor
        node = el.parent if el.name in ("a", "span") and el.parent else el
    lines = [re.sub(r"\s+", " ", l).strip() for l in node.get_text("\n").split("\n")]
    keep = [l for l in lines if l and len(l) < 400 and KEY.search(l) and not NOISE.search(l) and not BAREDATE.match(l)]
    return "\n".join(dict.fromkeys(keep)), None


def check(url):
    page, _, anchor = url.partition("#")
    for attempt in range(2):
        try:
            r = requests.get(page, headers={"User-Agent": UA}, timeout=40, allow_redirects=True)
            break
        except requests.RequestException as e:
            if attempt:
                return url, {"status": "broken", "why": type(e).__name__}
            time.sleep(3)
    if r.status_code in (401, 403, 429) or "Just a moment" in r.text[:3000]:
        return url, {"status": "blocked", "why": "HTTP %d" % r.status_code}
    if r.status_code >= 400:
        return url, {"status": "broken", "why": "HTTP %d" % r.status_code}
    ctype = r.headers.get("content-type", "")
    if "pdf" in ctype or page.lower().endswith(".pdf"):
        return url, {"status": "ok", "hash": hashlib.sha256(r.content).hexdigest()[:16], "kind": "pdf"}
    text, err = relevant_text(r.text, anchor)
    if err:
        return url, {"status": "broken", "why": err}
    if not text.strip():
        return url, {"status": "blocked", "why": "page came back empty (likely bot protection)"}
    return url, {"status": "ok", "hash": hashlib.sha256(text.encode()).hexdigest()[:16], "lines": text.split("\n")[:60],
                 "moved": r.url if r.url.split("#")[0] != page else None}


def collect():
    data = json.loads((ROOT / "colleges.json").read_text(encoding="utf8"))
    where = {}
    for col in data["colleges"]:
        def add(u, label):
            where.setdefault(u, []).append(label)
        for c in col["courses"]:
            for l in c["links"]:
                add(l["u"], "%s · %s · %s" % (col["short"], c["name"], l["t"]))
        for l in col["fees"]["links"]:
            add(l["u"], "%s · Fees · %s" % (col["short"], l["t"]))
        for g in col.get("pages", []):
            for l in g["items"]:
                add(l["u"], "%s · %s · %s" % (col["short"], g["cat"], l["t"]))
    return where


def main():
    where = collect()
    old = json.loads(STATE.read_text(encoding="utf8")) if STATE.exists() else {}
    with ThreadPoolExecutor(8) as ex:
        results = dict(ex.map(check, sorted(where)))
    changed, broken, blocked, moved = [], [], [], []
    new_state = {}
    for url, res in results.items():
        prev = old.get(url, {})
        if res["status"] == "ok":
            final = res.get("moved") or ""
            new_state[url] = {"hash": res["hash"], "lines": res.get("lines", []), "final": final}
            if prev.get("hash") and prev.get("lines") and prev["hash"] != res["hash"]:
                before, after = set(prev.get("lines", [])), set(res.get("lines", []))
                changed.append((url, sorted(before - after)[:6], sorted(after - before)[:6]))
            if prev.get("hash") and prev.get("final", "") != final:
                moved.append((url, final or "(no longer redirects)"))
        else:
            if prev:
                new_state[url] = prev  # keep last good fingerprint
            (blocked if res["status"] == "blocked" else broken).append((url, res["why"]))

    first_run = not old
    out = ["# Weekly page check", "",
           "Checked %d official pages. %d changed, %d broken, %d could not be checked (site blocks automated requests)." %
           (len(results), len(changed), len(broken), len(blocked)), ""]
    if first_run:
        out += ["First run: fingerprints saved. Changes will be reported from next week.", ""]

    def label(u):
        return "; ".join(where[u][:3]) + (" (+%d more)" % (len(where[u]) - 3) if len(where[u]) > 3 else "")

    if changed:
        out += ["## Changed (deadline, fee or requirement wording differs from last week)", ""]
        for u, gone, came in changed:
            out.append("- **%s**  \n  %s" % (label(u), u))
            for l in gone:
                out.append("  - before: `%s`" % l[:200].replace("`", "'"))
            for l in came:
                out.append("  - now: `%s`" % l[:200].replace("`", "'"))
        out.append("")
    if broken:
        out += ["## Broken links", ""] + ["- **%s** — %s  \n  %s" % (label(u), why, u) for u, why in broken] + [""]
    if moved:
        out += ["## Redirected (page moved)", ""] + ["- **%s**  \n  %s → %s" % (label(u), u, to) for u, to in moved] + [""]
    if blocked:
        out += ["## Could not check (site blocks automated requests)", ""] + ["- %s — %s" % (u, why) for u, why in blocked] + [""]

    STATE.write_text(json.dumps(new_state, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf8")
    REPORT.write_text("\n".join(out), encoding="utf8")
    attention = bool(changed or broken or moved) and not first_run
    print("ATTENTION=%s" % ("true" if attention else "false"))
    print("\n".join(out[:4]))


if __name__ == "__main__":
    sys.exit(main())
