"""Check headline evidence from committed observations, with no feed or market calls."""
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
import re

from agents.news_taxonomy_v128 import classify_article
from agents.paper_room_news import BACKUP, FEEDS, MAX_AGE, PRIMARY

STATUSES = {"OK", "PARTIAL", "INVALID", "STALE", "EMPTY", "UNAVAILABLE"}


def source_states(raw):
    """Original two-source sessions remain readable even when degraded."""
    if not isinstance(raw, dict) or set(raw) not in (set(PRIMARY), set(FEEDS)):
        raise ValueError("INVALID_POLL_SOURCES")
    states = {}
    for feed, record in raw.items():
        if not isinstance(record, dict) or record.get("status") not in STATUSES:
            raise ValueError("INVALID_POLL_NEWS")
        status = states[feed] = record["status"]
        if set(record) == {"status"} and status in ("INVALID", "UNAVAILABLE"):
            continue
        if (set(record) != {"status", "stale", "invalid"} or status == "UNAVAILABLE"
                or any(type(record[k]) is not int or not 0 <= record[k] <= 100
                       for k in ("stale", "invalid"))
                or record["stale"] + record["invalid"] > 100
                or (status == "STALE" and not record["stale"])
                or (status == "EMPTY" and record["stale"])
                or (status != "PARTIAL" and bool(record["invalid"]) != (status == "INVALID"))):
            raise ValueError("INVALID_POLL_NEWS")
    if BACKUP in states and all(states[key] == "OK" for key in PRIMARY):
        raise ValueError("UNEXPECTED_BACKUP")
    return states


class NewsHistory:
    """Rebuild first sightings per canonical URL and revisions per title in session order."""

    def __init__(self):
        self.seen = {}
        self.revisions = self.no_coverage = self.backup_uses = 0
        self.latest = []
        self.sources = {}

    def append(self, news, earliest, observed):
        states = source_states(news["sources"])
        degraded = any(value != "OK" for value in states.values())
        if (news["degraded"] is not degraded or news["headline_only"] is not True
                or news["used_for_decisions"] is not False or not isinstance(news["articles"], list)
                or len(news["articles"]) > len(states) * 100):
            raise ValueError("INVALID_NEWS_EVIDENCE")
        self.latest = []
        ids = set()
        categories, counts = Counter(), Counter()
        for article in news["articles"]:
            source, uid, title = article["source"], article["article_id"], article["title"]
            if (source not in states or uid in ids or not re.fullmatch("[0-9a-f]{64}", uid)
                    or not isinstance(title, str) or not title.strip() or len(title) > 500):
                raise ValueError("INVALID_NEWS_ARTICLE")
            ids.add(uid)
            received = datetime.fromisoformat(article["observed_at_utc"])
            published = datetime.fromisoformat(article["published_claim_utc"])
            if (received.utcoffset() != timedelta(0) or published.utcoffset() != timedelta(0)
                    or not earliest <= received <= observed
                    or not timedelta(0) <= received - published <= MAX_AGE):
                raise ValueError("INVALID_NEWS_TIME")
            labels = classify_article({"title": title, "article_id": uid, "topic": "MACRO"})
            if (labels["categories"] != article["categories"]
                    or labels["explicit_title_asset_mentions"] != article["assets"]):
                raise ValueError("INVALID_NEWS_LABEL")
            categories.update(article["categories"])
            counts[source] += 1

            signature = sha256(title.encode()).digest()
            first = changed = article["observed_at_utc"]
            state = "NEW"
            if uid in self.seen:
                previous_source, previous_title, first, previous_change = self.seen[uid]
                if previous_source != source:
                    raise ValueError("NEWS_SOURCE_CHANGED")
                if previous_title == signature:
                    state, changed = "REPEATED", previous_change
                else:
                    state = "REVISED"
                    self.revisions += 1
            self.seen[uid] = (source, signature, first, changed)
            self.latest.append({**article, "first_seen_utc": first, "title_since_utc": changed,
                                "change": state})
        if dict(categories) != news["categories"]:
            raise ValueError("INVALID_NEWS_COUNTS")
        self.no_coverage += int(not self.latest)
        self.backup_uses += int(BACKUP in states)
        for key, status in states.items():
            record = news["sources"][key]
            if ((status in ("OK", "PARTIAL")) != bool(counts[key])
                    or counts[key]+record.get("invalid", 0)+record.get("stale", 0) > 100):
                raise ValueError("INVALID_SOURCE_COVERAGE")
            stats = self.sources.setdefault(key, {"observations": 0, "ok": 0, "last_ok_utc": None})
            stats["observations"] += 1
            if status == "OK":
                stats["ok"] += 1
                stats["last_ok_utc"] = observed.isoformat()
        # Show recently changed titles first. Publisher timestamps are only claims.
        self.latest.sort(key=lambda a: datetime.fromisoformat(a["title_since_utc"]), reverse=True)

    def report(self):
        return {"distinct_articles": len(self.seen), "title_revisions": self.revisions,
                "observations_without_articles": self.no_coverage,
                "backup_observations": self.backup_uses, "sources": self.sources,
                "latest_articles": len(self.latest),
                "latest_new": sum(a["change"] == "NEW" for a in self.latest),
                "latest_revised": sum(a["change"] == "REVISED" for a in self.latest),
                "used_for_decisions": False}
