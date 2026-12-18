#!/usr/bin/env python3
"""Annotate each blog entry in README.md with the date of its latest post.

Entry format:  * Name https://blog.example.com/[, https://other.example.com/] [- note] [- [D-Mon-YYYY]]
The trailing "- [D-Mon-YYYY]" token is added/updated; any other note is preserved.
Entries whose feed can't be found or read are left untouched.
"""
import concurrent.futures as cf, datetime as dt, json, os, re, sys, time
from urllib.parse import urljoin, urlparse
import feedparser, requests
from bs4 import BeautifulSoup

ROOT = os.path.join(os.path.dirname(__file__), "..")
README = os.environ.get("README", os.path.join(ROOT, "README.md"))
CACHE = os.environ.get("FEED_CACHE", os.path.join(ROOT, ".github", "feed-cache.json"))
TIMEOUT = (5, 12)   # connect, read seconds
BLOG_BUDGET = 40    # max seconds spent hunting for one blog's feed
COMMON = ["feed", "rss", "feed.xml", "rss.xml", "atom.xml", "index.xml", "feed/", "rss/"]
ENTRY = re.compile(r"^(\*\s+.+?)\s+(https?://[^\s,]+(?:,\s*https?://[^\s,]+)*)(.*)$")
DATE_TAG = re.compile(r"\s+-\s+\[(?:(\d{1,2})-)?([A-Z][a-z]{2})-(\d{4})\]\s*$")  # [18-Dec-2026] or legacy [Dec-2026]
MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]

sess = requests.Session()
sess.headers["User-Agent"] = "Mozilla/5.0 (compatible; BlogLastPublished/1.0)"


def parse(url):
    r = sess.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    f = feedparser.parse(r.content)
    return f if f.entries else None


def candidates(url):
    p = urlparse(url)
    host = p.netloc.lower()
    if host in ("medium.com", "www.medium.com") and p.path.strip("/"):
        yield f"https://medium.com/feed/{p.path.strip('/')}"
    if host.endswith(".medium.com"):
        yield f"https://{host}/feed"
    yield url
    try:
        r = sess.get(url, timeout=TIMEOUT)
        for l in BeautifulSoup(r.text, "html.parser").find_all("link", rel=lambda v: v and "alternate" in v):
            if l.get("href") and any(t in (l.get("type") or "") for t in ("rss", "atom", "xml")):
                yield urljoin(r.url, l["href"])
    except Exception:
        pass
    base = url if url.endswith("/") else url + "/"
    for c in COMMON:
        yield urljoin(base, c)


def latest(url, cache):
    """Return dict: date (datetime|None), feed (url|None), how ('cached'|'discovered'|None), err (str)."""
    err = "no feed found"
    feed = None
    if cache.get(url):
        try:
            feed, how, used = parse(cache[url]), "cached", cache[url]
        except Exception as ex:
            feed, err = None, f"cached feed failed: {str(ex)[:80]}"
    if feed is None:
        tried, start = set(), time.monotonic()
        for c in candidates(url):
            if c in tried:
                continue
            if time.monotonic() - start > BLOG_BUDGET:
                err = "gave up: took too long finding a feed"
                break
            tried.add(c)
            try:
                feed = parse(c)
            except (requests.ConnectionError, requests.Timeout) as ex:
                err = f"site unreachable ({type(ex).__name__})"
                break  # host is down or blocking us; more guesses won't help
            except Exception as ex:
                err = f"no feed found (last error: {str(ex)[:90]})"
                continue
            if feed:
                cache[url] = c
                how, used = "discovered", c
                break
    if not feed:
        return {"date": None, "feed": None, "how": None, "err": err}
    limit = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)  # ignore bogus future dates
    dates = []
    for e in feed.entries:
        for k in ("published_parsed", "updated_parsed"):
            if e.get(k):
                d = dt.datetime(*e[k][:6], tzinfo=dt.timezone.utc)
                if d <= limit:
                    dates.append(d)
                break
    if not dates:
        return {"date": None, "feed": used, "how": how, "err": "feed has no usable dates"}
    return {"date": max(dates), "feed": used, "how": how, "err": ""}


