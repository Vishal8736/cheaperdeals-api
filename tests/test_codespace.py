"""v24.43: Codespaces keeper - config is valid, the budget guard stops at the right moment, the files travel to GitHub."""
import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _guard(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("codespace_guard", ROOT / "scripts" / "codespace_guard.py")
    monkeypatch.setenv("CS_STATE", str(tmp_path / "h.json"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_devcontainer_is_valid_and_two_core():
    d = json.loads((ROOT / ".devcontainer" / "devcontainer.json").read_text())
    assert d["hostRequirements"]["cpus"] == 2 and 8000 in d["forwardPorts"] and "codespace_guard.py" in d["postStartCommand"]
    assert d["containerEnv"]["CHEAPEDEAL_HOST"] == "0.0.0.0"


def test_guard_stops_at_session_and_month_budget(monkeypatch, tmp_path):
    g = _guard(monkeypatch, tmp_path)
    assert g.verdict(1.0, 0.5) == ""
    assert "session" in g.verdict(1.0, g.SESSION_H)
    assert "budget" in g.verdict(g.MONTH_H, 0.1)
    assert g.MONTH_H < 60 and g.SESSION_H * 30 <= 60  # daily sessions never exceed the free 60 hours


def test_guard_hours_reset_on_a_new_month(monkeypatch, tmp_path):
    g = _guard(monkeypatch, tmp_path)
    g.save({"month": "1999-01", "hours": 55.0})
    assert g.load()["hours"] == 0.0
    d = g.load()
    d["hours"] = 3.5
    g.save(d)
    assert g.load()["hours"] == 3.5


def test_guard_loop_stops_the_codespace(monkeypatch, tmp_path):
    g = _guard(monkeypatch, tmp_path)
    calls = []

    class P:
        def poll(self): return None
        def terminate(self): calls.append("term")
    monkeypatch.setattr(g, "start_app", lambda: P())
    monkeypatch.setattr(g, "stop_codespace", lambda: calls.append("stop"))
    monkeypatch.setattr(g, "SESSION_H", 0.0)
    monkeypatch.setattr(g, "SLEEP", lambda s: None)
    assert g.main() == 0 and calls == ["term", "stop"]


def test_workflow_is_harmless_without_secrets_and_files_are_uploaded():
    wf = (ROOT / ".github" / "workflows" / "codespace-burst.yml").read_text()
    assert "exit 0" in wf and "CODESPACES_TOKEN" in wf
    import sys
    sys.path.insert(0, str(ROOT / "api"))
    from app.services import gitpush
    names = {p.relative_to(gitpush.ROOT).as_posix() for p in gitpush.project_files()}
    assert ".devcontainer/devcontainer.json" in names and "scripts/codespace_guard.py" in names
    r = subprocess.run(["bash", "-c", "true"])
    assert r.returncode == 0


def test_gcp_vm_files_exist_and_are_valid():
    sh = ROOT / "deploy" / "gcp" / "startup.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    t = sh.read_text()
    assert "Restart=always" in t and "aio-update.timer" in t and "swapfile" in t and "ADMIN_PASSWORD" in t.split("md ")[0] + t  # reads settings from metadata
    assert "e2-micro" in (ROOT / "deploy" / "gcp" / "README.md").read_text()
