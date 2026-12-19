"""Read-only exploration and explicit, single-flight heat collection."""

import logging
from datetime import date, timedelta
from functools import lru_cache
from math import sin
from threading import Lock

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from ai_quant_assistant.providers.market_heat import FeedError
from ai_quant_assistant.research.market_heat import compute
from ai_quant_assistant.storage.market_heat import SUMMARY, HeatStore

log = logging.getLogger(__name__)


class Refresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool


@lru_cache(maxsize=1)
def examples():
    """Synthetic observations, isolated from the production cache."""
    sectors = "航空装备 计算机 电子 自动化 小金属 电池 电力 化工 机械 食品饮料 汽车 医药".split()
    themes = "商业航天 人工智能 半导体 机器人 稀土永磁 储能 算力 低空经济 消费电子 白酒 智能驾驶 创新药".split()
    history = {}
    prior = []
    for i in range(130):
        day = date(2026, 8, 3) + timedelta(days=i)
        if day.weekday() >= 5:
            continue
        stocks, up, down, ranks, concepts = {}, {}, {}, {}, {}
        for j, sector in enumerate(sectors):
            members = []
            for k in range(6):
                code = f"{j * 6 + k + 1:06}"
                wave = sin(i / 6 + j * 1.5) + 0.5 * sin(i * 0.6 + j) + 0.55 * sin(i / 4)
                change = round(wave * 2.5 + sin(i + k * 3.5) * 3, 2)
                if change > 5.3:
                    up[code] = 1 + (k % 2)
                    change = 10
                if change < -6:
                    down[code] = 1
                    change = -10
                if (i + j * 4 + k) % 8 == 0:
                    ranks[code] = j * 6 + k + 1
                stocks[code] = dict(
                    name=sector + str(k + 1),
                    industry=sector,
                    change=change,
                    amount=round((6 + wave * 1.7 + k) * (18 - j) * 1e8),
                )
                members.append(code)
            concepts[f"BK{j:04}"] = dict(
                name=themes[j], members=members + [f"{(j + 1) * 6 % 72 + 1:06}"]
            )
        data = dict(
            benchmark=round(sin(i / 7), 2),
            up=up,
            down=down,
            ranks=ranks,
            stocks=stocks,
            concepts=concepts,
        )
        rows = compute(data, prior)
        prior.append(rows)
        history[day.isoformat()] = (
            dict(
                date=day.isoformat(),
                source="模拟数据",
                warnings=[],
                count=len(stocks),
                benchmark=data["benchmark"],
            ),
            rows,
        )
    return history


def ordered(row):
    return (row["score"] is None, -(row["score"] or 0), -row["amount"], row["key"])


def heat_router(cache, templates, version, actor, store=None):
    router = APIRouter(tags=["market-heat"])
    store = store or HeatStore(cache)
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
        if demo:
            sample = examples().get(stamp, (None, {}))[1]
            row = sample.get(key)
        else:
            row = store.detail(key, [stamp]).get(stamp) if stamp in store.dates() else None
        if not row or row["kind"] not in ("concept", "industry"):
            raise HTTPException(404, "该日没有此板块成分记录")
        codes = set(row["members"])
        rows = sample.values() if demo else store.rows(stamp)[1]
        return sorted(
            [
                {"name": r["name"], "key": r["key"], "change": r["change"], "score": r["score"]}
                for r in rows
                if r["key"] in codes
            ],
            key=lambda r: -r["change"],
        )

    def collect():
        try:
            day = store.refresh(lambda message: job.update(message=message))
            job.update(state="done", message=f"{day} 收盘快照已就绪", day=day)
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

    @router.get("/api/v1/market-heat/status")
    def status():
        return job.copy()

    @router.post("/api/v1/market-heat/refresh", status_code=202)
    def refresh(body: Refresh, background: BackgroundTasks):
        if not body.confirm:
            raise HTTPException(422, "请先确认联网采集")
        if not guard.acquire(blocking=False):
            raise HTTPException(409, "热度更新正在进行")
        job.update(state="running", message="准备采集", day=None)
        background.add_task(collect)
        return job.copy()

    return router
