"""Offline release check: the installed wheel must carry the stock UI/report."""
from pathlib import Path
from zipfile import ZipFile

gold_library = "ai_quant_assistant/web/static/vendor/lightweight-charts-5.3.0"
required = {
    "ai_quant_assistant/api/heat_research_routes.py",
    "ai_quant_assistant/research/heat_quality.py",
    "ai_quant_assistant/storage/heat_archive.py",
    "ai_quant_assistant/storage/heat_schedule.py",
    "ai_quant_assistant/web/templates/heat-quality.html",
    "ai_quant_assistant/web/static/heat-quality.css",
    "ai_quant_assistant/web/static/heat-quality.js",
    "ai_quant_assistant/research/investor_topics.py",
    "ai_quant_assistant/research/investor_behavior.py",
    "ai_quant_assistant/storage/investor_behavior.py",
    "ai_quant_assistant/web/static/investor-behavior.css",
    "ai_quant_assistant/web/static/investor-behavior.js",
    "ai_quant_assistant/web/templates/investor-behavior.html",
    "ai_quant_assistant/providers/investor_sources.py",
    "ai_quant_assistant/storage/investor_sources.py",
    "ai_quant_assistant/web/static/investor-sources.js",
    "ai_quant_assistant/web/static/investor-sources.css",
    "ai_quant_assistant/web/templates/investor-sources.html",
    "ai_quant_assistant/storage/live_opinion.py",
    "ai_quant_assistant/research/sentiment_study.py",
    "ai_quant_assistant/storage/sentiment_study.py",
    "ai_quant_assistant/web/static/sentiment-study.js",
    "ai_quant_assistant/web/static/sentiment-study.css",
    "ai_quant_assistant/web/templates/sentiment-study.html",
    "ai_quant_assistant/web/static/market-heat.js",
    "ai_quant_assistant/web/static/market-heat.css",
    "ai_quant_assistant/web/templates/market-heat.html",
    "ai_quant_assistant/api/terminal.py",
    "ai_quant_assistant/web/templates/terminal.html",
    "ai_quant_assistant/web/static/terminal.css",
    "ai_quant_assistant/web/static/terminal.js",
    "ai_quant_assistant/reports/templates/report-charts.html.j2",
    "ai_quant_assistant/reports/chart_assets.py",
    "ai_quant_assistant/web/static/workbench-charts.js",
    "ai_quant_assistant/web/templates/workbench-chart-assets.html",
    f"{gold_library}/lightweight-charts.standalone.production.js",
    f"{gold_library}/LICENSE.txt",
    f"{gold_library}/NOTICE.txt",
    f"{gold_library}/fancy-canvas-LICENSE.txt",
    "ai_quant_assistant/web/static/fund-profiles.js",
    "ai_quant_assistant/web/static/market-workspace.js",
    "ai_quant_assistant/web/static/market-workspace.css",
    "ai_quant_assistant/web/templates/market-watchlist.html",
    "ai_quant_assistant/reports/presentation.py",
    "ai_quant_assistant/reports/templates/factor_lab.html.j2",
    "ai_quant_assistant/reports/templates/factor_backtest.html.j2",
    "ai_quant_assistant/reports/daily_signal_writer.py",
    "ai_quant_assistant/reports/templates/daily_signal.html.j2",
    "ai_quant_assistant/research/daily_signal.py",
    "ai_quant_assistant/api/run_center.py",
    "ai_quant_assistant/api/run_center_routes.py",
    "ai_quant_assistant/web/templates/app-nav.html",
    "ai_quant_assistant/web/templates/page-intro.html",
    "ai_quant_assistant/web/templates/run-center.html",
    "ai_quant_assistant/web/static/app-shell.css",
    "ai_quant_assistant/web/static/app-shell.js",
    "ai_quant_assistant/web/static/run-center.js",
    "ai_quant_assistant/web/templates/stock-research.html",
    "ai_quant_assistant/web/static/stock-research.js",
    "ai_quant_assistant/web/static/stock-research.css",
    "ai_quant_assistant/web/static/research-data.js",
    "ai_quant_assistant/reports/templates/stock_summary.html",
    "ai_quant_assistant/research/stock_workbench.py",
    "ai_quant_assistant/api/stock_research_routes.py",
    "ai_quant_assistant/api/research_dashboard_routes.py",
    "ai_quant_assistant/research/dashboard_brief.py",
    "ai_quant_assistant/web/templates/research-dashboard.html",
    "ai_quant_assistant/web/static/research-dashboard.js",
    "ai_quant_assistant/web/static/research-dashboard.css",
    "ai_quant_assistant/reports/templates/research_brief.html",
}
wheel = sorted(Path("dist").glob("*.whl"))[-1]
with ZipFile(wheel) as archive:
    names = set(archive.namelist())
    missing = required - names
    if missing:
        raise SystemExit(f"Wheel is missing M10-A assets: {sorted(missing)}")
    forbidden = [name for name in names if name.endswith((".duckdb", ".pdf", ".env"))]
    if forbidden:
        raise SystemExit(f"Unexpected runtime data in wheel: {forbidden}")
print(f"Verified {wheel.name}: stock UI, shared readiness and summary template included")
