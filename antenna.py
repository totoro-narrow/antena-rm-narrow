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
import urllib.parse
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


# 2026-12-24 16:26のrunで先頭に来たカウンタ系の誤判定対策。
# 観測した形だけを狭く除く（一般的な数字行は消さない）。
# 2026-12-25朝追加: TRAZMODELの「JPY 9,500(USD 58.67)」は
# 為替換算のUSD部分だけが日々動くので、括弧内だけ除く。
# JPY価格そのものの変更は従来どおり検知する。
VOLATILE_PATTERNS = [
    r"\btotal:\s*\d[\d,]*\s+today:\s*\d[\d,]*\s+yesterday:\s*\d[\d,]*",
    r"\ba:\d+\s+t:\d+\s+y:\d+\b",
    r"\(\s*USD\s*[\d,]+(?:\.\d+)?\s*\)",
]

# 2026-12-24 22:16のrunで浜頓別軌道BBSが「Internal Server Error」
# という本文を200で返し、更新として検知された。エラー本文は
# 更新ではなく取得エラーとして扱い、旧stateを上書きしない
# （復旧時に再び「更新」になるのも防ぐ）。
ERROR_BODY_RE = re.compile(
    r"^(?:\d{3}\s+)?(?:internal server error|service unavailable|"
    r"bad gateway|gateway time-?out)\.?$",
    re.I,
)

# 2026-12-26 16:15のrunでは同じ浜頓別軌道BBSが
# 「Forbidden -403- / InternalServerError / Home / (C) ...」という
# 短いエラー本文を返し、上の全体一致では拾えず更新扱いになった。
# 短い本文の冒頭行にエラー文言がある場合もエラー本文とみなす。
# 長い通常ページが文中でこれらの語に触れる場合は対象にしない。
ERROR_PHRASE_RE = re.compile(
    r"forbidden\s*-?\s*403|internal\s*server\s*error|"
    r"internalservererror|service unavailable|bad gateway|"
    r"gateway time-?out",
    re.I,
)


def is_error_body(text: str) -> bool:
    text = text.strip()
    if ERROR_BODY_RE.match(text):
        return True
    if len(text) > 300:
        return False
    head = "\n".join(text.splitlines()[:3])
    return bool(ERROR_PHRASE_RE.search(head))


def strip_volatile(text: str) -> str:
    for pattern in VOLATILE_PATTERNS:
        text = re.sub(pattern, "", text, flags=re.I)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines
                     if line and not is_attr_residue(line))


# 2026-12-26追加: ココログRSS1.0は内容が変わらなくても再発行で
# dc:dateだけ変わる(Toro観測)。実際12-26 03:59のrunで「汽車をつくる」
# が日時行だけの差分で先頭に来ていた。ただしその回は本文も実際に
# 更新されていた(Toro確認)。日時タグだけ外すと本文更新がすり抜ける
# ので、フィード比較は日時系タグ(pubDate/published/updated/dc:date)
# を外す代わりに本文タグ(content:encoded/content、無ければ
# description/summary)を取り込む。本文だけ直した更新も検知でき、
# 差分表示に変更行が出る。
DATE_LINE_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}.*"
    r"|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s.*"
    r"|\d{4}/\d{2}/\d{2}(?:\s.*)?)$")


# 2026-12-27追加: 属性値の中に ">" を含むタグ(WordPressのimg等)は
# <[^>]+> では途中で切れて、残りの属性(data-large-file=... srcset=...)
# が本文行として漏れる。12-27 03:57のくるまや軽便鉄道の差分がそれで、
# 属性だけの変化でも更新扱いになる。引用符の中の ">" を跨げる形にする。
TAG_RE = re.compile(r"<(?:[^>\"']|\"[^\"]*\"|\'[^\']*\')*>")

# 旧stateに漏れた属性残骸行の判定(移行比較と差分表示の除外用)。
ATTR_RESIDUE_RE = re.compile(
    r'(?:data-[\w-]+|srcset|src|class|alt|width|height)="')