def tag_key(m):  # (year, month, day) of an existing tag; legacy month-only tags have day 0
    if not m or m.group(2) not in MONTHS:
        return (0, 0, 0)
    return (int(m.group(3)), MONTHS.index(m.group(2)) + 1, int(m.group(1) or 0))


def fmt(d):
    return f"{d.day}-{MONTHS[d.month-1]}-{d.year}"


def main():
    t0 = time.time()
    lines = open(README).read().split("\n")
    try:
        cache = json.load(open(CACHE))
    except Exception:
        cache = {}
    jobs, names = {}, {}
    for i, line in enumerate(lines):
        m = ENTRY.match(line)
        if m:
            jobs[i] = re.split(r",\s*", m.group(2))
            for u in jobs[i]:
                names[u] = m.group(1).lstrip("* ").strip()

    urls = sorted(names)
    print(f"Found {len(jobs)} entries ({len(urls)} URLs), {len(cache)} feeds cached", flush=True)
    results, ok = {}, 0
    print("::group::Checking blogs", flush=True)
    with cf.ThreadPoolExecutor(32) as ex:
        futs = {ex.submit(latest, u, cache): u for u in urls}
        for n, fut in enumerate(cf.as_completed(futs), 1):
            u = futs[fut]
            r = results[u] = fut.result()
            ok += bool(r["date"])
            status = f"last post {fmt(r['date'])} ({r['how']})" if r["date"] else f"FAILED: {r['err']}"
            print(f"[{n}/{len(urls)}] {names[u]} - {status}", flush=True)
    print("::endgroup::", flush=True)

    updated, kept, failed = [], 0, []
    for i, us in jobs.items():
        found = [results[u]["date"] for u in us if results[u]["date"]]
        if not found:
            failed.append((lines[i], "; ".join(f"{results[u]['err']}" for u in us)))
            continue
        d = max(found)
        m = ENTRY.match(lines[i])
        name, urltxt, rest = m.groups()
        old = DATE_TAG.search(rest)
        if tag_key(old) > (d.year, d.month, d.day):  # never move the date backwards
            kept += 1
            continue
        new_tag = f" - [{fmt(d)}]"
        new = f"{name} {urltxt}{DATE_TAG.sub('', rest).rstrip()}{new_tag}"
        if new != lines[i]:
            updated.append((name.lstrip("* ").strip(), old.group(0).strip(" -") if old else "none", fmt(d)))
            lines[i] = new

    open(README, "w").write("\n".join(lines))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(cache, open(CACHE, "w"), indent=0, sort_keys=True)

    print("::group::Updated entries", flush=True)
    for n, o, d in updated:
        print(f"{n}: {o} -> [{d}]")
    print(f"({len(updated)} updated)", flush=True)
    print("::endgroup::", flush=True)
    for line, why in failed:
        ENTRY_NAME = ENTRY.match(line).group(1).lstrip("* ").strip()
        print(f"::warning title=No date for {ENTRY_NAME}::{why}", flush=True)

    secs = time.time() - t0
    print(f"Done in {secs:.0f}s: {len(jobs)} entries, {len(updated)} updated, "
          f"{kept} kept (existing date newer), {len(failed)} without a readable feed", flush=True)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"## Last-published update\n\n| | |\n|--|--|\n| Entries | {len(jobs)} |\n"
                    f"| Updated | {len(updated)} |\n| Unchanged / kept | {len(jobs)-len(updated)-len(failed)} |\n"
                    f"| No readable feed | {len(failed)} |\n| Duration | {secs:.0f}s |\n\n")
            if updated:
                f.write("### Updated\n\n| Blog | Was | Now |\n|--|--|--|\n")
                f.writelines(f"| {n} | {o} | {d} |\n" for n, o, d in updated)
            if failed:
                f.write("\n### Could not read a feed\n\n| Entry | Reason |\n|--|--|\n")
                f.writelines(f"| {ENTRY.match(l).group(1).lstrip('* ').strip()} | {w} |\n" for l, w in failed)


if __name__ == "__main__":
    main()
