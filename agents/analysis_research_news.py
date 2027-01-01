"""Bounded RSS receipts for new private research frames. No retrieval or votes."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re

from agents.analysis_news import headline_lists
from agents.analysis_team import unavailable
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.news_taxonomy_v128 import classify_article
from agents.paper_room_news import FEEDS, MAX_AGE, PRIMARY
from agents.paper_room_news_health import STATUSES, source_states


_HEALTH = {"checked", "sources", "accepted"}
_UNCHECKED = ("PENDING", "DELAYED", "UNAVAILABLE")
_FIELDS = {"status", "sources", "accepted", "checked_ms", "general_count", "topic_count"}
_ARTICLE = ("source", "article_id", "title", "published_claim_utc", "observed_at_utc", "assets", "categories")
_REASONS = {
    "PENDING": "RSS 수신 대기 · 최초 수집 확인 필요",
    "PARTIAL": "RSS 일부 수신",
    "DELAYED": "RSS 수신 지연 · 다음 정시 수신분 확인 필요",
    "UNAVAILABLE": "RSS 수신 실패 · 자료원 연결 확인 필요",
    "EMPTY": "RSS 유효 기사 없음 · 최근 24시간 발행분 확인 필요",
    "INVALID": "RSS 자료 검증 실패 · 출처와 수신 시각 재확인 필요",
}
_ERRORS = (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError)


def _require(value):
    if not value:
        raise ValueError("INVALID_RESEARCH_NEWS")


def _utc(text):
    _require(type(text) is str and len(text) <= 40)
    value = datetime.fromisoformat(text)
    _require(value.utcoffset() == timedelta(0))
    return value


def _unchecked(status):
    """A worker state, with no completed poll or measured article counts."""
    return dict(status=status, checked_ms=None, sources={}, accepted={}, general_count=None, topic_count=None)


def _validate(receipt, rows, cutoff):
    """Validate the compact receipt again inside a worker before counting titles."""
    _require(type(receipt) is dict and receipt.keys() == _FIELDS and type(rows) is list)
    status, checked = receipt["status"], receipt["checked_ms"]
    if checked is None:
        _require(status in _UNCHECKED and receipt == _unchecked(status) and not rows)
        return
    sources, accepted = receipt["sources"], receipt["accepted"]
    general, extra = receipt["general_count"], receipt["topic_count"]
    _require(type(checked) is int and 0 < checked <= cutoff
             and type(general) is int and 0 <= general <= 12
             and type(extra) is int and 0 <= extra <= 24 and len(rows) == general+extra
             and type(sources) is dict and type(accepted) is dict
             and set(sources) in (set(PRIMARY), set(FEEDS)) and sources.keys() == accepted.keys())
    for source, state in sources.items():
        count = accepted[source]
        _require(state in STATUSES and type(count) is int and 0 <= count <= 100
                 and (count > 0) == (state in ("OK", "PARTIAL")))
    if status in ("EMPTY", "DELAYED", "UNAVAILABLE"):
        _require(not rows)
        return
    _require(status in ("OK", "PARTIAL") and cutoff-checked < INTERVAL_MS
             and (status == "OK") == all(s == "OK" for s in sources.values())
             and general > 0 and (not extra or general == 12))

    now = datetime.fromtimestamp(cutoff/1000, timezone.utc)
    counts, seen = Counter(), set()
    latest = now
    for row in rows:
        _require(type(row) is dict and row.keys() == set(_ARTICLE))
        source, uid, title = row["source"], row["article_id"], row["title"]
        published, received = _utc(row["published_claim_utc"]), _utc(row["observed_at_utc"])
        _require(source in sources and type(uid) is str and re.fullmatch("[0-9a-f]{64}", uid) and uid not in seen
                 and type(title) is str and title.strip() and len(title) <= 500 and title.encode("utf-8")
                 and now-MAX_AGE <= published <= received <= now and published <= latest
                 and 0 <= checked-int(received.timestamp()*1000) <= INTERVAL_MS)
        seen.add(uid)
        latest = published
        counts[source] += 1
        labels = classify_article(dict(article_id=uid, title=title, topic="MACRO"))
        _require(counts[source] <= accepted[source] and row["categories"] == labels["categories"]
                 and row["assets"] == labels["explicit_title_asset_mentions"])
    # The extra slice is the union of the BTC and risk filters. Ignore any
    # supplied mention labels and recompute the matches and both caps.
    _, topics = headline_lists(rows)
    _require([r["article_id"] for r in topics] == [r["article_id"] for r in rows[general:]])


def attach(frozen, report):
    """Distinguish collector state from verified receipts and legacy title-only inputs."""
    health = report.get("news_health")
    if frozen["status"] != "CURRENT" or frozen["source"] != "BYBIT" or type(health) is not dict:
        return
    inputs, cutoff = frozen["inputs"], frozen["asof_ms"]
    if not _HEALTH.intersection(health):
        if health.keys() == {"status"} and health["status"] in _UNCHECKED:
            inputs.update(news=[], rss=_unchecked(health["status"]))
        return
    try:
        checked = _utc(health["checked"])
        _require(checked <= datetime.fromisoformat(report["asof"]))
        stamp = int(checked.timestamp()*1000)
        status, sources, accepted = health["status"], health["sources"], health["accepted"]
        rows, general = [], 0
        # A failed fetch may leave a healthy-looking earlier feed in the
        # dashboard cache. Never pass its titles to these analysts.
        if status in ("OK", "PARTIAL", "EMPTY"):
            feed = report["news"]
            _require(source_states(feed["sources"]) == sources and _utc(feed["observed"]) == checked
                     and feed["degraded"] is any(s != "OK" for s in sources.values()))
            # Match NewsHistory.append before dropping the per-source diagnostics.
            for source, record in feed["sources"].items():
                _require(accepted[source] + record.get("invalid", 0) + record.get("stale", 0) <= 100)
            if cutoff-stamp >= INTERVAL_MS:
                status = "DELAYED"
            else:
                main, topics = feed["articles"], feed["topic_articles"]
                _require(type(main) is list and type(topics) is list and len(main) <= 12 and len(topics) <= 24)
                general = len(main)
                rows = [{k: row[k] for k in _ARTICLE} for row in main+topics]
                _require((status == "EMPTY") == (not rows))
                _require(all(_utc(row["observed_at_utc"]) <= checked for row in rows))
        receipt = dict(status=status, checked_ms=stamp, sources=sources.copy(), accepted=accepted.copy(),
                       general_count=general, topic_count=len(rows)-general)
        _validate(receipt, rows, cutoff)
    except _ERRORS:
        rows = []
        receipt = dict(status="INVALID", checked_ms=None, sources={}, accepted={}, general_count=0, topic_count=0)
    inputs.update(news=deepcopy(rows), rss=receipt)


def valid(obs):
    try:
        inputs, close, asof = obs["inputs"], obs["close_ms"], obs["asof_ms"]
        _require(obs["source"] == "BYBIT" and obs["symbol"] == "BTCUSDT" and obs["status"] == "CURRENT"
                 and type(asof) is int and type(close) is int and close > 0 and not close % INTERVAL_MS
                 and close <= asof < close + INTERVAL_MS)
        _validate(inputs["rss"], inputs["news"], obs["asof_ms"])
        return True
    except _ERRORS:
        return False


def calculate(obs, base):
    """Describe measured coverage without exposing external text or asserting sentiment."""
    if ("rss" not in obs["inputs"] or obs["agent"] not in ("PULSE", "NOVA", "SECRETARY")
            or obs["status"] != "CURRENT" or base["status"] == "ERROR"):
        return base
    rss = obs["inputs"]["rss"]
    if not valid(obs):
        # An invalid news supplement cannot erase a separately verified
        # ledger or NY Fed pair. _coverage already excludes these headlines.
        if base["family"] not in ("BRIEFING", "MACRO"):
            return unavailable(_REASONS["INVALID"])
        return dict(base, status="PARTIAL", missing=[*base["missing"], _REASONS["INVALID"]])
    status = rss["status"]
    reason = _REASONS.get(status)
    if status == "PARTIAL":
        reason += " · " + ", ".join(sorted(k for k, v in rss["sources"].items() if v != "OK"))
    if base["status"] == "INSUFFICIENT":
        return unavailable(reason) if reason else base
    if rss["checked_ms"] is None:
        return dict(base, status="PARTIAL", metrics=dict(base["metrics"], rss_status=status),
                    missing=[*base["missing"], reason])
    accepted = sum(rss["accepted"].values())
    general, topics = rss["general_count"], rss["topic_count"]
    metrics = dict(base["metrics"], rss_status=status, rss_checked_ms=rss["checked_ms"],
                   rss_general=general, rss_topics=topics, rss_accepted=accepted)
    evidence = list(base["evidence"])
    if general:
        evidence.append(f"RSS 수신 {accepted}건 중 일반 {general}건과 별도 주제 {topics}건을 검토했습니다.")
    missing = [*base["missing"], reason] if reason else base["missing"]
    return dict(base, metrics=metrics, missing=missing, evidence=evidence,
                status="PARTIAL" if missing else "OBSERVED")
