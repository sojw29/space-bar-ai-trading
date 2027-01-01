"""Read-only context analysts. No retrieval, execution or directional votes."""
from collections import Counter
from datetime import datetime, timezone
import re

from agents.analysis_team import finding, unavailable, verified_outcome
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


NAMES = ("PULSE", "NOVA", "WHALE", "SECRETARY", "MEMORY")


def news_asset(text):
    """Read-only, compact Korean news requests. Never guess a ticker from a substring."""
    if not re.search(r"뉴스|기사|rss", text):
        return None
    # Allow only one named asset and a known question vocabulary. Unknown
    # tickers (including Korean names) must not produce the BTC summary.
    aliases = {"비트코인": "BTC", "bitcoin": "BTC", "이더리움": "ETH", "ethereum": "ETH",
               "ether": "ETH", "솔라나": "SOL", "solana": "SOL"}
    from agents.news_taxonomy_v128 import ASSETS
    aliases.update({symbol.lower(): symbol for symbol in ASSETS})
    terms = re.findall("|".join(aliases), text)
    rest = re.sub("|".join(aliases), "", text)
    rest = re.sub(r"pulse|오늘|어제|뉴스|기사|rss|제목|언급|관련|보도|출처|표본|집계|중복(?:제외)?|묶음|"
                  r"보안|규제|etf|가장|중요한|중요|근거|총|몇|얼마나|건수|건|개|수|있어|있나요|"
                  r"주요|브리핑|요약|정리|있었어|있었나요|어때|알려|보여줄래|보여|말해|물어봐|"
                  r"해줘|해주세요|해|주세요|줘|뭐야|이야|인가요|인지|야|지|였어|"
                  r"에게|에서|은|는|이|가|의|을|를|만|[?!？。.,·:]", "", rest)
    if rest or len(terms) > 1:
        return "UNSUPPORTED"
    return aliases[terms[0]] if terms else None


def _coverage(obs, *, published_on=None, asset=None):
    """Validate the complete feed before answer-only publication day and asset filters."""
    feed = obs["inputs"].get("news")
    if obs["status"] != "CURRENT" or not isinstance(feed, list):
        return None
    limit = 12
    if "rss" in obs["inputs"]:
        from agents.analysis_research_news import valid
        if not valid(obs):
            return None
        limit = 36
    cutoff = datetime.fromtimestamp(obs["asof_ms"] / 1000, timezone.utc)
    if not feed:
        return None
    # Each analyst starts in a fresh process. Keep RSS dependencies out of
    # the WHALE and MEMORY workers and out of rounds with no headlines.
    from agents.news_taxonomy_v128 import classify_article
    from agents.paper_room_news import FEEDS, MAX_AGE

    articles = {}
    for item in feed[:limit]:
        try:
            uid, title = item["article_id"], item["title"]
            published = datetime.fromisoformat(item["published_claim_utc"])
            received = datetime.fromisoformat(item["observed_at_utc"])
            if (not cutoff - MAX_AGE <= published <= received <= cutoff or item["source"] not in FEEDS
                    or not re.fullmatch("[0-9a-f]{64}", uid) or uid in articles
                    or not isinstance(title, str) or not title.strip() or len(title) > 500):
                continue
            labels = classify_article(dict(article_id=uid, title=title, topic="MACRO"))
            if (item["categories"] != labels["categories"]
                    or item["assets"] != labels["explicit_title_asset_mentions"]):
                continue
            # Group only within the requested date. A repost on the other
            # side of midnight must not absorb one of this day's mentions.
            if published_on is not None and published.astimezone(published_on.tzinfo).date() != published_on.date():
                continue
            if asset is not None and asset not in labels["explicit_title_asset_mentions"]:
                continue
            articles[uid] = dict(article_id=uid, title=title, source=item["source"],
                                 categories=labels["categories"], assets=labels["explicit_title_asset_mentions"],
                                 received=received.astimezone(timezone.utc))
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    if not articles:
        return None

    from agents.analysis_news import headline_lists
    from agents.news_event_clustering_v136 import cluster

    # V136 uses URL equality and receipt time. RSS IDs already hash canonical
    # URLs. The .invalid keys preserve equality only and are never fetched.
    records = [dict(article_id=uid, title=row["title"], url="https://rss.invalid/"+uid,
                    gdelt_seen_at_utc=row["received"].isoformat()) for uid, row in articles.items()]
    groups = cluster({"version": "V127.0", "articles": records})["clusters"]
    annotated, _ = headline_lists(list(articles.values()), limit=limit)
    by_id = {a["article_id"]: a for a in annotated}
    counts = Counter()
    for group in groups:
        members = [by_id[uid] for uid in group["article_ids"]]
        tags = {tag for row in members for tag in row["categories"]}
        counts.update(tags)
        counts["security"] += "EXCHANGE_SECURITY" in tags or any(a.get("risk_mentions") for a in members)
        counts["btc"] += any("BTC" in a["assets"] for a in members)
        counts["macro"] += bool(tags & {"MONETARY_POLICY", "INFLATION"})
    return dict(counts=counts, total=len(articles), groups=len(groups),
                sources=sorted({row["source"] for row in annotated}),
                macro_sources=sorted({row["source"] for row in annotated
                                      if set(row["categories"]) & {"MONETARY_POLICY", "INFLATION"}}),
                latest=max(row["received"] for row in annotated).isoformat())


