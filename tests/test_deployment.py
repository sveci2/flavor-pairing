"""CP11 tests: production WSGI entry point, Gunicorn config, and the
production requirements layering. Docker-image-level checks (Dockerfile,
.dockerignore, compose.yaml) and Docker-gated build/run tests are added
in a later checkpoint, once those files exist.

Focused on what's testable without a Docker daemon: the WSGI app boots
and serves through the shared FlavorPackage snapshot exactly like the
development server does; the Gunicorn config sets safe production
defaults; requirements-prod.txt layers correctly on the existing API
requirements file, mirroring requirements-dev.txt's own layering.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from flavor_pairing_api.routes import EXTENSION_KEY

REPO_ROOT = Path(__file__).resolve().parents[1]


def _import_fresh_wsgi():
    """Import wsgi.py as a brand-new module, not a cached one.

    ``app = create_app()`` runs at wsgi.py's module level, so a stale
    cached import would silently reuse a FlavorPackage snapshot loaded
    under a previous test's environment. Dropping it from sys.modules
    first forces a real re-import.
    """
    sys.modules.pop("wsgi", None)
    import wsgi

    return wsgi


# ---------------------------------------------------------------------------
# wsgi.py: production entry point
# ---------------------------------------------------------------------------

def test_wsgi_module_exposes_a_working_flask_app(monkeypatch):
    monkeypatch.delenv("FLAVOR_PACKAGE_DIR", raising=False)
    wsgi = _import_fresh_wsgi()
    client = wsgi.app.test_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_wsgi_app_extensions_hold_the_flavor_package_snapshot(monkeypatch):
    monkeypatch.delenv("FLAVOR_PACKAGE_DIR", raising=False)
    wsgi = _import_fresh_wsgi()
    assert wsgi.app.extensions[EXTENSION_KEY] is not None


def test_wsgi_respects_flavor_package_dir_env_var(monkeypatch, tmp_path):
    monkeypatch.setenv("FLAVOR_PACKAGE_DIR", str(tmp_path / "nowhere"))
    wsgi = _import_fresh_wsgi()
    client = wsgi.app.test_client()
    assert client.get("/health").status_code == 503
    assert wsgi.app.extensions[EXTENSION_KEY] is None


def test_wsgi_module_does_not_invoke_the_flask_dev_server():
    text = (REPO_ROOT / "wsgi.py").read_text(encoding="utf-8")
    assert ".run(" not in text


# ---------------------------------------------------------------------------
# gunicorn.conf.py: production process configuration
# ---------------------------------------------------------------------------

def _load_gunicorn_conf():
    spec = importlib.util.spec_from_file_location(
        "gunicorn_conf_under_test", REPO_ROOT / "gunicorn.conf.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gunicorn_conf():
    return _load_gunicorn_conf()


def test_gunicorn_binds_container_internal_only(gunicorn_conf):
    assert gunicorn_conf.bind == "0.0.0.0:8000"


def test_gunicorn_preloads_the_app(gunicorn_conf):
    assert gunicorn_conf.preload_app is True


def test_gunicorn_worker_count_defaults_to_two_and_is_overridable(monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    assert _load_gunicorn_conf().workers == 2

    monkeypatch.setenv("WEB_CONCURRENCY", "5")
    assert _load_gunicorn_conf().workers == 5


def test_gunicorn_has_sane_timeouts(gunicorn_conf):
    assert gunicorn_conf.timeout > 0
    assert gunicorn_conf.graceful_timeout > 0


def test_gunicorn_logs_to_stdout_and_stderr_not_files(gunicorn_conf):
    assert gunicorn_conf.accesslog == "-"
    assert gunicorn_conf.errorlog == "-"


# ---------------------------------------------------------------------------
# requirements-prod.txt: layers on the API requirements, like
# requirements-dev.txt does
# ---------------------------------------------------------------------------

def test_requirements_prod_layers_on_the_api_requirements():
    text = (REPO_ROOT / "requirements-prod.txt").read_text(encoding="utf-8")
    assert "-r requirements-api.txt" in text


def test_requirements_prod_pins_gunicorn():
    text = (REPO_ROOT / "requirements-prod.txt").read_text(encoding="utf-8")
    gunicorn_lines = [
        line
        for line in text.splitlines()
        if line.strip().lower().startswith("gunicorn")
    ]
    assert gunicorn_lines, "requirements-prod.txt should pin gunicorn"
    assert any(">=" in line and "<" in line for line in gunicorn_lines)


# ---------------------------------------------------------------------------
# Dockerfile: static checks only — no Docker daemon required or assumed.
# Build/run/health-check round-trips are Docker-gated in a later checkpoint.
# ---------------------------------------------------------------------------

_PRIVATE_DATA_DIRS = (
    "data/imports_private",
    "data/licensed",
    "data/raw_private",
    "data/exports_private",
    "data/build",
)


@pytest.fixture(scope="module")
def dockerfile_text():
    return (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_dockerfile_pins_the_approved_base_image(dockerfile_text):
    assert "FROM python:3.12-slim" in dockerfile_text


def test_dockerfile_runs_as_a_non_root_user(dockerfile_text):
    assert "USER appuser" in dockerfile_text
    assert "USER root" not in dockerfile_text


def test_dockerfile_sets_flavor_package_dir_to_the_baked_in_sample(dockerfile_text):
    assert "FLAVOR_PACKAGE_DIR=/app/data/sample" in dockerfile_text


def test_dockerfile_copies_only_the_public_sample_data_directory(dockerfile_text):
    copy_lines = [
        line for line in dockerfile_text.splitlines() if line.strip().startswith("COPY")
    ]
    data_copy_lines = [line for line in copy_lines if "data/" in line]
    assert data_copy_lines, "Dockerfile should copy a data/ directory"
    assert all("data/sample " in line or line.strip().endswith("data/sample") for line in data_copy_lines)


def test_dockerfile_never_references_private_data_paths(dockerfile_text):
    for private_dir in _PRIVATE_DATA_DIRS:
        assert private_dir not in dockerfile_text


def test_dockerfile_runs_gunicorn_only_never_the_flask_dev_server(dockerfile_text):
    assert "gunicorn" in dockerfile_text.lower()
    assert "flask run" not in dockerfile_text.lower()
    assert ".run(" not in dockerfile_text


def test_dockerfile_exposes_only_port_8000(dockerfile_text):
    expose_lines = [
        line.strip()
        for line in dockerfile_text.splitlines()
        if line.strip().startswith("EXPOSE")
    ]
    assert expose_lines == ["EXPOSE 8000"]


def test_dockerfile_has_a_health_check_against_health(dockerfile_text):
    assert "HEALTHCHECK" in dockerfile_text
    assert "/health" in dockerfile_text


# ---------------------------------------------------------------------------
# .dockerignore: excludes rights-restricted data and dev-only files, never
# excludes anything the Dockerfile actually needs to COPY.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dockerignore_text():
    return (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")


def test_dockerignore_excludes_every_private_data_directory(dockerignore_text):
    for private_dir in _PRIVATE_DATA_DIRS:
        assert any(
            private_dir in line for line in dockerignore_text.splitlines()
        ), private_dir


def test_dockerignore_excludes_git_and_caches(dockerignore_text):
    assert ".git" in dockerignore_text
    assert "__pycache__" in dockerignore_text


def test_dockerignore_does_not_exclude_files_the_image_needs(dockerignore_text):
    required_for_build = (
        "flavor_pairing\n",
        "flavor_pairing_api\n",
        "flavor_pairing_web\n",
        "wsgi.py",
        "gunicorn.conf.py",
        "requirements-prod.txt",
        "data/sample\n",
        "data/sample/",
    )
    ignore_patterns = {
        line.strip()
        for line in dockerignore_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for needed in required_for_build:
        assert needed.strip() not in ignore_patterns


# ---------------------------------------------------------------------------
# compose.yaml: static checks only — Compose/Docker are not invoked here,
# and nothing is deployed. No YAML-parsing dependency is introduced; the
# file is small and hand-authored, so plain text checks suffice, matching
# how the Dockerfile/.dockerignore checks above are written.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def compose_text():
    return (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")


def _compose_service_block(text: str, service: str, next_marker: str) -> str:
    start = text.index(f"\n  {service}:")
    end = text.index(next_marker, start)
    return text[start:end]


@pytest.fixture(scope="module")
def compose_web_block(compose_text):
    return _compose_service_block(compose_text, "web", "\n  caddy:")


@pytest.fixture(scope="module")
def compose_caddy_block(compose_text):
    return _compose_service_block(compose_text, "caddy", "\nvolumes:")


def test_compose_uses_the_approved_filename():
    assert (REPO_ROOT / "compose.yaml").is_file()
    assert not (REPO_ROOT / "docker-compose.yml").exists()


def test_compose_web_service_builds_from_the_dockerfile(compose_web_block):
    assert "context: ." in compose_web_block
    assert "dockerfile: Dockerfile" in compose_web_block


def test_compose_web_service_publishes_no_host_ports(compose_web_block):
    assert "ports:" not in compose_web_block


def test_compose_only_caddy_publishes_host_ports(compose_caddy_block):
    assert "ports:" in compose_caddy_block
    assert '"80:80"' in compose_caddy_block
    assert '"443:443"' in compose_caddy_block


def test_compose_caddy_mounts_the_caddyfile_read_only(compose_caddy_block):
    assert "./Caddyfile:/etc/caddy/Caddyfile:ro" in compose_caddy_block


def test_compose_defines_named_volumes_for_certificate_persistence(compose_text):
    assert "caddy_data" in compose_text
    assert "caddy_config" in compose_text


def test_compose_caddy_receives_the_domain_via_environment(compose_caddy_block):
    assert "DOMAIN" in compose_caddy_block


def test_compose_web_concurrency_defaults_to_two_and_is_overridable(compose_web_block):
    assert "WEB_CONCURRENCY" in compose_web_block
    assert ":-2" in compose_web_block


# ---------------------------------------------------------------------------
# Caddyfile: static checks only.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def caddyfile_text():
    return (REPO_ROOT / "Caddyfile").read_text(encoding="utf-8")


def test_caddyfile_uses_the_domain_env_placeholder(caddyfile_text):
    assert "{$DOMAIN}" in caddyfile_text


def test_caddyfile_reverse_proxies_to_the_internal_web_service(caddyfile_text):
    assert "reverse_proxy web:8000" in caddyfile_text


# ---------------------------------------------------------------------------
# .env.example: documents the operator-supplied variables and commits no
# secrets; a real .env must never exist in the repository.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def env_example_text():
    return (REPO_ROOT / ".env.example").read_text(encoding="utf-8")


def test_env_example_documents_domain_and_web_concurrency(env_example_text):
    assert "DOMAIN=" in env_example_text
    assert "WEB_CONCURRENCY=" in env_example_text


def test_no_real_env_file_is_committed():
    assert not (REPO_ROOT / ".env").exists()


# ---------------------------------------------------------------------------
# Docker-gated integration tests: a real build + run + health-check round
# trip. Skipped wherever no responsive Docker daemon is available — this
# development sandbox has none, so these are expected to skip here. See
# docs/DEPLOYMENT.md's manual verification checklist for the same steps
# run by hand wherever Docker is actually available (VPS, CI, a workstation
# with Docker Desktop, etc.).
# ---------------------------------------------------------------------------

import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request


def _docker_daemon_responsive() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        subprocess.run(
            ["docker", "info"], capture_output=True, timeout=5, check=True
        )
        return True
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def docker_image():
    if not _docker_daemon_responsive():
        pytest.skip("Docker daemon not available in this environment")
    image_tag = "flavor-pairing-web:test"
    subprocess.run(
        ["docker", "build", "-t", image_tag, str(REPO_ROOT)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    yield image_tag
    subprocess.run(["docker", "rmi", "-f", image_tag], capture_output=True)


def test_docker_image_runs_as_non_root(docker_image):
    # No ENTRYPOINT is set, only CMD, so overriding argv with `id -u`
    # replaces the gunicorn command entirely rather than shelling into it.
    result = subprocess.run(
        ["docker", "run", "--rm", docker_image, "id", "-u"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() not in ("", "0")


def test_docker_image_builds_and_serves_health_over_http(docker_image):
    port = _free_port()
    container_id = subprocess.run(
        ["docker", "run", "-d", "-p", f"{port}:8000", docker_image],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    try:
        deadline = time.time() + 20
        last_error = None
        healthy = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=2
                ) as response:
                    assert response.status == 200
                    healthy = True
                    break
            except (urllib.error.URLError, ConnectionError) as exc:
                last_error = exc
                time.sleep(0.5)
        assert healthy, f"container never became healthy: {last_error}"
    finally:
        subprocess.run(["docker", "rm", "-f", container_id], capture_output=True)
