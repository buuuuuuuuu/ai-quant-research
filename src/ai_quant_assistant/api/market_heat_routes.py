"""Read-only exploration and explicit, single-flight heat collection."""

import logging
from datetime import date, datetime, timedelta
from functools import lru_cache
from math import sin
from threading import Lock
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from ai_quant_assistant.providers import market_opinion
from ai_quant_assistant.providers.investor_sources import Source, validate_code
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError
from ai_quant_assistant.providers.market_opinion import vote_counts
from ai_quant_assistant.research.investor_behavior import behavior_series, topic_history
from ai_quant_assistant.research.investor_topics import PAIRS, TOPICS, VERSION
from ai_quant_assistant.research.market_attention import calculate_attention
from ai_quant_assistant.research.market_heat import compute
from ai_quant_assistant.research.market_sentiment import (
    assign_member_roles,
    compute_boards,
    compute_sentiment,
    is_statistical_concept,
)
from ai_quant_assistant.research.sentiment_study import Dimension, Session, Snapshot, study
from ai_quant_assistant.storage.investor_behavior import market_behavior
from ai_quant_assistant.storage.investor_sources import InvestorSources
from ai_quant_assistant.storage.live_opinion import LABELS, LiveOpinionStore
from ai_quant_assistant.storage.market_heat import SUMMARY, HeatStore
from ai_quant_assistant.storage.sentiment_study import read_archive

log = logging.getLogger(__name__)


class SourceCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    code: str = ""


class Refresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    vote: StrictBool = False
    forum: StrictBool = False


class LiveRefresh(Refresh):
    snowball: StrictBool = False