def is_attr_residue(line: str) -> bool:
    return (len(ATTR_RESIDUE_RE.findall(line)) >= 2
            and bool(re.search(r"srcset=|data-|wp-image|\.(?:jpe?g|png|gif|webp)",
                               line, flags=re.I)))


def _feed_body_text(item: str) -> list[str]:
    """Item body lines: full content if present, else excerpt."""
    for tag in ("content:encoded", "content", "description", "summary"):
        m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", item, flags=re.S | re.I)
        if not m:
            continue
        raw = m.group(1)
        cdata = re.fullmatch(r"\s*<!\[CDATA\[(.*?)\]\]>\s*", raw, flags=re.S)
        if cdata:
            raw = cdata.group(1)
        raw = html.unescape(raw)
        raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
        raw = re.sub(r"<(script|style|noscript)\b.*?</\1>", "", raw, flags=re.S | re.I)
        raw = re.sub(r"<br\s*/?>|</(p|div|li|h[1-6]|tr|blockquote)>", "\n", raw, flags=re.I)
        text = html.unescape(TAG_RE.sub(" ", raw))
        lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines()]
        lines = [l for l in lines if len(l) >= 2]
        if lines:
            # state保存上限(20000字)に収まるよう1記事3000字まで。
            out, total = [], 0
            for l in lines:
                if total + len(l) > 3000:
                    break
                out.append(l)
                total += len(l)
            return out
    return []


def extract(body: str, is_feed: bool) -> str:
    """Feed: titles/links + body text (dates excluded). HTML: visible text."""
    if is_feed:
        items = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", body, flags=re.S|re.I)
        lines=[]
        for i, it in enumerate(items[:20]):
            for tag in ("title","link","guid","id"):
                m=re.search(rf"<{tag}[^>]*>(.*?)</{tag}>",it,flags=re.S|re.I)
                if m: lines.append(re.sub(r"\s+"," ",html.unescape(TAG_RE.sub("",m.group(1)))).strip())
            m=re.search(r'<link[^>]+href="([^"]+)"',it)
            if m: lines.append(m.group(1))
            # 本文は最新5記事まで(古い記事の本文修正は追わない)。
            if i < 5:
                lines.extend(_feed_body_text(it))
        if lines: return "\n".join(lines)
    text=re.sub(r"<!--.*?-->","",body,flags=re.S)
    text=re.sub(r"<(script|style|noscript)\b.*?</\1>","",text,flags=re.S|re.I)
    text=re.sub(r"<br\s*/?>|</(p|div|li|h[1-6]|tr)>","\n",text,flags=re.I)
    text=html.unescape(TAG_RE.sub(" ",text))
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
            raw = res.read()
            charset = res.headers.get_content_charset()
            if not charset:
                m = re.search(rb'charset=["\']?([\w-]+)', raw[:4096], re.I)
                charset = m.group(1).decode() if m else "utf-8"
            try:
                body = raw.decode(charset)
            except (LookupError, UnicodeDecodeError):
                body = raw.decode("cp932", "replace")
            return body, {"etag": res.headers.get("ETag"),
                          "last_modified": res.headers.get("Last-Modified")}
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, {}
        raise


def discover_feed(body: str, base_url: str) -> str | None:
    """HTMLのheadが宣言するRSS/AtomフィードURLを返す。

    2026-12-25追加。ロクハンのようにトップページにランダム抽出欄が
    あるサイトはHTML比較だと毎回誤更新になるが、RSSを宣言して
    いるサイトはそちらで判定すれば済む。sites.jsonへの個別指定
    (check_url)なしで済ませるため、宣言を自動で拾う。
    WordPressはコメントフィードも宣言するので除外する。
    """
    for tag in re.findall(r"<link\b[^>]*>", body, flags=re.I):
        attrs = dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', tag))
        attrs.update(dict(re.findall(r"(\w+)\s*=\s*'([^']*)'", tag)))
        if "alternate" not in attrs.get("rel", "").lower():
            continue
        if attrs.get("type", "").lower() not in (
                "application/rss+xml", "application/atom+xml"):
            continue
        href = attrs.get("href", "")
        title = attrs.get("title", "")
        if not href or "comment" in href.lower() or "コメント" in title:
            continue
        return urllib.parse.urljoin(base_url, html.unescape(href))
    return None