def _pulse(news):
    if not news:
        return unavailable("기준 시각까지 수신한 최근 24시간의 검증 가능한 RSS 제목")
    n = news["counts"]
    repeated = news["total"] - news["groups"]
    return finding(
        f'기사 {news["total"]}건 중 중복 후보 {repeated}건을 묶었습니다. BTC 언급은 {n["btc"]}개 묶음입니다.',
        metrics=dict(source_count=len(news["sources"]), article_count=news["total"], cluster_count=news["groups"],
                     potentially_repeated_articles=repeated, btc_mentions=n["btc"], etf_mentions=n["ETF"],
                     security_mentions=n["security"], regulation_mentions=n["REGULATION"]),
        evidence=[f'{", ".join(news["sources"])} · 마지막 수신 {news["latest"]}',
                  f'60분 이내 같은 제목을 묶어 보안 {n["security"]}건, 규제 {n["REGULATION"]}건을 확인했습니다.'],
        counter=["제목은 의문문이나 부인 보도일 수 있고 같은 사건도 제목이 다르면 별개로 남습니다."],
        scenarios=["보안 관련 언급을 공식 공지와 우선 대조합니다." if n["security"] else
                   "새 보도가 들어오면 기존 제목과 중복 여부를 다시 확인합니다."],
        invalid_if=["제목 정정, 출처 변경 또는 24시간 집계 범위 이탈 시 재분류합니다."],
        uncertainty="영문 제목의 단어만 확인했습니다. 사건의 진위, 심리와 가격 영향은 미확인입니다.",
        family="NEWS")


def _nova(news):
    if not news or not news["counts"]["macro"]:
        return unavailable("기준 시각 이전의 통화정책·물가 발표 자료 또는 관련 기사")
    n = news["counts"]
    scenarios = []
    if n["MONETARY_POLICY"]:
        scenarios.append("공식 금리 결정과 시장 예상치의 차이가 확인되면 긴축·완화 가능성을 비교합니다.")
    if n["INFLATION"]:
        scenarios.append("물가 발표치가 예상치를 웃돌면 금리 상승 위험을, 밑돌면 완화 가능성을 검토합니다.")
    return finding(
        f'거시경제 관련 제목 {n["macro"]}개 묶음의 발표 원문 확인이 필요합니다.',
        metrics=dict(macro_clusters=n["macro"], monetary_policy=n["MONETARY_POLICY"], inflation=n["INFLATION"]),
        evidence=[f'중복 후보를 묶은 제목 {news["groups"]}개에서 통화정책 {n["MONETARY_POLICY"]}건, '
                  f'물가 {n["INFLATION"]}건을 분류했습니다. 두 분류는 겹칠 수 있습니다.',
                  f'관련 기사 출처 · {", ".join(news["macro_sources"])}'],
        counter=["기사 게시 시각과 공식 발표 시각은 다를 수 있습니다."], scenarios=scenarios,
        invalid_if=["공식 발표나 정정 자료가 확인되면 기사 분류와 대조합니다."],
        uncertainty="제목에서 금리·물가 수치나 시장 방향을 추정하지 않습니다.",
        missing=["공식 발표 시각·실측치·발표 전 예상치"], family="NEWS", status="PARTIAL")


