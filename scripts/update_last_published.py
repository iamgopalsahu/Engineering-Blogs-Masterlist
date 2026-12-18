#!/usr/bin/env python3
"""Annotate each blog entry in README.md with the date of its latest post.

Entry format:  * Name https://blog.example.com/[, https://other.example.com/] [- note] [- [D-Mon-YYYY]]
The trailing "- [D-Mon-YYYY]" token is added/updated; any other note is preserved.
Entries whose feed can't be found or read are left untouched.
"""
import concurrent.futures as cf, datetime as dt, json, os, re, sys
from urllib.parse import urljoin, urlparse
import feedparser, requests
from bs4 import BeautifulSoup

ROOT = os.path.join(os.path.dirname(__file__), "..")
README = os.environ.get("README", os.path.join(ROOT, "README.md"))
CACHE = os.environ.get("FEED_CACHE", os.path.join(ROOT, ".github", "feed-cache.json"))
TIMEOUT = 20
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
    """Return (latest datetime or None, feed url or None)."""
    feed = None
    if cache.get(url):
        try:
            feed = parse(cache[url])
        except Exception:
            feed = None
    if feed is None:
        tried = set()
        for c in candidates(url):
            if c in tried:
                continue
            tried.add(c)
            try:
                feed = parse(c)
            except Exception:
                continue
            if feed:
                cache[url] = c
                break
    if not feed:
        return None
    limit = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)  # ignore bogus future dates
    dates = []
    for e in feed.entries:
        for k in ("published_parsed", "updated_parsed"):
            if e.get(k):
                d = dt.datetime(*e[k][:6], tzinfo=dt.timezone.utc)
                if d <= limit:
                    dates.append(d)
                break
    return max(dates) if dates else None


def tag_key(m):  # (year, month, day) of an existing tag; legacy month-only tags have day 0
    if not m or m.group(2) not in MONTHS:
        return (0, 0, 0)
    return (int(m.group(3)), MONTHS.index(m.group(2)) + 1, int(m.group(1) or 0))


def main():
    lines = open(README).read().split("\n")
    try:
        cache = json.load(open(CACHE))
    except Exception:
        cache = {}
    jobs = {}
    for i, line in enumerate(lines):
        m = ENTRY.match(line)
        if m:
            jobs[i] = re.split(r",\s*", m.group(2))

    urls = sorted({u for us in jobs.values() for u in us})
    with cf.ThreadPoolExecutor(16) as ex:
        results = dict(zip(urls, ex.map(lambda u: latest(u, cache), urls)))

    changed = failed = 0
    for i, us in jobs.items():
        found = [results[u] for u in us if results[u]]
        if not found:
            failed += 1
            continue
        d = max(found)
        m = ENTRY.match(lines[i])
        name, urltxt, rest = m.groups()
        old = DATE_TAG.search(rest)
        if tag_key(old) > (d.year, d.month, d.day):  # never move the date backwards
            continue
        new_tag = f" - [{d.day}-{MONTHS[d.month-1]}-{d.year}]"
        new = f"{name} {urltxt}{DATE_TAG.sub('', rest).rstrip()}{new_tag}"
        if new != lines[i]:
            lines[i] = new
            changed += 1

    open(README, "w").write("\n".join(lines))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(cache, open(CACHE, "w"), indent=0, sort_keys=True)
    print(f"{len(jobs)} entries, {changed} updated, {failed} without a readable feed", file=sys.stderr)


if __name__ == "__main__":
    main()
