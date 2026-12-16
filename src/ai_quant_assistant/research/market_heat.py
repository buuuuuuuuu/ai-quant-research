"""End-of-day heat v1. All percentages below are in percentage points."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from statistics import fmean

WEIGHTS = (25, 20, 20, 15, 10, 10)
NAMES = ("交易活跃度", "相对市场强度", "板块联动性", "涨停与连板", "持续性", "市场关注度")


def score(values, reasons):
    """Round to hundredths only at the display boundary; apportion residual cents."""
    valid = [i for i, v in enumerate(values) if v is not None]
    weight = sum(WEIGHTS[i] for i in valid)
    parts = []
    for name, w, value, reason in zip(NAMES, WEIGHTS, values, reasons, strict=True):
        raw = None if value is None else round(max(0.0, min(100.0, value)), 2)
        parts.append(dict(name=name, weight=w, raw=raw, points=None, reason=reason))
    # Relative performance and breadth must be known even in cold start.
    if weight < 40 or 1 not in valid or 2 not in valid:
        return None, parts, weight
    exact = {i: Decimal(str(parts[i]["raw"])) * WEIGHTS[i] * 100 / weight for i in valid}
    cents = {i: int(v) for i, v in exact.items()}
    total = int(sum(exact.values()).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    order = sorted(valid, key=lambda i: exact[i] - cents[i], reverse=True)
    for i in order[: total - sum(cents.values())]:
        cents[i] += 1
    for i in valid:
        parts[i]["points"] = cents[i] / 100
    return total / 100, parts, weight


def compute(snapshot, past):
    """past holds at most 20 earlier snapshot days, oldest first. No forward fill."""
    stocks = snapshot["stocks"]
    benchmark = snapshot["benchmark"]
    pool, down, ranks = snapshot["up"], snapshot["down"], snapshot["ranks"]
    industries = defaultdict(list)
    for code, stock in stocks.items():
        if stock["industry"]:
            industries[stock["industry"]].append(code)
    groups = [("market", "market", "市场情绪", list(stocks))]
    groups.extend(("industry", "i:" + name, name, members) for name, members in industries.items())
    groups.extend(
        ("concept", code, item["name"], item["members"])
        for code, item in snapshot["concepts"].items()
    )
    groups.extend(("stock", code, stock["name"], [code]) for code, stock in stocks.items())
    counts = {
        name: sum(stocks[c]["change"] > 0 for c in codes) for name, codes in industries.items()
    }
    rows = {}
    for kind, key, name, members in groups:
        n = len(members)
        if not n:
            continue
        amount = sum(stocks[c]["amount"] for c in members)
        change = fmean(stocks[c]["change"] for c in members)
        adv = sum(stocks[c]["change"] > 0 for c in members)
        dec = sum(stocks[c]["change"] < 0 for c in members)
        excess = round(change - benchmark, 6)
        earlier = [day[key] for day in past[-20:] if key in day]
        amounts = [v["amount"] for v in earlier]
        activity = None
        activity_note = f"成交 {amount:,.0f} 元。缺少此前快照，无法比较。"
        if amounts and (avg := fmean(amounts)) > 0:
            ratio = amount / avg
            activity = 50 * ratio
            activity_note = (
                f"成交 {amount:,.0f} 元，前 {len(amounts)} 个可用快照均额 {avg:,.0f} 元，"
                f"放量 {ratio:.3f} 倍。倍数 × 50。"
            )
        strength = 50 + 10 * excess
        strength_note = (
            f"涨跌 {change:+.3f}%，沪深300 {benchmark:+.3f}%，"
            f"相差 {excess:+.3f} 个百分点。50 加上差值的 10 倍。"
        )
        scope, rising, size = "样本", adv, n
        if kind == "stock":
            sector = stocks[key]["industry"]
            scope, rising, size = (
                sector or "未知行业",
                counts.get(sector, 0),
                len(industries.get(sector, [])),
            )
        breadth = 100 * rising / size if size else None
        breadth_note = (
            f"{scope}上涨 {rising} 家，共 {size} 家。上涨占比 × 100。" if size else "缺少行业归属。"
        )
        limit_score = hits = repeats = None
        limit_note = "缺少当日涨停池，未计分。"
        if pool is not None:
            hits = sum(c in pool for c in members)
            repeats = sum(pool.get(c, 0) >= 2 for c in members)
            if kind == "stock":
                limit_score = 100 if repeats else 70 * hits
                limit_note = f"涨停池内连板数 {pool.get(key, 0)}。未入池 0，首板 70，连板 100。"
            else:
                limit_score = 100 * (hits + repeats) / (n * 0.05)
                limit_note = (
                    f"涨停池命中 {hits} 家，其中连板 {repeats} 家。"
                    f"两者之和除以 {n} 家，达到 5% 得满分。"
                )
        window = [day[key]["excess"] for day in past[-4:] if key in day] + [excess]
        wins = sum(v > 0 for v in window)
        persistence = 100 * wins / len(window) if len(window) >= 2 else None
        persistence_note = (
            f"最近 5 次市场快照中有 {len(window)} 次记录，跑赢沪深300 共 {wins} 次。"
            "按跑赢占比计算，至少需 2 次。"
        )
        attention = None
        attention_note = "未取得同日人气榜，未计分。"
        if ranks is not None:
            popular = [c for c in members if c in ranks]
            if kind == "stock":
                rank = ranks.get(key)
                attention = 101 - rank if rank else 0
                attention_note = (
                    f"人气榜第 {rank} 位。101 减排名。"
                    if rank
                    else "未进入人气前 100，榜单得分为 0。"
                )
            elif kind == "market":
                count = sum(stocks[c]["change"] > 0 for c in popular)
                attention = 100 * count / len(popular) if popular else None
                attention_note = (
                    f"人气榜与样本重合 {len(popular)} 家，其中 {count} 家上涨。按上涨占比计算。"
                )
            else:
                attention = 100 * len(popular) / (n * 0.05)
                attention_note = (
                    f"人气前 100 命中 {len(popular)} 家，共 {n} 家。占比达到 5% 得满分。"
                )
        total, parts, weight = score(
            (activity, strength, breadth, limit_score, persistence, attention),
            (
                activity_note,
                strength_note,
                breadth_note,
                limit_note,
                persistence_note,
                attention_note,
            ),
        )
        rows[key] = dict(
            key=key,
            name=name,
            kind=kind,
            amount=amount,
            change=round(change, 4),
            excess=excess,
            count=n,
            adv=adv,
            dec=dec,
            up=hits,
            repeats=repeats,
            down=None if down is None else sum(c in down for c in members),
            score=total,
            weight=weight,
            parts=parts,
            members=members if kind in ("concept", "industry") else [],
        )
    return rows