def _ledger(obs):
    book = obs["inputs"].get("ledger")
    if obs["status"] != "CURRENT" or not isinstance(book, dict):
        return None
    from agents.analysis_team_controls import _check_book

    try:
        _check_book(book)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None
    return book


def _secretary(obs, news):
    book = _ledger(obs)
    if not book and not news:
        return unavailable("같은 마감 봉의 모의 원장 또는 수신 시각을 확인한 RSS")
    metrics, evidence, missing, tasks = {}, [], [], []
    if news:
        metrics["cluster_count"] = news["groups"]
        evidence.append(f'최근 24시간 수신분 중 {len(news["sources"])}개 매체의 제목 {news["groups"]}개 묶음을 검토했습니다.')
        if news["counts"]["security"]:
            tasks.append("보안 관련 기사와 공식 공지를 대조하세요.")
    else:
        missing.append("최근 RSS 수신 기록")
        tasks.append("뉴스 수신 상태를 확인하세요.")
    if book:
        metrics.update(equity=book["equity"], quantity=book["quantity"],
                       fills=book["buys"]+book["sells"], rejected=book["rejected"])
        evidence.append(f'동일 기준 봉의 모의 원장에 매수 {book["buys"]}건, 매도 {book["sells"]}건, '
                        f'거절 {book["rejected"]}건이 있습니다.')
        if book["rejected"]:
            tasks.append("모의 체결 거절 사유와 미결 상태를 대조하세요.")
    else:
        missing.append("같은 마감 봉과 대조된 모의 원장")
        tasks.append("모의 원장의 마감 시각과 잔고를 확인하세요.")
    return finding(" ".join(evidence), metrics=metrics, evidence=evidence, missing=missing,
                   counter=["집계에 없는 사건이나 미수신 기록은 확인할 수 없습니다."],
                   scenarios=tasks or ["다음 확정 봉에서 원장 변동과 새 기사를 검토하세요."],
                   invalid_if=["수신 상태 또는 마감 봉이 달라지면 브리핑을 갱신합니다."],
                   uncertainty="수신 자료만 집계하며 예약 업무의 실행 여부는 확인하지 않습니다.",
                   family="BRIEFING", status="PARTIAL" if missing else "OBSERVED")