@lru_cache(maxsize=1)
def _demo_bundle():
    """Synthetic observations for heat, sentiment and attention views, isolated from production cache."""
    sectors = "航空装备 计算机 电子 自动化 小金属 电池 电力 化工 机械 食品饮料 汽车 医药".split()
    themes = "商业航天 人工智能 半导体 机器人 稀土永磁 储能 算力 低空经济 消费电子 白酒 智能驾驶 创新药".split()
    stat_themes = [("BK9001", "昨日涨停"), ("BK9002", "融资融券")]
    history = {}
    boards_history = {}
    sentiment_history = {}
    prior = []
    prior_boards = []
    prior_market = []
    prior_attention = []
    prev_up_codes = set()
    for i in range(130):
        day = date(2026, 8, 3) + timedelta(days=i)
        if day.weekday() >= 5:
            continue
        stocks, up, up_meta, down, zb, ranks, concepts = {}, {}, {}, {}, {}, {}, {}
        board_quotes = []
        extra_members = {}
        for j, sector in enumerate(sectors):
            members = []
            adv = dec = 0
            amt_sum = 0
            chg_sum = 0.0
            best_stock = None
            for k in range(6):
                code = f"{j * 6 + k + 1:06}"
                wave = sin(i / 6 + j * 1.5) + 0.5 * sin(i * 0.6 + j) + 0.55 * sin(i / 4)
                change = round(wave * 2.5 + sin(i + k * 3.5) * 3, 2)
                amt = round((6 + wave * 1.7 + k) * (18 - j) * 1e8)
                if change > 5.3:
                    lbc = 1 + ((i + k) % 3 if k == 0 else k % 2)
                    up[code] = lbc
                    minute = 25 + (k * 17 + i * 5) % 35
                    hour = 9 if minute >= 25 else 10
                    up_meta[code] = dict(
                        lbc=lbc,
                        fbt=f"{hour:02d}:{minute:02d}:00",
                        lbt=f"{hour:02d}:{min(59, minute + 6):02d}:00",
                        zbc=(k + i) % 3,
                    )
                    change = 10
                elif 4.4 < change <= 5.3:
                    zb[code] = dict(fbt=f"10:{10 + (j + k) * 4 % 45:02d}:00", zbc=1 + k % 2)
                if change < -6:
                    down[code] = 1
                    change = -10
                if (i + j * 4 + k) % 8 == 0:
                    ranks[code] = j * 6 + k + 1
                stocks[code] = dict(
                    name=sector + str(k + 1),
                    industry=sector,
                    change=change,
                    amount=amt,
                )
                amt_sum += amt
                chg_sum += change
                if change > 0:
                    adv += 1
                elif change < 0:
                    dec += 1
                if best_stock is None or change > best_stock[1]:
                    best_stock = (code, change, stocks[code]["name"])
                members.append(code)
            concepts[f"BK{j:04}"] = dict(
                name=themes[j], members=members + [f"{(j + 1) * 6 % 72 + 1:06}"]
            )
            avg_chg = round(chg_sum / len(members), 4)
            turnover = round(1.8 + 0.9 * abs(sin(i / 5 + j)) + (0.6 if avg_chg > 0 else 0), 2)
            board_quotes.append(
                dict(
                    code=f"IND{j:03}",
                    kind="industry",
                    name=sector,
                    change=avg_chg,
                    amount=amt_sum,
                    turnover=turnover,
                    adv=adv * 8 + (j % 3),
                    dec=dec * 8 + ((j + 1) % 3),
                    leader_name=best_stock[2],
                    leader_code=best_stock[0],
                    leader_change=best_stock[1],
                )
            )
            board_quotes.append(
                dict(
                    code=f"BK{j:04}",
                    kind="concept",
                    name=themes[j],
                    change=round(avg_chg + sin(i / 9 + j) * 0.4, 4),
                    amount=round(amt_sum * (1.1 + 0.1 * (j % 3))),
                    turnover=round(turnover * 1.15, 2),
                    adv=adv * 6 + (j % 4),
                    dec=dec * 6 + ((j + 2) % 4),
                    leader_name=best_stock[2],
                    leader_code=best_stock[0],
                    leader_change=best_stock[1],
                )
            )
        # Add synthetic statistical concepts so the filter toggle works in demo mode.
        for idx, (scode, sname) in enumerate(stat_themes):
            board_quotes.append(
                dict(
                    code=scode,
                    kind="concept",
                    name=sname,
                    change=round(1.5 * sin(i / 4 + idx), 2),
                    amount=round(9e10 + idx * 5e10),
                    turnover=round(3.1 + idx * 0.5, 2),
                    adv=28 + idx * 10,
                    dec=18 + idx * 8,
                    leader_name="示例龙头",
                    leader_code="000001",
                    leader_change=10.0,
                )
            )
        yesterday_zt = (
            {c: {"change": stocks[c]["change"], "lbc": 1} for c in prev_up_codes if c in stocks}
            if prev_up_codes
            else None
        )
        prev_up_codes = set(up.keys())
        data = dict(
            date=day.isoformat(),
            benchmark=round(sin(i / 7), 2),
            up=up,
            up_meta=up_meta,
            down=down,
            zb=zb,
            yesterday_zt=yesterday_zt,
            ranks=ranks,
            stocks=stocks,
            concepts=concepts,
        )
        rows = compute(data, prior)
        prior.append(rows)
        detail_keys = {k for k, v in rows.items() if v["kind"] in ("concept", "industry")}
        board_rows = compute_boards(
            board_quotes,
            data["benchmark"],
            prior_boards,
            detail_keys=detail_keys,
            extra_members=extra_members,
        )
        prior_boards.append(
            {
                r["key"]: {
                    "amount": r["amount"],
                    "turnover": r["turnover"],
                    "score": r["score"],
                    "top10": r["top10"],
                }
                for r in board_rows
            }
        )
        sent = compute_sentiment(data, prior_market)
        prior_market.append({"amount": sent["amount"]})
        stamp = day.isoformat()
        feeds = {
            "tweet7d": {
                c: round(300 + 140 * sin(i / 5) + 145 * sin(i / 4 + int(c) // 6)) for c in stocks
            },
            "follow7d": {c: round(150 + 110 * sin(i / 4 + int(c) / 90)) for c in stocks},
            "search": {
                c: round(8000 + 4000 * sin(i / 3 + int(c) / 80))
                for c in stocks
                if (int(c) + i) % 6 == 0
            },
            "surge": {c: 1 + (int(c) + i) % 72 for c in stocks if (int(c) + i) % 72 < 20},
            "focus": {c: round(75 + 20 * sin(i / 6 + int(c))) for c in stocks},
        }
        attention, shares, attention_boards = calculate_attention(
            list(rows.values()),
            board_rows,
            feeds,
            dict(score=sent["score"], ranks=ranks, turnover=2 + sin(i / 4)),
            prior_attention,
        )
        prior_attention.append(dict(raw=attention["raw"], shares=shares))
        history[stamp] = (
            dict(
                date=stamp,
                source="模拟数据",
                warnings=[],
                count=len(stocks),
                benchmark=data["benchmark"],
            ),
            rows,
        )
        boards_history[stamp] = (
            dict(
                date=stamp,
                source="模拟数据",
                benchmark=data["benchmark"],
                industry_count=len(sectors),
                concept_count=len(themes) + len(stat_themes),
                stat_count=len(stat_themes),
                warnings=[],
                version="v1",
            ),
            board_rows,
        )
        sentiment_history[stamp] = (
            dict(date=stamp, source="模拟数据", warnings=[], version="v1"),
            {
                "day": stamp,
                **sent,
                "enthusiasm": attention,
                "vote": dict(
                    status="ready",
                    observed=stamp + "T15:30:00+08:00",
                    **vote_counts(6200 + round(2000 * sin(i / 6)), 3800 + round(1000 * sin(i / 4))),
                ),
                "forum": dict(
                    status="ready",
                    observed=stamp + "T15:31:00+08:00",
                    count=18,
                    target=18,
                    posts=240 + i,
                    topics=dict(
                        version=VERSION,
                        titles=240 + i,
                        bars=18,
                        hits=dict(
                            family=round(6 + 5 * sin(i / 6)),
                            novice=round(15 + 12 * sin(i / 4)),
                            veteran=round(17 - 11 * sin(i / 4) + 3 * sin(i / 2)),
                            frenzy=round(20 + 17 * sin(i / 7)),
                            panic=round(18 - 15 * sin(i / 7) + 3 * sin(i / 3)),
                        ),
                    ),
                    reads=78450 + i * 149,
                    comments=742 + i,
                    bullish=84 + i,
                    bearish=62,
                    neutral=94,
                ),
                "attention_boards": attention_boards,
                "feeds": feeds,
                "up_meta": up_meta,
                "zb": zb,
                "down_codes": sorted(down.keys()),
                "ranks": ranks,
            },
        )
    return history, boards_history, sentiment_history


def examples():
    return _demo_bundle()[0]


def ordered(row):
    return (row["score"] is None, -(row["score"] or 0), -(row["amount"] or 0), row["key"])


def _board_sort_key(mode):
    if mode == "cold":
        return lambda r: (r["score"] is None, r["score"] or 0, r["amount"] or 0, r["key"])
    if mode == "rising":
        return lambda r: (r["delta5"] is None, -(r["delta5"] or 0), -(r["score"] or 0), r["key"])
    if mode == "falling":
        return lambda r: (r["delta5"] is None, r["delta5"] or 0, r["score"] or 0, r["key"])
    return ordered


def unavailable_attention():
    return dict(
        score=None,
        status="unavailable",
        label="热情度",
        note="该日未记录关注榜，实时榜单无法补历史。",
    )


def _public_sentiment(meta, row):
    return dict(
        date=row["day"],
        score=row["score"],
        weight=row["weight"],
        summary=row.get("summary", ""),
        adv=row["adv"],
        dec=row["dec"],
        up_count=row["up_count"],
        down_count=row["down_count"],
        zb_count=row["zb_count"],
        max_lbc=row["max_lbc"],
        seal_rate=row["seal_rate"],
        yesterday_zt_change=row["yesterday_zt_change"],
        amount=row["amount"],
        amount_ratio=row["amount_ratio"],
        parts=row.get("parts") or [],
        enthusiasm=row.get("enthusiasm") or unavailable_attention(),
        vote=row.get("vote", {"status": "unavailable"}),
        forum=row.get("forum", {"status": "unavailable"}),
        meta=meta,
    )


def _fallback_v1_boards(meta, rows, kind):
    items = []
    for r in rows:
        if r["kind"] != kind:
            continue
        excess = r.get("excess")
        score = r.get("score")
        quadrant = None
        if score is not None and excess is not None:
            if score >= 50:
                quadrant = "leading" if excess >= 0 else "distribution"
            else:
                quadrant = "resilient" if excess >= 0 else "weak"
        items.append(
            dict(
                key=r["key"],
                kind=r["kind"],
                code=r["key"][2:] if kind == "industry" else r["key"],
                name=r["name"],
                score=score,
                weight=r["weight"],
                amount=r["amount"],
                change=r["change"],
                excess=excess,
                turnover=None,
                adv=None,
                dec=None,
                count=r["count"],
                is_stat=(kind == "concept" and is_statistical_concept(r["name"])),
                quadrant=quadrant,
                delta5=None,
                streak=None,
                top10=None,
                has_detail=True,
                leader_name=None,
                leader_code=None,
                leader_change=None,
            )
        )
    warnings = list(meta.get("warnings") or [])
    warnings.append("该日期仅保存旧版快照，概念最多覆盖 16 个，暂无冷门与升降温历史。")
    return dict(meta, warnings=warnings, version="v1-fallback"), items


def heat_router(cache, templates, version, actor, store=None):
    router = APIRouter(tags=["market-heat"])
    store = store or HeatStore(cache)
    live = LiveOpinionStore(store)
    sources = InvestorSources(cache)
    guard = Lock()
    job = {"state": "idle", "message": ""}

    @router.get("/market/heat", include_in_schema=False)
    def page(request: Request, demo: bool = False):
        return templates.TemplateResponse(
            request=request,
            name="market-heat.html",
            context={
                "username": actor,
                "asset_version": version,
                "demo": demo,
            },
        )

    @router.get("/market/heat/behavior", include_in_schema=False)
    def behavior_page(request: Request, demo: bool = False, code: str = "002594"):
        check_code("fans", code)
        return templates.TemplateResponse(
            request=request,
            name="investor-behavior.html",
            context={
                "username": actor,
                "asset_version": version,
                "demo": demo,
                "code": code,
                "topics": TOPICS,
                "rules": VERSION,
            },
        )

    @router.get("/api/v1/market-heat/behavior")
    def behavior(mode: Literal["auto", "live", "close"] = "auto", demo: bool = False):
        if demo:
            archive = {}
            for day, (_, row) in _demo_bundle()[2].items():
                archive[day] = dict(
                    vote=row["vote"],
                    forum=row["forum"],
                    snowball=dict(
                        status="ready",
                        observed=day + "T15:30:00+08:00",
                        count=200,
                        discussions=round(58000 + 21000 * sin(len(archive) / 5)),
                    ),
                )
            return dict(mode="close", demo=True, rows=behavior_series(archive, close=True))
        return market_behavior(store, live, mode, market_opinion.now().date().isoformat())

    @router.get("/market/heat/sources", include_in_schema=False)
    def source_page(request: Request, demo: bool = False):
        return templates.TemplateResponse(
            request=request,
            name="investor-sources.html",
            context={"username": actor, "asset_version": version, "demo": demo},
        )

    def check_code(source, code):
        try:
            validate_code(source, code)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/api/v1/market-heat/investor-sources/{source}")
    def source_record(source: Source, code: str = ""):
        check_code(source, code)
        return sources.read(source, code)

    @router.post("/api/v1/market-heat/investor-sources/{source}")
    def check_source(source: Source, payload: SourceCheck, demo: bool = False):
        if demo or not payload.confirm:
            raise HTTPException(400, "请在正式页面确认本次联网检查")
        check_code(source, payload.code)
        try:
            return sources.check(source, payload.code)
        except FeedError as exc:
            raise HTTPException(409, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, "正在检查其他来源，请稍后重试") from exc
        except OSError as exc:
            raise HTTPException(503, "本地检查记录无法写入，请检查存储空间和权限") from exc

    @router.get("/research/market-sentiment", include_in_schema=False)
    def study_page(request: Request, demo: bool = False, dimension: Dimension = "money"):
        return templates.TemplateResponse(
            request=request,
            name="sentiment-study.html",
            context={
                "username": actor,
                "asset_version": version,
                "demo": demo,
                "dimension": dimension,
                "topics": TOPICS,
            },
        )

    @router.get("/api/v1/research/market-sentiment")
    def sentiment_study(
        request: Request,
        dimension: Dimension = "money",
        horizon: Literal["1", "5", "10", "20"] | None = None,
        as_of: date | None = None,
        demo: bool = False,
    ):
        """Omit horizon to inspect coverage only. No fetch or backfill."""
        if demo:
            heat, _, sentiment = _demo_bundle()
            days = sorted(heat)
            topics = topic_history({d: sentiment[d][1]["forum"] for d in days}, close=True)
            latest = days[-1]
            points = {
                d: Snapshot(
                    heat[d][0]["benchmark"],
                    sentiment[d][1]["score"],
                    sentiment[d][1]["enthusiasm"]["score"],
                    topics[d],
                )
                for d in days
            }
            sessions = [
                Session(
                    d, i, days[i - 1] if i else None, days[i + 1] if i + 1 < len(days) else None
                )
                for i, d in enumerate(days)
            ]
        else:
            now = datetime.now(SHANGHAI)
            latest = (now.date() - timedelta(days=int(now.hour < 15))).isoformat()
        cutoff = min(as_of.isoformat(), latest) if as_of else latest
        if not demo:
            points, sessions = read_archive(
                store,
                request.app.state.database,
                cutoff,
                include_topics=dimension in TOPICS or dimension in PAIRS,
            )
        return dict(
            demo=demo,
            latest=latest,
            **study(points, sessions, dimension, int(horizon) if horizon else None, cutoff),
        )

    @router.get("/api/v1/market-heat")
    def overview(day: date | None = None, demo: bool = False):
        dates = list(examples()) if demo else store.dates()
        if not dates:
            return {"dates": []}
        selected = day.isoformat() if day else dates[-1]
        if selected not in dates:
            raise HTTPException(404, "该日没有本地快照")
        if demo:
            meta, sample = examples()[selected]
            rows = [{k: row[k] for k in SUMMARY} for row in sample.values()]
            market = sample["market"]
        else:
            meta, rows = store.rows(selected)
            market = store.detail("market", [selected])[selected]
        ranked = sorted((r for r in rows if r["kind"] != "market"), key=ordered)
        boards = [r for r in ranked if r["kind"] != "stock"]
        stocks = [r for r in ranked if r["kind"] == "stock"][:100]
        rotation = []
        for d in [d for d in dates if d <= selected][-7:]:
            if d == selected:
                previous = rows
            elif demo:
                previous = examples()[d][1].values()
            else:
                previous = store.rows(d)[1]
            lookup = {r["key"]: r for r in previous}
            leaders = {"date": d}
            for kind in ("industry", "concept"):
                candidates = [r for r in previous if r["kind"] == kind and r["score"] is not None]
                if candidates:
                    first = min(candidates, key=ordered)
                    leaders[kind] = {k: first[k] for k in ("key", "name", "score")}
            rotation.append(leaders)
            for row in boards + stocks:
                row.setdefault("trend", []).append(lookup.get(row["key"], {}).get("score"))
        return dict(
            dates=dates, meta=meta, market=market, boards=boards, stocks=stocks, rotation=rotation
        )

    @router.get("/api/v1/market-heat/boards")
    def boards_rank(
        day: date | None = None,
        kind: Literal["concept", "industry"] = "concept",
        sort: Literal["hot", "cold", "rising", "falling"] = "hot",
        stat: bool = False,
        demo: bool = False,
    ):
        dates = list(examples()) if demo else store.dates()
        if not dates:
            raise HTTPException(404, "暂无本地快照")
        selected = day.isoformat() if day else dates[-1]
        if selected not in dates:
            raise HTTPException(404, "该日没有本地快照")
        if demo:
            meta, all_rows = _demo_bundle()[1][selected]
            kind_rows = [dict(r) for r in all_rows if r["kind"] == kind]
        elif selected in store.boards.dates():
            meta, all_rows = store.boards.rows(selected)
            kind_rows = [r for r in all_rows if r["kind"] == kind]
        else:
            v1_meta, v1_rows = store.rows(selected)
            meta, kind_rows = _fallback_v1_boards(v1_meta, v1_rows, kind)

        stat_hidden = 0
        if kind == "concept" and not stat:
            stat_hidden = sum(1 for r in kind_rows if r["is_stat"])
            visible = [r for r in kind_rows if not r["is_stat"]]
        else:
            visible = kind_rows

        quadrant_counts = {"leading": 0, "distribution": 0, "resilient": 0, "weak": 0}
        quadrants = []
        for r in visible:
            q = r.get("quadrant")
            if q in quadrant_counts:
                quadrant_counts[q] += 1
            if r.get("score") is not None and r.get("excess") is not None:
                quadrants.append(
                    {
                        "key": r["key"],
                        "name": r["name"],
                        "score": r["score"],
                        "excess": r["excess"],
                        "change": r["change"],
                        "amount": r["amount"],
                        "quadrant": q,
                        "has_detail": r.get("has_detail", False),
                    }
                )

        if sort == "cold":
            filtered = [
                r
                for r in visible
                if r.get("score") is not None and (r.get("count") is None or r["count"] >= 10)
            ]
        elif sort in ("rising", "falling"):
            filtered = [r for r in visible if r.get("delta5") is not None]
        else:
            filtered = visible

        ranked = sorted(filtered, key=_board_sort_key(sort))
        # Strip internal payload/parts if present (demo keeps parts on rows).
        clean_items = [
            {k: v for k, v in r.items() if k not in ("parts", "members")} for r in ranked
        ]
        return dict(
            date=selected,
            kind=kind,
            sort=sort,
            stat=stat,
            stat_hidden=stat_hidden,
            total=len(visible),
            meta=meta,
            items=clean_items,
            quadrant_counts=quadrant_counts,
            quadrants=quadrants,
            warnings=meta.get("warnings", []),
        )

    @router.get("/api/v1/market-attention/boards")
    def attention_boards(
        day: date | None = None,
        demo: bool = False,
        sort: Literal["share", "excess", "warming", "popular", "surge", "search"] = "excess",
    ):
        dates = list(examples()) if demo else store.dates()
        selected = day.isoformat() if day else (dates[-1] if dates else None)
        if selected not in dates:
            raise HTTPException(404, "该日没有本地快照")
        rows = (
            _demo_bundle()[2][selected][1]["attention_boards"]
            if demo
            else store.attention.read(selected, "boards") or []
        )
        items = sorted(rows, key=lambda r: (r[sort] is None, -(r[sort] or 0), r["key"]))
        return dict(date=selected, sort=sort, items=items)

    @router.get("/api/v1/market-sentiment")
    def sentiment_detail(day: date | None = None, demo: bool = False):
        dates = list(examples()) if demo else store.dates()
        if not dates:
            raise HTTPException(404, "暂无本地快照")
        selected = day.isoformat() if day else dates[-1]
        if selected not in dates:
            raise HTTPException(404, "该日没有本地快照")
        if demo:
            meta, row = _demo_bundle()[2][selected]
            return _public_sentiment(meta, row)
        opinions = {}
        for kind in ("vote", "forum"):
            try:
                item = store.opinion(selected, kind)
                opinions[kind] = {k: v for k, v in item.items() if k != "samples"}
            except (OSError, ValueError, KeyError, AttributeError):
                log.warning("Unreadable optional %s snapshot for %s", kind, selected)
                opinions[kind] = dict(status="failed", error="本地观点快照无法读取")
        if selected in store.sentiment.dates():
            meta, row = store.sentiment.read(selected)
            row["enthusiasm"] = store.attention.summary(selected)
            row.update(opinions)
            return _public_sentiment(meta, row)
        # Graceful fallback for older v1 snapshots: compute only from recorded fields.
        v1_meta, _ = store.rows(selected)
        market = store.detail("market", [selected])[selected]
        prior_dates = [d for d in dates if d < selected][-20:]
        past_market = []
        if prior_dates:
            for m in store.detail("market", prior_dates).values():
                past_market.append({"amount": m["amount"]})
        partial = compute_sentiment(
            {
                "adv": market.get("adv"),
                "dec": market.get("dec"),
                "up_count": market.get("up"),
                "down_count": market.get("down"),
                "amount": market.get("amount"),
            },
            past_market,
        )
        warnings = list(v1_meta.get("warnings") or [])
        warnings.append("该日期为旧版快照，缺少炸板池与昨日涨停池。")
        return _public_sentiment(
            {**v1_meta, "warnings": warnings, "version": "v1-fallback"},
            {"day": selected, **partial, **opinions},
        )

    @router.get("/api/v1/market-sentiment/history")
    def sentiment_history(
        day: date | None = None,
        days: int = Query(90, ge=7, le=180),
        demo: bool = False,
    ):
        dates = list(examples()) if demo else store.dates()
        if not dates:
            return {"items": []}
        end = day.isoformat() if day else dates[-1]
        if end not in dates:
            raise HTTPException(404, "该日没有本地快照")
        window = [d for d in dates if d <= end][-days:]
        if demo:
            sent_map = {
                d: {
                    k: _demo_bundle()[2][d][1][k]
                    for k in (
                        "day",
                        "score",
                        "weight",
                        "adv",
                        "dec",
                        "up_count",
                        "down_count",
                        "zb_count",
                        "max_lbc",
                        "seal_rate",
                        "yesterday_zt_change",
                        "amount",
                        "amount_ratio",
                    )
                }
                for d in window
            }
        else:
            sent_map = store.sentiment.history(window)
        items = []
        for d in window:
            row = sent_map.get(d)
            if row:
                items.append({"date": d, **{k: v for k, v in row.items() if k != "day"}})
            else:
                items.append(
                    {
                        "date": d,
                        "score": None,
                        "weight": None,
                        "adv": None,
                        "dec": None,
                        "up_count": None,
                        "down_count": None,
                        "zb_count": None,
                        "max_lbc": None,
                        "seal_rate": None,
                        "yesterday_zt_change": None,
                        "amount": None,
                        "amount_ratio": None,
                    }
                )
            attention = (
                _demo_bundle()[2][d][1]["enthusiasm"] if demo else store.attention.summary(d)
            )
            items[-1]["enthusiasm"] = attention.get("score")
        return {"items": items}

    @router.get("/api/v1/market-heat/history")
    def history(day: date, key: str = "market", demo: bool = False):
        dates = list(examples()) if demo else store.dates()
        end = day.isoformat()
        if end not in dates or not 1 <= len(key) <= 100:
            raise HTTPException(404, "该日没有本地快照")
        dates = [d for d in dates if d <= end][-90:]
        if demo:
            data = {d: examples()[d][1][key] for d in dates if key in examples()[d][1]}
        else:
            data = store.detail(key, dates)
        if end not in data:
            raise HTTPException(404, "当日未收录此对象")
        items = []
        for d in dates:
            row = data.get(d)
            items.append(
                dict(
                    date=d,
                    score=row["score"] if row else None,
                    parts=row["parts"] if row else [],
                    weight=row["weight"] if row else None,
                )
            )
        return dict(items=items, name=data[end]["name"])

    @router.get("/api/v1/market-heat/members")
    def members(day: date, key: str, demo: bool = False):
        stamp = day.isoformat()
        board_avg = None
        up_meta = {}
        zb = {}
        down_codes = set()
        ranks = {}
        if demo:
            sample = examples().get(stamp, (None, {}))[1]
            row = sample.get(key)
            if row and row["kind"] in ("concept", "industry"):
                board_avg = row.get("change")
                codes = set(row["members"])
            else:
                codes = None
            sent_row = _demo_bundle()[2].get(stamp, (None, {}))[1]
            up_meta = sent_row.get("up_meta") or {}
            zb = sent_row.get("zb") or {}
            down_codes = set(sent_row.get("down_codes") or ())
            ranks = sent_row.get("ranks") or {}
            stock_rows = sample.values()
        else:
            all_dates = store.dates()
            row = store.detail(key, [stamp]).get(stamp) if stamp in all_dates else None
            if row and row["kind"] in ("concept", "industry"):
                board_avg = row.get("change")
                codes = set(row["members"])
            elif stamp in store.boards.dates():
                extra = store.boards.detail(key, [stamp]).get(stamp)
                member_list = extra.get("members") if extra else None
                codes = set(member_list) if member_list else None
                if codes:
                    _, b_rows = store.boards.rows(stamp)
                    matched = next((r for r in b_rows if r["key"] == key), None)
                    board_avg = matched["change"] if matched else None
            else:
                codes = None
            if not codes:
                raise HTTPException(404, "该日没有此板块成分记录")
            if stamp in store.sentiment.dates():
                _, sent_row = store.sentiment.read(stamp)
                up_meta = sent_row.get("up_meta") or {}
                zb = sent_row.get("zb") or {}
                down_codes = set(sent_row.get("down_codes") or ())
                ranks = sent_row.get("ranks") or {}
            stock_rows = store.rows(stamp)[1]
        if not codes:
            raise HTTPException(404, "该日没有此板块成分记录")

        feeds = sent_row["feeds"] if demo else store.attention.read(stamp, "feeds")
        result = []
        for r in stock_rows:
            code = r["key"]
            if code not in codes:
                continue
            um = up_meta.get(code)
            zb_info = zb.get(code)
            if um:
                limit_status = "limit_up"
                lbc, fbt, zbc = um.get("lbc"), um.get("fbt"), um.get("zbc")
            elif zb_info:
                limit_status = "broken"
                lbc, fbt, zbc = None, zb_info.get("fbt"), zb_info.get("zbc")
            elif code in down_codes:
                limit_status = "limit_down"
                lbc = fbt = zbc = None
            else:
                limit_status = None
                lbc = fbt = zbc = None
            result.append(
                {
                    "name": r["name"],
                    "key": code,
                    "change": r["change"],
                    "score": r["score"],
                    "amount": r["amount"],
                    "limit_status": limit_status,
                    "lbc": lbc,
                    "fbt": fbt,
                    "zbc": zbc,
                    "rank": ranks.get(code),
                    "attention": {key: values.get(code) for key, values in feeds.items()},
                }
            )
        tagged = assign_member_roles(result, board_avg)
        return sorted(tagged, key=lambda r: (-r["change"], r["key"]))

    def collect(body: Refresh):
        try:
            day = store.refresh(lambda message: job.update(message=message))
            info = store.attention.summary(day)
            warnings = list(info.get("warnings", [])) if info else ["热情度未记录"]
            arch = store.last_archive_result or {}
            if arch.get("status") == "failed":
                warnings.append(f"归档写入失败（{arch.get('error') or '未知原因'}），可使用缺项重试修复")
            elif arch.get("status") == "partial":
                miss = "、".join(arch.get("missing_fields") or [])
                warnings.append(f"归档部分完成{('：缺少 ' + miss) if miss else ''}")
                if arch.get("conflict_count"):
                    warnings.append(f"检测到 {arch['conflict_count']} 只跨池冲突股票")
            stages = {}
            for kind, label in (("vote", "上证指数投票"), ("forum", "股吧抽样")):
                if not getattr(body, kind):
                    continue
                try:
                    result = store.collect_opinion(
                        day, kind, lambda message: job.update(message=message)
                    )
                    stages[kind] = result["status"]
                    if result.get("error"):
                        warnings.append(label + "采集不完整（" + result["error"] + "）")
                except Exception:
                    log.exception("Optional opinion stage failed: %s", kind)
                    stages[kind] = "failed"
                    warnings.append(label + "未完成，请检查日志")
            message = f"{day} 收盘快照已就绪"
            if warnings:
                message += " · " + " · ".join(warnings)
            job.update(
                state="partial" if arch.get("status") == "failed" else "done",
                message=message,
                day=day,
                archive_status=arch.get("status"),
                archive_error=arch.get("error"),
                sources=info.get("sources", []),
                opinions=stages,
                warnings=warnings,
            )
        except FeedError as exc:
            log.warning("Market heat collection stopped: %s", exc)
            job.update(state="error", message=str(exc))
        except Exception:
            log.exception("Market heat update failed")
            job.update(
                state="error", message="更新失败或已有采集在运行，请查看服务日志。原快照保留。"
            )
        finally:
            guard.release()

    @router.get("/api/v1/market-heat/opinion")
    def live_opinion(day: date | None = None):
        try:
            return live.read(day.isoformat() if day else None)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, "无法读取独立舆情记录，请检查缓存") from exc

    def collect_live(day, selected):
        try:
            stages = live.collect(day, selected, lambda message: job.update(message=message))
            names = {"ready": "成功", "partial": "部分完成", "failed": "失败"}
            message = " · ".join(LABELS[k] + names[v] for k, v in stages.items())
            job.update(
                state="error" if all(v == "failed" for v in stages.values()) else "done",
                message=f"{day} 独立舆情 · {message}",
                opinions=stages,
            )
        except FeedError as exc:
            job.update(state="error", message=str(exc))
        except Exception:
            log.exception("Live opinion update failed")
            job.update(state="error", message="舆情采集未完成，请检查任务是否正在运行或查看日志。")
        finally:
            guard.release()

    @router.post("/api/v1/market-heat/opinion/refresh", status_code=202)
    def refresh_live(body: LiveRefresh, background: BackgroundTasks, demo: bool = False):
        selected = [kind for kind in LABELS if getattr(body, kind)]
        if demo or not body.confirm or not selected:
            raise HTTPException(422, "请在真实数据页选择至少一个来源并确认联网采集")
        day = market_opinion.now().date().isoformat()
        if not guard.acquire(blocking=False):
            raise HTTPException(409, "热度或舆情更新正在进行")
        job.update(
            mode="opinion",
            state="running",
            message="准备采集独立舆情",
            day=day,
            sources=[],
            warnings=[],
            opinions={},
        )
        background.add_task(collect_live, day, selected)
        return job.copy()

    @router.get("/api/v1/market-heat/status")
    def status():
        return job.copy()

    @router.post("/api/v1/market-heat/refresh", status_code=202)
    def refresh(body: Refresh, background: BackgroundTasks):
        if not body.confirm:
            raise HTTPException(422, "请先确认联网采集")
        if not guard.acquire(blocking=False):
            raise HTTPException(409, "热度更新正在进行")
        job.update(
            mode="heat",
            state="running",
            message="准备采集",
            day=None,
            sources=[],
            warnings=[],
            opinions={},
        )
        background.add_task(collect, body)
        return job.copy()

    from ai_quant_assistant.api.heat_research_routes import heat_research_router

    router.include_router(heat_research_router(store, templates, version, actor, _demo_bundle))
    return router
