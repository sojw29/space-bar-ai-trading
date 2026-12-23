"""Check headline evidence from committed observations, with no feed or market calls."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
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
        self.coverage = Counter()
        self.healthy = []
        self.last_change = None
        self.newest_claim = None
        self._close = None
        self._observed = None
        self._lists = {}
        self._runs = {}
        self._labels = {}

    def _track_lists(self, listings, close, observed):
        """Only consecutive, complete source snapshots can extend the same list."""
        consecutive = self._close is not None and close-self._close==timedelta(milliseconds=INTERVAL_MS)
        runs = {}
        for key in self.healthy:
            entries = listings[key]
            start, count, edits = observed, 1, 0
            if consecutive and key in self._lists and entries.keys()==self._lists[key].keys():
                start, count, edits = self._runs[key]
                count += 1
                edits += int(entries!=self._lists[key])
            runs[key] = start, count, edits
        self._close = close
        self._lists = {key:listings[key] for key in self.healthy}
        self._runs = runs
        self._observed = observed

    def _source_runs(self):
        return {key:{"articles":len(self._lists[key]),"observations":count,
                     "start_utc":start.astimezone(timezone.utc).isoformat(),
                     "elapsed_seconds":int((self._observed-start).total_seconds()),
                     "claim_changes":edits,
                     "newest_claim_age_seconds":int((self._observed-max(self._lists[key].values())).total_seconds())}
                for key,(start,count,edits) in self._runs.items()}

    def append(self, news, earliest, observed):
        states = source_states(news["sources"])
        degraded = any(value != "OK" for value in states.values())
        if (news["degraded"] is not degraded or news["headline_only"] is not True
                or news["used_for_decisions"] is not False or not isinstance(news["articles"], list)
                or len(news["articles"]) > len(states) * 100):
            raise ValueError("INVALID_NEWS_EVIDENCE")
        latest, revisions = [], 0
        sightings, labels = {}, {}
        listings = {key:{} for key in states}
        categories, counts = Counter(), Counter()
        for article in news["articles"]:
            source, uid, title = article["source"], article["article_id"], article["title"]
            if (source not in states or uid in sightings or not re.fullmatch("[0-9a-f]{64}", uid)
                    or not isinstance(title, str) or not title.strip() or len(title) > 500):
                raise ValueError("INVALID_NEWS_ARTICLE")
            received = datetime.fromisoformat(article["observed_at_utc"])
            published = datetime.fromisoformat(article["published_claim_utc"])
            if (received.utcoffset() != timedelta(0) or published.utcoffset() != timedelta(0)
                    or not earliest <= received <= observed
                    or not timedelta(0) <= received - published <= MAX_AGE):
                raise ValueError("INVALID_NEWS_TIME")
            # Reuse only the classifier output for the exact same input in
            # the preceding observation. Never trust labels from the ledger.
            key = (source, uid, title)
            expected = self._labels.get(key)
            if expected is None:
                result = classify_article({"title": title, "article_id": uid, "topic": "MACRO"})
                expected = result["categories"], result["explicit_title_asset_mentions"]
            if expected != (article["categories"], article["assets"]):
                raise ValueError("INVALID_NEWS_LABEL")
            labels[key] = expected
            categories.update(article["categories"])
            counts[source] += 1

            signature = sha256(title.encode()).digest()
            listings[source][uid,signature] = published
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
                    revisions += 1
            sightings[uid] = (source, signature, first, changed)
            latest.append({**article, "first_seen_utc": first, "title_since_utc": changed,
                           "change": state})
        if (dict(categories) != news["categories"]
                or any(type(count) is not int for count in news["categories"].values())):
            raise ValueError("INVALID_NEWS_COUNTS")
        for key, status in states.items():
            record = news["sources"][key]
            if ((status in ("OK", "PARTIAL")) != bool(counts[key])
                    or counts[key]+record.get("invalid", 0)+record.get("stale", 0) > 100):
                raise ValueError("INVALID_SOURCE_COVERAGE")

        # Publish only a fully checked snapshot. Dropping absent entries
        # bounds the cache to one feed batch and isolates separate audits.
        self._labels = labels
        self.seen.update(sightings)
        self.latest = latest
        self.revisions += revisions
        self.no_coverage += int(not latest)
        self.backup_uses += int(BACKUP in states)
        for key, status in states.items():
            stats = self.sources.setdefault(key, {"observations": 0, "ok": 0, "last_ok_utc": None})
            stats["observations"] += 1
            if status == "OK":
                stats["ok"] += 1
                stats["last_ok_utc"] = observed.isoformat()
        # Count committed snapshots once. A duplicate poll may report new
        # availability, but it cannot replace or refresh this article set.
        self.healthy = sorted(key for key,status in states.items() if status=="OK")
        self._track_lists(listings,earliest,observed)
        self.coverage[len(self.healthy)] += 1
        self.coverage["backup_only"] += int(self.healthy == [BACKUP])
        changes = [datetime.fromisoformat(a["observed_at_utc"]) for a in self.latest
                   if a["change"] != "REPEATED"]
        if changes:
            self.last_change = max(changes).isoformat()
        newest = max((datetime.fromisoformat(a["published_claim_utc"]) for a in self.latest),
                     default=None)
        self.newest_claim = newest.isoformat() if newest is not None else None
        # Show recently changed titles first. Publisher timestamps are only claims.
        self.latest.sort(key=lambda a: datetime.fromisoformat(a["title_since_utc"]), reverse=True)

    def report(self):
        return {"distinct_articles": len(self.seen), "title_revisions": self.revisions,
                "observations_without_articles": self.no_coverage,
                "backup_observations": self.backup_uses, "sources": self.sources,
                "coverage": {"without_healthy":self.coverage[0],
                             "one_healthy":self.coverage[1],
                             "multiple_healthy":sum(self.coverage[n] for n in range(2,len(FEEDS)+1)),
                             "backup_only":self.coverage["backup_only"],
                             "latest_healthy_sources":self.healthy,
                             "source_runs":self._source_runs(),
                             "last_new_or_revised_utc":self.last_change,
                             "latest_publication_claim_utc":self.newest_claim},
                "latest_articles": len(self.latest),
                "latest_new": sum(a["change"] == "NEW" for a in self.latest),
                "latest_revised": sum(a["change"] == "REVISED" for a in self.latest),
                "used_for_decisions": False}

    def comparison_sample(self):
        """Use only the current committed list, without publisher or receipt times."""
        titles = {(a["source"],a["article_id"]):self.seen[a["article_id"]][1] for a in self.latest}
        btc = {(a["source"],a["article_id"]) for a in self.latest if "BTC" in a["assets"]}
        return frozenset(self.healthy),titles,btc


def news_overlap(stamps, primary, reference):
    """Compare the direct price pairs without sharing article identities or text."""
    if not stamps:
        raise ValueError("NO_PAIRED_NEWS_SLOTS")
    covered = backup = same = empty = btc_differences = source_differences = 0
    last_difference = None
    for stamp in stamps:
        sources,left,btc_left = primary[stamp]
        other,right,btc_right = reference[stamp]
        covered += int(bool(sources and other))
        backup += int(sources==other=={BACKUP})
        source_differences += int(sources!=other)
        if not left and not right:
            empty += 1
        elif left==right:
            same += 1
        else:
            last_difference = stamp
        if btc_left!=btc_right or any(left[k]!=right[k] for k in btc_left):
            btc_differences += 1

    # The final pair is the current direct observation on both sides.
    # Count a shared URL with a changed title once.
    common = left.keys() & right.keys()
    matching = {k for k in common if left[k]==right[k]}
    return {"both_covered":covered, "both_backup_only":backup,
            "different_healthy_sources":source_differences,
            "matching_lists":same, "both_empty":empty, "different_lists":len(stamps)-same-empty,
            "different_btc_lists":btc_differences, "last_difference_ms":last_difference,
            "latest":{"matching":len(matching), "different_titles":len(common)-len(matching),
                      "primary_only":len(left)-len(common), "reference_only":len(right)-len(common),
                      "primary_btc":len(btc_left), "reference_btc":len(btc_right),
                      "matching_btc":len(matching & btc_left & btc_right)}}


class BitcoinWindows:
    """Descriptive BTC moves after the first explicit mention per URL."""

    def __init__(self):
        self.mentioned = set()
        self.groups = []

    def observe(self, index, observed, articles):
        fresh = []
        for article in articles:
            uid = article["article_id"]
            if "BTC" in article["assets"] and uid not in self.mentioned:
                self.mentioned.add(uid)
                fresh.append(article)
        if fresh:
            self.groups.append((index, observed, len(fresh), fresh[0]))
            self.groups = self.groups[-3:]

    def report(self, bars, direct):
        from agents.news_market_event_study_v129 import HORIZONS_MIN

        groups = []
        for index, observed, count, article in reversed(self.groups):
            # At receipt of closed bar i, the open at i+1 has already passed.
            start = index + 2
            start_ms = bars[index]["timestamp_ms"] + 2*INTERVAL_MS
            if index not in direct or observed.timestamp()*1000 >= start_ms:
                raise ValueError("INVALID_HEADLINE_WINDOW")
            moves = []
            for minutes in HORIZONS_MIN:
                length, remainder = divmod(minutes*60_000,INTERVAL_MS)
                if not length or remainder:
                    raise ValueError("INVALID_HEADLINE_HORIZON")
                end = start + length - 1
                change = None
                if any(i not in direct for i in range(index+1,min(end+1,len(bars)))):
                    status = "GAP"
                elif end >= len(bars):
                    status = "PENDING"
                else:
                    status = "OBSERVED"
                    change = 100*(bars[end]["close"]/bars[start]["open"]-1)
                moves.append({"minutes":minutes,"status":status,"move_pct":change})
            groups.append({"observed_utc":observed.isoformat(),"start_ms":start_ms,
                           "articles":count,"sample_title":article["title"],
                           "sample_source":article["source"],"moves":moves})
        return {"groups":groups, "distinct_urls":len(self.mentioned),
                "used_for_decisions":False, "causal_effect_verified":False}