def check(site: dict, prev: dict, now: str) -> dict:
    entry = dict(prev)
    entry.update(name=site["name"], url=site["url"], group=site.get("group",""), checked_at=now, error=None)
    # 判定材料(basis): check_url指定 / 自動発見RSS(feed) / HTML本文。
    # 発見したRSS URLはstateのfeed_urlにキャッシュし、普段はRSSだけ
    # 読む(HTML+RSSの2回取得は初回とRSS失敗時の再発見だけ)。
    # RSS宣言が無いサイトは毎回HTMLを読むので、その都度宣言も探す
    # (後からRSSを始めたサイトも自動で切り替わる)。
    prev_basis = prev.get("basis") or ("check_url" if site.get("check_url") else "html")
    try:
        if site.get("check_url"):
            basis, is_feed = "check_url", True
            body, headers = fetch(site["check_url"], prev)
        elif prev.get("feed_url"):
            basis, is_feed = "feed", True
            try:
                body, headers = fetch(prev["feed_url"], prev)
            except Exception:
                # RSSが移転した可能性。HTMLから再発見を試みる。
                page, _ = fetch(site["url"], {})
                found = discover_feed(page, site["url"]) if page else None
                if not found or found == prev["feed_url"]:
                    raise
                entry["feed_url"] = found
                time.sleep(2)
                body, headers = fetch(found, {})
        else:
            body, headers = fetch(site["url"], prev)
            if body is None:  # 304 Not Modified
                if prev.get("basis"):
                    return entry
                # basis未記録のまま304だと、RSS宣言を一度も確認できず
                # HTML判定のまま固定されてしまう。条件なしで取り直して
                # 発見を済ませる(この取り直しはbasisが付くまでの1回だけ)。
                body, headers = fetch(site["url"], {})
                if body is None:
                    return entry
            found = discover_feed(body, site["url"])
            if found:
                basis, is_feed = "feed", True
                entry["feed_url"] = found
                time.sleep(2)
                body, headers = fetch(found, {})
            else:
                basis, is_feed = "html", False
    except Exception as e:  # keep previous hash/time; just note the error
        entry["error"] = f"{type(e).__name__}: {e}"
        return entry
    if body is None:  # 304 Not Modified
        return entry
    if basis != prev_basis:
        # 判定材料が変わった回は旧テキストと比較できない。
        # 移行としてhash/textだけ差し替え、更新扱いにしない。
        # 旧対象のETag/Last-Modifiedも無効なので捨てる。
        entry.pop("etag", None)
        entry.pop("last_modified", None)
    entry["basis"] = basis
    entry.update({k: v for k, v in headers.items() if v})
    text = extract(body, is_feed)
    if not is_feed and is_error_body(text):
        entry["error"] = f"error body: {text.strip()[:80]}"
        if is_error_body(prev.get("text") or ""):
            # 前回すでにエラー本文でstateを上書きし、誤って
            # updated_at/diffが付いている場合はその誤更新表示を消す。
            # 本来の最終更新時刻は失われているのでNoneに戻す。
            entry["updated_at"] = None
            entry["diff"] = ""
        return entry
    for pattern in site.get("ignore_regex", []):
        text = re.sub(pattern, "", text, flags=re.S)
    text = strip_volatile(text)
    new_hash = digest(text)
    # 過渡的な移行ガードは役目が終わったら順次消す。
    # - カウンタ移行ガードは2026-12-26に削除済み(旧stateに
    #   カウンタ入りテキストが残っていないことを確認)。
    # - charset移行ガード: 文字化けテキストが残る2サイト
    #   (ローカル駅の坪庭/燿銘堂、取得エラー継続中)が一度
    #   正常取得できたら削除してよい。
    # - 日時/本文移行ガード: フィード判定サイト全件が本文版で
    #   一度成功したら削除してよい。
    # 旧テキストに置換文字があり新テキストに無ければ移行とみなし、
    # updated_at/diffは据え置いてhash/textだけ更新する。
    charset_migration = ("\ufffd" in (prev.get("text") or "")
                         and "\ufffd" not in text)
    prev_text = prev.get("text") or ""
    # 日時タグを外して本文を取り込んだ直後も、旧stateの日時行入り・
    # 本文なしテキストと食い違ってフィード判定サイトが一斉に誤更新に
    # なる。旧テキストの日時行以外の全行が新テキストに残っていて、
    # 最新記事のタイトル(先頭行)も同じなら移行とみなす。新規投稿が
    # 同じrunに重なれば先頭行が変わるので通常どおり更新として拾う。
    # 移行runと重なった本文だけの修正は1回見送りになる。
    _old_lines = [line for line in prev_text.splitlines()
                  if not DATE_LINE_RE.match(line)]
    _new_lines = text.splitlines()
    date_migration = bool(prev_text) and is_feed and bool(_old_lines) and (
        _old_lines == _new_lines
        or (all(line in set(_new_lines) for line in _old_lines)
            and _new_lines and _old_lines[0] == _new_lines[0]))
    # 旧stateがエラー本文で上書きされていた場合、正常ページへの
    # 復旧自体は更新ではない。誤って付いたupdated_at/diffも消す。
    # 復旧runと重なった本物の更新は1回見送りになる。
    # 属性残骸行だけが旧stateから消えた場合は移行として扱う。
    # 旧stateが新形式で上書きされれば自然にno-opになるので、
    # 全サイト一度成功したらこの正規化は消してよい。
    prev_norm = "\n".join(line for line in prev_text.splitlines()
                          if not is_attr_residue(line))
    attr_migration = prev_norm == text and prev_text != text
    error_body_migration = not is_feed and is_error_body(prev_text)
    if error_body_migration:
        entry["updated_at"] = None
        entry["diff"] = ""
    if (prev.get("hash") and prev["hash"] != new_hash and prev.get("text")
            and basis == prev_basis
            and not charset_migration
            and not date_migration
            and not error_body_migration
            and not attr_migration):
        entry["updated_at"] = now
        old=set(prev_norm.splitlines()); new=text.splitlines()
        added=[l for l in new if l not in old][:5]
        # フィードは先頭の変更行から3行まで(新規投稿ならタイトル、
        # 本文修正なら変更された本文行が出る)。URLやid行は表示に
        # 入れない(パーセントエンコードされた長いURLが枠を突き破る)。
        shown = [l for l in added
                 if not re.match(r"(?:https?://|tag:)", l)
                 and not is_attr_residue(l)]
        entry["diff"] = " / ".join(shown[:3] if is_feed else shown)[:240]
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
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>アンテナ</title>
<link rel="alternate" type="application/rss+xml" href="feed.xml">
<style>body{{font-family:sans-serif;max-width:44em;margin:2em auto;padding:0 1em;box-sizing:border-box}}@media(max-width:44em){{body{{max-width:100%;margin:1em auto}}}}
.when{{color:#666;font-variant-numeric:tabular-nums;margin-right:.6em}}
.err{{color:#b00;font-size:.85em}}.diff{{color:#333;font-size:.85em;margin:.2em 0 .6em 0;background:#f4f6f8;border:1px solid #d8dee6;border-radius:6px;padding:.4em .6em;overflow-wrap:anywhere}}</style></head>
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
    with open(ROOT / "ip_log.txt", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now(timezone.utc).isoformat()} {ip}\n")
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
