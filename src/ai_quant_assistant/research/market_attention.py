"""Display-only attention. Compare like-for-like observations, never fill absent sources."""

from statistics import fmean

from ai_quant_assistant.research.market_sentiment import is_statistical_concept, weighted_score

METRICS = (
    ("tweet7d", "近七日讨论", 35),
    ("follow7d", "本周新增关注", 20),
    ("search", "今日搜索热度", 15),
    ("popular", "人气榜上涨占比", 15),
    ("turnover", "流通市值换手率", 15),
)


def turnover(stocks):
    matched = [s for s in stocks.values() if (s.get("float_cap") or 0) > 0]
    if not matched or len(matched) < 0.90 * len(stocks):
        return None
    return 100 * sum(s["amount"] for s in matched) / sum(s["float_cap"] for s in matched)


def score_attention(raw, past, money):
    names, weights, values, reasons, counts = [], [], [], [], []
    for key, name, weight in METRICS:
        names.append(name)
        weights.append(weight)
        current = raw[key]
        history = [d["raw"][key] for d in past[-60:] if d["raw"].get(key) is not None]
        n = len(history)
        counts.append(n)
        reason = None
        value = None
        if current is None:
            reason = "流通市值覆盖不足 90%" if key == "turnover" else "未采集或无匹配样本"
        elif n < 20:
            reason = f"已积累 {n}/20 次"
        else:
            value = 100 * sum(x < current for x in history) / n
        reasons.append(reason)
        values.append(value)
    score, parts, weight = weighted_score(names, weights, values, reasons)
    for (key, _, _), part, count in zip(METRICS, parts, counts, strict=True):
        part.update(key=key, value=raw[key], samples=count)
    quadrant = None
    if score is not None and money is not None:
        if money >= 50:
            quadrant = "亢奋" if score >= 50 else "温和上行"
        else:
            quadrant = "恐慌 / 分歧" if score >= 50 else "冰点"
    return dict(
        label="热情度",
        score=score,
        weight=weight,
        parts=parts,
        quadrant=quadrant,
        status="ready" if score is not None else "insufficient",
        note="历史不足 20 次的指标暂不计分，有效权重满 60% 后显示总分。",
        raw=raw,
    )


def calculate_attention(rows, extra, feeds, sentiment, past):
    stocks = {r["key"]: r for r in rows if r["kind"] == "stock"}
    ranks = sentiment.get("ranks") or {}
    popular = ranks.keys() & stocks.keys()
    raw = {
        k: sum(feeds[k].values()) if feeds.get(k) else None
        for k in ("tweet7d", "follow7d", "search")
    }
    raw.update(
        popular=100 * sum(stocks[c]["change"] > 0 for c in popular) / len(popular)
        if popular
        else None,
        turnover=sentiment.get("turnover"),
    )
    summary = score_attention(raw, past, sentiment["score"])
    total = sum(s["amount"] for s in stocks.values())
    tweets = feeds.get("tweet7d", {})
    boards = []
    shares = {}
    for row in [*rows, *extra]:
        if row["kind"] not in ("concept", "industry"):
            continue
        kind, key, name = row["kind"], row["key"], row["name"]
        if key in shares or (kind == "concept" and is_statistical_concept(name)):
            continue
        codes = stocks.keys() & set(row.get("members") or ())
        if not codes:
            continue
        amount = sum(stocks[c]["amount"] for c in codes)
        portion = amount / total if total else None
        share = sum(tweets.get(c, 0) for c in codes) / raw["tweet7d"] if raw["tweet7d"] else None
        shares[key] = share
        previous = [d["shares"].get(key) for d in past[-5:]]
        mean = fmean(previous) if len(previous) == 5 and None not in previous else None
        boards.append(
            dict(
                key=key,
                kind=kind,
                name=name,
                count=len(codes),
                share=share,
                amount_share=portion,
                excess=share / portion if portion and share is not None else None,
                warming=share / mean if mean and share is not None else None,
                popular=len(codes.intersection(ranks)) if ranks else None,
                surge=len(codes.intersection(feeds["surge"])) if feeds.get("surge") else None,
                search=len(codes.intersection(feeds["search"])) if feeds.get("search") else None,
            )
        )
    return summary, shares, boards
