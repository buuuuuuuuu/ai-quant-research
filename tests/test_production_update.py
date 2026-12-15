"""Exercise the real update script with local Git repositories and fake services."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

UPDATER = Path(__file__).resolve().parents[1] / "deploy/scripts/update-production-from-git.sh"


@pytest.mark.parametrize(
    "scenario", ["success", "wrong_version", "fetch_failed", "ahead", "bad_health"]
)
def test_git_update_service_boundary(tmp_path, scenario):
    source, app, remote = (tmp_path / name for name in ("source", "app", "remote"))
    commands = tmp_path / "bin"
    commands.mkdir()
    log = tmp_path / "calls"
    log.touch()
    env_file = tmp_path / "app.env"
    env_file.touch()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-b", "main", remote)
    schema = remote / "src/ai_quant_assistant/storage/schema.py"
    schema.parent.mkdir(parents=True)
    schema.write_text("SCHEMA_VERSION = 22\n")
    installer = remote / "deploy/scripts/install-production.sh"
    installer.parent.mkdir(parents=True)
    installer.write_text('echo install >> "$LOG"\n')
    (remote / ".gitignore").write_text(".venv/\n")
    git("-C", remote, "add", ".")
    git("-C", remote, "commit", "-m", "release")
    git("clone", remote, source)
    git("clone", remote, app)
    if scenario == "ahead":
        git("-C", source, "commit", "--allow-empty", "-m", "local only")
    venv = app / ".venv/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)
    (venv / "ai-quant").touch(mode=0o755)
    status = {
        "schema_version": 22,
        "expected_schema_version": 22,
        "relations": [
            "document_event_extraction",
            "document_event",
            "document_event_evidence",
            "document_event_research_run",
            "stock_pool",
            "stock_pool_member",
            "stock_pool_revision",
            "managed_stock",
        ],
    }
    for name, body in {
        "id": "echo 0",
        "uv": ":",
        "systemctl": 'echo "$@" >> "$LOG"',
        "sleep": ":",
        "curl": """echo '{"status":"ok"}'""" if scenario != "bad_health" else "echo '{}'",
        "runuser": """
case "$*" in
    *'data status') echo "$STATUS_JSON" ;;
    *'ops backup-verify '*) echo '{"status":"verified"}' ;;
    *'ops backup') echo '{"backup_id":"fixture"}' ;;
    *) exit 1 ;;
esac""",
    }.items():
        path = commands / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
    args = ["bash", UPDATER, source, "absent" if scenario == "fetch_failed" else "main"]
    if scenario == "wrong_version":
        args.append("17")
    result = subprocess.run(
        args,
        cwd=tmp_path,
        env={
            "PATH": str(commands) + os.pathsep + os.environ["PATH"],
            "HOME": str(tmp_path),
            "LOG": str(log),
            "STATUS_JSON": json.dumps(status),
            "AI_QUANT_APP_DIR": str(app),
            "AI_QUANT_STATE_DIR": str(tmp_path),
            "AI_QUANT_ENV_FILE": str(env_file),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = log.read_text()
    if scenario == "success":
        assert result.returncode == 0, result.stderr
        assert "schema_version=22" in result.stdout
        assert "release_commit=" + git("-C", remote, "rev-parse", "HEAD") in result.stdout
        assert (
            calls.index("stop ai-quant-web")
            < calls.index("install")
            < calls.index("start ai-quant-web")
        )
        assert "start ai-quant-sync.timer" in calls
    elif scenario == "bad_health":
        assert result.returncode != 0
        assert "start ai-quant-sync.timer" not in calls
        assert calls.rindex("stop ai-quant-web") > calls.index("start ai-quant-web")
    else:
        assert result.returncode != 0
        assert calls == ""