def _memory(obs):
    from agents import analysis_entry_memory as entries
    from agents.analysis_audit_stats import coverage, valid_memory
    from agents.analysis_review_memory import describe, matches, valid as valid_review

    records = obs["inputs"].get("memory", [])
    if not isinstance(records, list):
        return unavailable("과거 기록의 형식을 검증할 수 없습니다.")
    cutoff = min(obs["asof_ms"], obs["close_ms"])
    fields = {"seq", "created_ms", "source", "close_ms", "symbol", "kind", "decision"}
    usable, audits, batches, reviews = {}, {}, {}, {}
    for row in records:
        has_entry = isinstance(row, dict) and "entry_order" in row
        if has_entry and (obs["status"] != "CURRENT" or not entries.valid(row, cutoff)
                          or row["symbol"] != obs["symbol"] or row["source"] != obs["source"]
                          or row.keys() - fields - {"entry_order", "outcome", "flat_before_cost"}):
            return unavailable("과거 매수 주문과 제출 기록이 일치하지 않습니다.", error=True)
        if isinstance(row, dict) and row.get("kind") == "REVIEW":
            if (obs["status"] != "CURRENT" or not valid_review(row, cutoff)
                    or row["symbol"] != obs["symbol"] or row["source"] != obs["source"]):
                continue
            if reviews.setdefault(row["seq"], row) != row:
                return unavailable("같은 검토 번호의 종료 기록이 충돌합니다.", error=True)
            continue
        if isinstance(row, dict) and row.get("kind") == "AUDIT":
            if (obs["status"] != "CURRENT" or not valid_memory(row, cutoff)
                    or row["symbol"] != obs["symbol"] or row["source"] != obs["source"]):
                continue
            # A single journal event can assess multiple original decisions.
            subject = row["subject_seq"]
            if (audits.setdefault(subject, row) != row
                    or batches.setdefault(row["seq"], row["created_ms"]) != row["created_ms"]):
                return unavailable("같은 회차의 평가 기록이 충돌해 재검증이 필요합니다.", error=True)
            continue
        if (not isinstance(row, dict)
                or row.keys() - fields - {"outcome", "entry_order", "flat_before_cost"} or not fields <= row.keys()
                or row["symbol"] != obs["symbol"] or row["source"] != obs["source"]
                or row["kind"] not in ("CONVENE", "RUN", "ASK", "SUBMIT")
                or row["decision"] not in (None, "LONG", "SHORT", "WAIT")
                or not all(type(row[k]) is int and row[k] > 0 for k in ("seq", "close_ms", "created_ms"))
                or row["close_ms"] % INTERVAL_MS or not row["close_ms"] <= row["created_ms"] < cutoff):
            continue
        if "outcome" in row and not verified_outcome(row, row["outcome"], cutoff):
            row = {k: v for k, v in row.items() if k != "outcome"}
        if "flat_before_cost" in row and (row["flat_before_cost"] is not True or not has_entry
                                          or "outcome" not in row or not entries.flat_before_cost(row["outcome"])):
            return unavailable("비용 전 손익과 청산 근거가 일치하지 않습니다.", error=True)
        if has_entry and "outcome" in row:
            order, settlement = row["entry_order"], row["outcome"]
            # Even a protective sell can only queue when the buy transition
            # is recorded. The already open bar cannot fill the sell.
            earliest_sale = (order["recorded_ms"] // INTERVAL_MS + 2) * INTERVAL_MS
            if (not order["filled"] or order["status"] in ("OPEN", "PARTIAL", "SETTLE_FIRST")
                    or order["event_seq"] >= settlement["sync_seq"]
                    or order["at_ms"] < settlement["opened_ms"]
                    or earliest_sale > settlement["closed_ms"]
                    or order["fees"] > settlement["fees"] + 1e-8):
                return unavailable("매수 주문과 전량 청산 기록이 일치하지 않습니다.", error=True)
        if row["seq"] in usable and usable[row["seq"]] != row:
            return unavailable("기록 순번이 충돌해 원장 재검증이 필요합니다.", error=True)
        usable[row["seq"]] = row
    if not usable and not audits and not reviews:
        return unavailable("기준 봉 마감 전에 생성된 동일 종목·출처의 과거 기록")
    if batches.keys() & (usable.keys() | audits.keys() | reviews.keys()):
        return unavailable("회의와 평가의 기록 순번이 충돌합니다.", error=True)
    links = set()
    if reviews:
        links = {r[k] for r in reviews.values() for k in ("initial_seq", "seq", "finish_seq")}
        if (len(links) != 3*len(reviews) or links & (usable.keys() | batches.keys())
                or len({r["current_regime"] for r in reviews.values()}) != 1):
            return unavailable("검토 기록의 참조 번호 또는 현재 시장 국면이 일치하지 않습니다.", error=True)
        for r in reviews.values():
            assessed = audits.get(r["seq"])
            original = audits.get(r["initial_seq"])
            if original and (original["subject_kind"] not in ("RESEARCH", "REVISE")
                             or original["published_ms"] > r["created_ms"]
                             or any(original[k] != r[k] for k in ("close_ms", "regime"))):
                return unavailable("초기 의견 평가와 위원회 검토가 일치하지 않습니다.", error=True)
            if r["finish_seq"] in audits or (assessed and not matches(r, assessed)):
                return unavailable("평가와 종료한 위원회 기록이 일치하지 않습니다.", error=True)
    for seq in audits.keys() & usable.keys():
        old, assessed = usable[seq], audits[seq]
        if (old["kind"] != assessed["subject_kind"] or old["close_ms"] != assessed["close_ms"]
                or old["created_ms"] != assessed["published_ms"] or old["decision"] != assessed["decision"]):
            return unavailable("평가와 원래 제출 의견이 일치하지 않습니다.", error=True)
    # An evaluated committee is a single decision even with two receipts.
    previous = sorted([*usable.values(), *audits.values(), *(r for k, r in reviews.items() if k not in audits)],
                      key=lambda r: (r["created_ms"], r["seq"], r.get("subject_seq", 0)))
    submitted = [r for r in previous if r["kind"] == "SUBMIT" and r["decision"] is not None]
    latest = (submitted or previous)[-1]
    close_count = len({r["close_ms"] for r in previous})
    close = datetime.fromtimestamp(latest["close_ms"]/1000, timezone.utc)
    created = datetime.fromtimestamp(latest["created_ms"]/1000, timezone.utc)
    evidence = [f'기록 {latest["seq"]}번 · {obs["source"]} {obs["symbol"]} · '
                f'봉 마감 {close:%Y-%m-%d %H:%M} UTC · 기록 시각 {created:%Y-%m-%d %H:%M:%S} UTC']
    if submitted:
        label = {"LONG": "상승", "SHORT": "하락", "WAIT": "관망"}[latest["decision"]]
        evidence.append(f'마지막으로 제출한 최종 의견은 {label}입니다.')
    metrics = dict(records=len(previous), closes=close_count, submissions=len(submitted), reference_seq=latest["seq"])
    summary = f'기존 기록 {len(previous)}건에서 서로 다른 마감 봉 {close_count}개를 확인했습니다.'
    if reviews:
        details, facts = describe(reviews, audits)
        metrics.update(details)
        evidence.extend(facts)
        summary += f' 종료한 15인 검토는 {len(reviews)}건입니다.'
    buys = [dict(row["entry_order"], submission=row["seq"], signal_ms=row["close_ms"])
            for row in submitted if "entry_order" in row]
    if buys:
        reserved = usable.keys() | audits.keys() | batches.keys() | links
        reserved.update(r["outcome"]["sync_seq"] for r in submitted if "outcome" in r)
        if len({r["seq"] for r in buys}) != len(buys) or any(r["seq"] in reserved for r in buys):
            return unavailable("매수 주문 번호가 다른 원장 기록과 충돌합니다.", error=True)
        entry = max(buys, key=lambda r: r["seq"])
        metrics.update(entry_count=len(buys), entry_last=entry)
        evidence.append(entries.describe(entry))
        summary += f' 기준 봉 마감 전 확인한 최근 모의 매수는 주문 #{entry["seq"]}입니다.'
    outcomes = [row["outcome"] for row in submitted if "outcome" in row]
    if outcomes:
        last = max(outcomes, key=lambda x: (x["closed_ms"], x["sync_seq"]))
        cost = last["fees"] + last["spread"] + last["slippage"]
        if usable[last["submission"]].get("flat_before_cost"):
            driver, why = "COST_LOSS", "비용 전 손익은 0에 가까우며 수수료와 가격 충격으로 손실이 났습니다."
        elif last["gross"] < 0:
            driver, why = "PRICE_LOSS", "가격 하락으로 비용 반영 전부터 손실이 났습니다."
        elif last["net"] < 0:
            driver, why = "COST_LOSS", "수수료와 가격 충격의 합계가 가격 변동 이익을 넘어 손실이 났습니다."
        elif last["net"] > 0:
            driver, why = "PRICE_GAIN", "가격 상승 이익이 비용을 넘었습니다."
        else:
            driver, why = "FLAT", "비용 반영 후 손익이 0입니다."
        metrics.update(paper_outcomes=len(outcomes), paper_last=dict(last, cost=cost, driver=driver))
        summary += f' 최근 개인 모의 청산은 회의 제출 {last["submission"]}번의 순손익 {last["net"]:+.8g} USDT입니다.'
        evidence.append(f'회의 제출 {last["submission"]}번 · 개인 모의 청산 기록 {last["sync_seq"]}번 · '
                        f'비용 전 {last["gross"]:+.8g}, 비용 {cost:.8g}, 비용 후 {last["net"]:+.8g} USDT. {why}')
    counter = ["같은 봉의 반복 기록을 독립적인 판단으로 집계할 수 없습니다."]
    if reviews:
        counter.append("종가·20봉·50봉 평균의 배열만 대조했습니다. 같은 국면이 같은 결과를 보장하지 않습니다.")
    if audits:
        windows, overlaps = coverage(audits.values())
        last = max(audits.values(), key=lambda r: (r["seq"], r["subject_seq"]))
        detail = dict(seq=last["subject_seq"], kind=last["subject_kind"], audit_seq=last["seq"],
                      recorded_ms=last["created_ms"], **{k: last[k] for k in (
                          "source", "close_ms", "decision", "regime", "start_ms", "end_ms", "change_pct")})
        metrics.update(audit_count=len(audits), audit_windows=windows, audit_overlaps=overlaps, audit_last=detail)
        label = {"OPINIONS": "독립 의견", "LONG": "상승", "SHORT": "하락", "WAIT": "관망",
                 "RISK_LIMIT": "위험 한도 초과", "HALTED": "중지", "MORE_ANALYSIS": "추가 분석",
                 "INSUFFICIENT": "자료 부족"}[last["decision"]]
        summary += f' 사후 평가 {len(audits)}건의 서로 다른 구간은 {windows}개입니다.'
        start = datetime.fromtimestamp(last["start_ms"]/1000, timezone.utc)
        end = datetime.fromtimestamp(last["end_ms"]/1000, timezone.utc)
        evidence.append(f'평가 기록 {last["seq"]}번 · 원본 {last["subject_seq"]}번({label}) 발표 후 '
                        f'{start:%Y-%m-%d %H:%M}~{end:%Y-%m-%d %H:%M} UTC에 완성된 5분봉 6개에서 '
                        f'BTC 가격이 {last["change_pct"]:+.5g}% 변했습니다.')
        counter.append(f'앞선 구간과 겹치는 구간은 {overlaps}개입니다. 표본 수와 중복을 감안해야 하며 '
                       '가격 변동을 개인 매매 손익으로 해석하거나 투표 가중치에 적용하지 않습니다.')
    scenario = ("이전 제출 의견의 근거와 현재 자료를 대조하세요." if submitted else
                "최종 제출 기록을 확인한 뒤 이전 회의와 비교하세요.")
    if reviews:
        scenario = "시장 국면이 같아도 현재 위험 한도와 자료 누락 여부를 다시 확인하세요."
    return finding(summary, metrics=metrics, evidence=evidence, counter=counter, scenarios=[scenario],
                   invalid_if=["기록 출처나 기준 시각이 달라지면 조회 범위를 다시 확인합니다."],
                   uncertainty="과거 의견만으로 이후 성과를 판단할 수 없습니다.", family="MEMORY")


def analyze(obs):
    name = obs["agent"]
    if name == "WHALE":
        return unavailable("출처·시각·이체량을 검증할 수 있는 온체인 자료")
    if name == "MEMORY":
        return _memory(obs)
    news = _coverage(obs)
    if name == "PULSE":
        return _pulse(news)
    if name == "NOVA":
        return _nova(news)
    if name == "SECRETARY":
        return _secretary(obs, news)
    raise ValueError("UNKNOWN_CONTEXT_AGENT")
