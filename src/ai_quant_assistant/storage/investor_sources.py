"""One local record per source, symbol and Beijing day, independent of close history."""

import json
from datetime import datetime
from time import monotonic

from ai_quant_assistant.providers import investor_sources as feeds
from ai_quant_assistant.providers.market_heat import FEED_ERRORS, SHANGHAI, FeedError
from ai_quant_assistant.storage.locks import InterProcessFileLock
from ai_quant_assistant.storage.snapshots import write_json


class InvestorSources:
    def __init__(self, cache):
        self.root = cache / "investor-sources-v1"
        self.lock = InterProcessFileLock(self.root / ".update", description="投资者数据源检查")

    def _directory(self, source, code):
        feeds.validate_code(source, code)
        return self.root / source / (code or "companies")

    def read(self, source, code):
        directory = self._directory(source, code)
        latest = max(directory.glob("????-??-??.json"), default=None)
        if not latest:
            return dict(source=source, code=code, status="unchecked")
        try:
            record = json.loads(latest.read_text(encoding="utf-8"))
            if (
                record["code"] != code
                or record["source"] != source
                or record["status"] not in ("ready", "partial", "failed", "empty")
                or not record["checked"]
                or (
                    record["status"] in ("ready", "partial")
                    and not isinstance(record["data"], dict)
                )
            ):
                raise ValueError
            return record
        except (ValueError, KeyError, TypeError, OSError):
            return dict(
                source=source, code=code, status="failed", message="本地记录不可读，请重新检查"
            )

    def check(self, source, code):
        directory = self._directory(source, code)
        with self.lock.hold(timeout_seconds=0):
            previous = self.read(source, code)
            started = datetime.now(SHANGHAI)
            timer = monotonic()
            result = dict(source=source, code=code, status="failed")
            try:
                data = feeds.collect(source, code, started.date())
                if data is None:
                    result.update(status="empty", message="来源响应正常，当前没有样本")
                elif source == "irm" and data.get("sample_source") == "eastmoney_irm":
                    result.update(status="partial", data=data, message=data["primary_error"])
                else:
                    result.update(status="ready", data=data)
                    if source == "irm" and data.get("org_source") == "cninfo":
                        result["message"] = "公司标识来自巨潮备用目录，问答来自深交所互动易"
            except FeedError as exc:
                result["message"] = str(exc)
            except FEED_ERRORS:
                result["message"] = "响应字段或格式异常，无法核实样本"
            finished = datetime.now(SHANGHAI)
            if finished.date() != started.date():
                raise FeedError("检查跨过北京时间零点，本次未保存，请重试")
            result.update(
                checked=finished.isoformat(timespec="seconds"),
                elapsed_ms=round((monotonic() - timer) * 1000),
            )
            if result["status"] != "ready":
                if previous["status"] == "ready":
                    result["last_success"] = {key: previous[key] for key in ("checked", "data")}
                elif previous.get("last_success"):
                    result["last_success"] = previous["last_success"]
            if result["status"] in ("failed", "empty"):
                if previous["status"] == "partial":
                    result["last_partial"] = {key: previous[key] for key in ("checked", "data")}
                elif previous.get("last_partial"):
                    result["last_partial"] = previous["last_partial"]
            write_json(directory / f"{finished.date()}.json", result)
            return result
