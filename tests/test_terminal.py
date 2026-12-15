import json
from datetime import date

from fastapi.testclient import TestClient
from test_factor_backtest import _database, _service, _spec
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app


def test_local_terminal_quotes_and_missing_coverage(tmp_path):
    settings = _settings(tmp_path)
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    gold = settings.cache_dir / "sge-au9999-daily.json"
    gold.write_text(json.dumps({"closes": {"2024-01-04": None, "2024-01-03": 456.25}}))
    db = _database(tmp_path)
    with TestClient(create_app(settings)) as client:
        with db.connect() as c:
            c.execute("UPDATE daily_bar SET close=1,low=1 WHERE adjustment='qfq'")
        page = client.get("/").text
        assert "涨停" in page and "zt-theme" in page and "terminal.js?v=" in page
        snapshot = client.get("/api/v1/terminal/market").json()
        index, mid, small, metal = snapshot["quotes"]
        assert index["series"][-1] == {"date": "2024-04-10", "close": 1035.5}
        assert mid["series"] == small["series"] == []
        assert metal["series"] == [
            {"date": "2024-01-03", "close": 456.25},
            {"date": "2024-01-04", "close": None},
        ]
        stock = next(s for s in snapshot["stocks"] if s["symbol"] == "000001")
        assert len(stock["series"]) == 2
        assert stock["series"][-1]["close"] == 57.1
        assert client.get("/api/v1/terminal/recent").json() == []
        gold.write_text("{")
        assert client.get("/api/v1/terminal/market").json()["quotes"][-1]["series"] == []


def test_recent_backtest_uses_saved_metrics_and_link(tmp_path):
    service, _ = _service(tmp_path)
    run = service.run(_spec(end_date=date(2024, 1, 10)))
    with TestClient(create_app(_settings(tmp_path))) as client:
        row, = client.get("/api/v1/terminal/recent").json()
        assert row["total_return"] == run["metrics"]["total_return"]
        assert row["curve"][0] == 1 and len(row["curve"]) <= 64
        assert client.get(row["detail_url"]).status_code == 200
