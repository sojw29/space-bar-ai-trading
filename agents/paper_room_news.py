"""Read-only headline context for the paper observer. Never an input to fills."""
from collections import Counter
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from agents.news_taxonomy_v128 import classify_article
from agents.ohlcv_indicators_v225 import NoMarketRedirect

PRIMARY = ("coindesk", "cointelegraph")
BACKUP = "theblock"
FEEDS = {
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "cointelegraph": "https://cointelegraph.com/rss",
    BACKUP: "https://www.theblock.co/rss.xml",
}
MAX_BYTES = 512_000
MAX_AGE = timedelta(hours=24)


def fetch_rss(source):
    request = Request(FEEDS[source], headers={"User-Agent": "SPACE-BAR-Research/1.0"})
    with build_opener(NoMarketRedirect()).open(request, timeout=10) as response:
        return response.read(MAX_BYTES + 1)


def parse_rss(source, raw, observed):
    if observed.tzinfo is None or not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("INVALID_FEED")
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("INVALID_FEED_XML")
    channel = ElementTree.fromstring(text).find("channel")
    if channel is None:
        raise ValueError("MISSING_CHANNEL")
    host = urlsplit(FEEDS[source]).hostname.removeprefix("www.")
    items = channel.findall("item")
    records = {}
    invalid = stale = 0
    for item in items[:100]:
        title = " ".join(item.findtext("title", "").split())[:500]
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
            if published is None or published.tzinfo is None:
                raise ValueError("INVALID_PUBLICATION_TIME")
            published = published.astimezone(timezone.utc)
            link = urlsplit(item.findtext("link", "").strip())
            if (not title or published > observed
                    or link.scheme != "https" or link.hostname not in (host, "www."+host)
                    or link.username is not None or link.password is not None
                    or link.port not in (None,443) or not link.path.strip("/")):
                raise ValueError("INVALID_HEADLINE")
        except (ValueError, TypeError, OverflowError, IndexError):
            invalid += 1
            continue
        if observed - published > MAX_AGE:
            stale += 1
            continue
        canonical = "https://" + host + link.path.rstrip("/")
        uid = sha256(canonical.encode()).hexdigest()
        # General crypto RSS has no asset-specific query. Only explicit mentions
        # and categories are retained from V128, never its input topic.
        labels = classify_article({"article_id": uid, "title": title, "topic": "MACRO"})
        records.setdefault(uid, {
            "article_id": uid, "source": source, "title": title,
            "published_claim_utc": published.astimezone(timezone.utc).isoformat(),
            "observed_at_utc": observed.astimezone(timezone.utc).isoformat(),
            "assets": labels["explicit_title_asset_mentions"],
            "categories": labels["categories"],
        })
    status = ("PARTIAL" if invalid or len(items) > 100 else "OK") if records else (
        "INVALID" if invalid else "STALE" if stale else "EMPTY")
    return {"status": status, "invalid": invalid, "stale": stale, "articles": list(records.values())}


def collect_news(*, fetch=fetch_rss, clock, before_fetch=None):
    sources, articles = {}, []
    for source in (*PRIMARY, BACKUP):
        if source == BACKUP and all(sources[key]["status"] == "OK" for key in PRIMARY):
            break
        # A failed request has no receipt timestamp. Check the deadline
        # before each new request, outside the feed error handler.
        if before_fetch is not None:
            before_fetch()
        try:
            raw = fetch(source)
        except (OSError, HTTPException, TimeoutError):
            sources[source] = {"status": "UNAVAILABLE"}
            continue
        observed = clock()
        try:
            result = parse_rss(source, raw, observed)
        except (ValueError, ElementTree.ParseError):
            sources[source] = {"status": "INVALID"}
            continue
        articles.extend(result.pop("articles"))
        sources[source] = result
    articles.sort(key=lambda item: item["published_claim_utc"], reverse=True)
    counts = Counter(label for item in articles for label in item["categories"])
    return {"sources": sources, "articles": articles, "categories": dict(counts),
            "degraded": any(s["status"] != "OK" for s in sources.values()),
            "headline_only": True, "used_for_decisions": False}
