"""CP12A Phase 1 tests: the private local web launcher
(scripts/run_private_web.py).

Uses only the committed public sample package as fixture data (copied into
a temporary directory under a literal "imports_private" component to
satisfy the launcher's own path guard) — never any real private-source
data. ``Flask.run`` is always monkeypatched so these tests never actually
bind a socket or block; they assert the exact keyword arguments the
launcher passes to it.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import run_private_web as launcher  # noqa: E402  (script module, path-loaded)


def copy_sample_package(destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copyfile(path, destination / path.name)
    return destination


@pytest.fixture
def private_root(tmp_path):
    return tmp_path / "imports_private"


# ---------------------------------------------------------------------------
# build_app: private-path guard, package loading
# ---------------------------------------------------------------------------

def test_build_app_loads_private_package_and_serves_health(private_root):
    package_dir = copy_sample_package(private_root / "package")
    app = launcher.build_app(package_dir)
    client = app.test_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_build_app_rejects_package_dir_outside_private_marker(tmp_path):
    package_dir = copy_sample_package(tmp_path / "public_package")
    with pytest.raises(launcher.PrivateWebError, match=r"imports_private"):
        launcher.build_app(package_dir)


def test_build_app_raises_clearly_on_load_failure(private_root):
    # An empty directory under the private marker: a real path, but no
    # loadable package — this is a local CLI tool for one developer
    # debugging their own data, so it should fail loudly and immediately
    # rather than silently serving a degraded app (unlike the public
    # create_app, which must never crash a shared server over one bad
    # snapshot).
    empty_dir = private_root / "package"
    empty_dir.mkdir(parents=True)
    with pytest.raises(launcher.PrivateWebError, match=r"failed to load private package"):
        launcher.build_app(empty_dir)


# ---------------------------------------------------------------------------
# main(): the actual app.run(...) arguments — host/debug/use_reloader are
# non-negotiable for a local-only launcher
# ---------------------------------------------------------------------------

def test_main_runs_with_required_local_only_arguments(monkeypatch, private_root):
    package_dir = copy_sample_package(private_root / "package")
    captured = {}

    def fake_run(self, *args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr(Flask, "run", fake_run)

    exit_code = launcher.main(["--package-dir", str(package_dir), "--port", "5999"])

    assert exit_code == 0
    assert captured["kwargs"]["host"] == "127.0.0.1"
    assert captured["kwargs"]["debug"] is False
    assert captured["kwargs"]["use_reloader"] is False
    assert captured["kwargs"]["port"] == 5999


def test_main_uses_default_port_when_not_specified(monkeypatch, private_root):
    package_dir = copy_sample_package(private_root / "package")
    captured = {}
    monkeypatch.setattr(Flask, "run", lambda self, *a, **kw: captured.update(kw))

    exit_code = launcher.main(["--package-dir", str(package_dir)])

    assert exit_code == 0
    assert captured["port"] == launcher.DEFAULT_PORT
    assert captured["host"] == "127.0.0.1"
    assert captured["debug"] is False
    assert captured["use_reloader"] is False


def test_main_refuses_and_never_calls_run_for_non_private_package(monkeypatch, tmp_path, capsys):
    package_dir = copy_sample_package(tmp_path / "public_package")
    called = []
    monkeypatch.setattr(Flask, "run", lambda self, *a, **kw: called.append((a, kw)))

    exit_code = launcher.main(["--package-dir", str(package_dir)])

    assert exit_code == 1
    assert called == []  # app.run is never reached
    assert "imports_private" in capsys.readouterr().err
