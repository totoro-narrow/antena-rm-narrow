#!/usr/bin/env python3
"""Hatena-Antenna-like page update checker. Python standard library only.

Reads sites.json, fetches each page politely (conditional GET when the
server gave us ETag / Last-Modified), hashes a normalized copy of the
HTML, and writes docs/index.html + docs/feed.xml sorted by last change.
State lives in state.json so GitHub Actions can commit it back.
"""
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parent
SITES = ROOT / "sites.json"
STATE = ROOT / "state.json"
DOCS = ROOT / "docs"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
JST = timezone(timedelta(hours=9), "JST")


def jst(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(JST).strftime("%Y-%m-%d %H:%M")


def normalize(text: str, ignore: list[str]) -> str:
    """Strip volatile markup so counters/ads/scripts don't fake updates."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<(script|style|noscript)\b.*?</\1>", "", text, flags=re.S | re.I)
    for pattern in ignore:
        text = re.sub(pattern, "", text, flags=re.S)
    return re.sub(r"\s+", " ", text).strip()


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def extract(body: str, is_feed: bool) -> str:
    """Feed: item titles/links/dates only. HTML: visible text lines only."""
    if is_feed:
        items = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", body, flags=re.S|re.I)
        lines=[]
        for it in items[:20]:
            for tag in ("title","link","guid","pubDate","published","updated","dc:date"):
                m=re.search(rf"<{tag}[^>]*>(.*?)</{tag}>",it,flags=re.S|re.I)
                if m: lines.append(re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]+>","",m.group(1)))).strip())
            m=re.search(r'<link[^>]+href="([^"]+)"',it)
            if m: lines.append(m.group(1))
        if lines: return "\n".join(lines)
    text=re.sub(r"<!--.*?-->","",body,flags=re.S)
    text=re.sub(r"<(script|style|noscript)\b.*?</\1>","",text,flags=re.S|re.I)
    text=re.sub(r"<br\s*/?>|</(p|div|li|h[1-6]|tr)>","\n",text,flags=re.I)
    text=html.unescape(re.sub(r"<[^>]+>"," ",text))
    lines=[re.sub(r"\s+"," ",l).strip() for l in text.splitlines()]
    return "\n".join(l for l in lines if len(l)>=2)


def fetch(url: str, prev: dict) -> tuple[str | None, dict]:
    """Return (body or None if unchanged/304, response headers)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if prev.get("etag"):
        req.add_header("If-None-Match", prev["etag"])
    if prev.get("last_modified"):
        req.add_header("If-Modified-Since", prev["last_modified"])
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            charset = res.headers.get_content_charset() or "utf-8"
            body = res.read().decode(charset, "replace")
            return body, {"etag": res.headers.get("ETag"),
                          "last_modified": res.headers.get("Last-Modified")}
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, {}
        raise


def check(site: dict, prev: dict, now: str) -> dict:
    entry = dict(prev)
    entry.update(name=site["name"], url=site["url"], group=site.get("group",""), checked_at=now, error=None)
    try:
        body, headers = fetch(site.get("check_url") or site["url"], prev)  # check_url=RSS等、表示はurl
    except Exception as e:  # keep previous hash/time; just note the error
        entry["error"] = f"{type(e).__name__}: {e}"
        return entry
    if body is None:  # 304 Not Modified
        return entry
    entry.update({k: v for k, v in headers.items() if v})
    is_feed = bool(site.get("check_url"))
    text = extract(body, is_feed)
    for pattern in site.get("ignore_regex", []):
        text = re.sub(pattern, "", text, flags=re.S)
    new_hash = digest(text)
    if prev.get("hash") and prev["hash"] != new_hash and prev.get("text"):
        entry["updated_at"] = now
        old=set(prev["text"].splitlines()); new=text.splitlines()
        added=[l for l in new if l not in old][:5]
        entry["diff"] = " / ".join(added)[:140]
    entry.setdefault("updated_at", None)
    entry["hash"] = new_hash
    entry["text"] = text[:20000]
    return entry


def render(entries: list[dict], now_dt: datetime) -> None:
    DOCS.mkdir(exist_ok=True)
    ordered = sorted(entries, key=lambda e: e.get("updated_at") or "", reverse=True)
    rows = []
    for e in ordered:
        when = jst(e["updated_at"]) if e.get("updated_at") else "（初回確認のみ）"
        err = f' <span class="err">取得エラー</span>' if e.get("error") else ""
        grp = f' <span class="grp">{html.escape(e.get("group",""))}</span>' if e.get("group") else ""
#!/usr/bin/env python3
"""Hatena-Antenna-like page update checker. Python standard library only.

Reads sites.json, fetches each page politely (conditional GET when the
server gave us ETag / Last-Modified), hashes a normalized copy of the
HTML, and writes docs/index.html + docs/feed.xml sorted by last change.
State lives in state.json so GitHub Actions can commit it back.
"""
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parent
SITES = ROOT / "sites.json"
STATE = ROOT / "state.json"
DOCS = ROOT / "docs"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
JST = timezone(timedelta(hours=9), "JST")


def jst(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(JST).strftime("%Y-%m-%d %H:%M")


def normalize(text: str, ignore: list[str]) -> str:
    """Strip volatile markup so counters/ads/scripts don't fake updates."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<(script|style|noscript)\b.*?</\1>", "", text, flags=re.S | re.I)
    for pattern in ignore:
        text = re.sub(pattern, "", text, flags=re.S)
    return re.sub(r"\s+", " ", text).strip()


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def extract(body: str, is_feed: bool) -> str:
    """Feed: item titles/links/dates only. HTML: visible text lines only."""
    if is_feed:
        items = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", body, flags=re.S|re.I)
        lines=[]
        for it in items[:20]:
            for tag in ("title","link","guid","pubDate","published","updated","dc:date"):
                m=re.search(rf"<{tag}[^>]*>(.*?)</{tag}>",it,flags=re.S|re.I)
                if m: lines.append(re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]+>","",m.group(1)))).strip())
            m=re.search(r'<link[^>]+href="([^"]+)"',it)
            if m: lines.append(m.group(1))
        if lines: return "\n".join(lines)
    text=re.sub(r"<!--.*?-->","",body,flags=re.S)
    text=re.sub(r"<(script|style|noscript)\b.*?</\1>","",text,flags=re.S|re.I)
    text=re.sub(r"<br\s*/?>|</(p|div|li|h[1-6]|tr)>","\n",text,flags=re.I)
    text=html.unescape(re.sub(r"<[^>]+>"," ",text))
    lines=[re.sub(r"\s+"," ",l).strip() for l in text.splitlines()]
    return "\n".join(l for l in lines if len(l)>=2)


def fetch(url: str, prev: dict) -> tuple[str | None, dict]:
    """Return (body or None if unchanged/304, response headers)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if prev.get("etag"):
        req.add_header("If-None-Match", prev["etag"])
    if prev.get("last_modified"):
        req.add_header("If-Modified-Since", prev["last_modified"])
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            charset = res.headers.get_content_charset() or "utf-8"
            body = res.read().decode(charset, "replace")
            return body, {"etag": res.headers.get("ETag"),
                          "last_modified": res.headers.get("Last-Modified")}
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, {}
        raise


def check(site: dict, prev: dict, now: str) -> dict:
    entry = dict(prev)
    entry.update(name=site["name"], url=site["url"], group=site.get("group",""), checked_at=now, error=None)
    try:
        body, headers = fetch(site.get("check_url") or site["url"], prev)  # check_url=RSS等、表示はurl
    except Exception as e:  # keep previous hash/time; just note the error
        entry["error"] = f"{type(e).__name__}: {e}"
        return entry
    if body is None:  # 304 Not Modified
        return entry
    entry.update({k: v for k, v in headers.items() if v})
    is_feed = bool(site.get("check_url"))
    text = extract(body, is_feed)
    for pattern in site.get("ignore_regex", []):
        text = re.sub(pattern, "", text, flags=re.S)
    new_hash = digest(text)
    if prev.get("hash") and prev["hash"] != new_hash and prev.get("text"):
        entry["updated_at"] = now
        old=set(prev["text"].splitlines()); new=text.splitlines()
        added=[l for l in new if l not in old][:5]
        entry["diff"] = (added[0] if is_feed and added else " / ".join(added))[:140]  # RSSはタイトル行だけ表示
    entry.setdefault("updated_at", None)
    entry["hash"] = new_hash
    entry["text"] = text[:20000]
    return entry


def render(entries: list[dict], now_dt: datetime) -> None:
    DOCS.mkdir(exist_ok=True)
    ordered = sorted(entries, key=lambda e: e.get("updated_at") or "", reverse=True)
    rows = []
    for e in ordered:
        when = jst(e["updated_at"]) if e.get("updated_at") else "（初回確認のみ）"
        err = f' <span class="err">取得エラー</span>' if e.get("error") else ""
        grp = f' <span class="grp">{html.escape(e.get("group",""))}</span>' if e.get("group") else ""
        rows.append(
            f'<li><span class="when">{html.escape(when)}</span> '
            f'<a href="{html.escape(e["url"], quote=True)}">'
            f'{html.escape(e["name"])}</a>{grp}{err}'
            + (f'<div class="diff">{html.escape(e["diff"])}</div>' if e.get('diff') else '') + '</li>')
    page = f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8">
<title>アンテナ</title>
<link rel="alternate" type="application/rss+xml" href="feed.xml">
<style>body{{font-family:sans-serif;max-width:44em;margin:2em auto;padding:0 1em}}
.when{{color:#666;font-variant-numeric:tabular-nums;margin-right:.6em}}
.err{{color:#b00;font-size:.85em}}.diff{{color:#333;font-size:.85em;margin:.2em 0 .6em 8em;background:#f4f6f8;border:1px solid #d8dee6;border-radius:6px;padding:.4em .6em}}</style></head>
<body><h1>アンテナ</h1><ul>
{chr(10).join(rows)}
</ul><p>最終チェック: {now_dt.astimezone(JST).strftime('%Y-%m-%d %H:%M')} JST</p></body></html>
"""
    (DOCS / "index.html").write_text(page, encoding="utf-8")

    items = []
    for e in ordered:
        if not e.get("updated_at"):
            continue
        dt = datetime.fromisoformat(e["updated_at"])
        items.append(
            f"<item><title>{xml_escape(e['name'])} が更新</title>"
            f"<link>{xml_escape(e['url'])}</link>"
            f"<guid isPermaLink='false'>{xml_escape(e['url'])}#{e['hash'][:12]}</guid>"
            f"<pubDate>{format_datetime(dt)}</pubDate></item>")
    feed = ("<?xml version='1.0' encoding='UTF-8'?>\n"
            "<rss version='2.0'><channel><title>アンテナ</title>"
            "<link>.</link><description>ページ更新検知</description>"
            + "".join(items) + "</channel></rss>\n")
    (DOCS / "feed.xml").write_text(feed, encoding="utf-8")


def main() -> int:
    sites = json.loads(SITES.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec="seconds")
    try:
        ip = urllib.request.urlopen("https://api.ipify.org", timeout=10).read().decode()
    except Exception:
        ip = "unknown"
    print(f"runner IP: {ip}")
    entries = []
    for site in sites:
        entry = check(site, state.get(site["url"], {}), now)
        entries.append(entry)
        mark = "ERR " if entry["error"] else ("UPD " if entry.get("updated_at") == now else "    ")
        print(f"{mark}{site['name']}")
        time.sleep(2)
    STATE.write_text(json.dumps({e["url"]: e for e in entries},
                                 ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    render(entries, now_dt)
    return 0


if __name__ == "__main__":
    sys.exit(main())

le>"
            f"<link>{xml_escape(e['url'])}</link>"
            f"<guid isPermaLink='false'>{xml_escape(e['url'])}#{e['hash'][:12]}</guid>"
            f"<pubDate>{format_datetime(dt)}</pubDate></item>")
    feed = ("<?xml version='1.0' encoding='UTF-8'?>\n"
            "<rss version='2.0'><channel><title>アンテナ</title>"
            "<link>.</link><description>ページ更新検知</description>"
            + "".join(items) + "</channel></rss>\n")
    (DOCS / "feed.xml").write_text(feed, encoding="utf-8")


def main() -> int:
    sites = json.loads(SITES.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec="seconds")
    entries = []
    for site in sites:
        entry = check(site, state.get(site["url"], {}), now)
        entries.append(entry)
        mark = "ERR " if entry["error"] else ("UPD " if entry.get("updated_at") == now else "    ")
        print(f"{mark}{site['name']}")
        time.sleep(2)
    STATE.write_text(json.dumps({e["url"]: e for e in entries},
                                 ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    render(entries, now_dt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
