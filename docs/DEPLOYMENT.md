# Production deployment (CP11)

This documents how the read-only Flask API and web interface (CP9/CP10)
are packaged and served in production. The application itself is
unchanged by any of this — `flavor_pairing_api.create_app()` is still the
single application factory; deployment only wraps it in a
production-appropriate process (Gunicorn) and container (Docker), fronted
by a reverse proxy (Caddy) that terminates TLS.

No database, authentication, or write operation is introduced anywhere in
this layer. `data/sample` is the only data baked into the image, and it is
never modified at runtime — the whole stack is read-only in the same
sense the application layers above it already are.

## Architecture

```
Internet
   │  :80 / :443 (only published ports)
   ▼
┌─────────────┐   internal Compose network only    ┌──────────────────────┐
│   caddy     │ ──────────────────────────────────▶ │  web (Gunicorn)      │
│ (public)    │   reverse_proxy web:8000             │  flavor_pairing_api  │
│ auto-HTTPS  │                                      │  create_app()        │
└─────────────┘                                      │  data/sample (baked) │
                                                       └──────────────────────┘
```

`caddy` is the only service with published host ports. `web` runs
Gunicorn bound to `0.0.0.0:8000` *inside its own container*, but
`compose.yaml` publishes no host port for it — it is reachable only from
other containers on the Compose network, by service name.

## Local Docker run

For local testing, build and run the image directly — no Compose, no
Caddy, no domain needed:

```bash
docker build -t flavor-pairing-web:local .
docker run --rm -p 8000:8000 flavor-pairing-web:local
```

Then, in another terminal:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/
curl http://127.0.0.1:8000/api/v1/entities/<a-known-canonical-name>
```

`FLAVOR_PACKAGE_DIR` is already baked into the image (`/app/data/sample`);
it does not need to be set. To try a different worker count locally:

```bash
docker run --rm -p 8000:8000 -e WEB_CONCURRENCY=4 flavor-pairing-web:local
```

## VPS deployment (Docker Compose + Caddy)

### Prerequisites

- Docker and the Compose plugin installed on the VPS.
- A domain whose DNS **A**/**AAAA** record already points at the VPS's
  public IP address, before the first start — Caddy's automatic HTTPS
  needs to complete an ACME challenge (HTTP-01 or TLS-ALPN-01) against
  that domain on first boot.

### Steps

1. Copy the repository (or at minimum: `Dockerfile`, `compose.yaml`,
   `Caddyfile`, `.dockerignore`, `wsgi.py`, `gunicorn.conf.py`,
   `requirements-prod.txt`, `requirements-api.txt`, `flavor_pairing/`,
   `flavor_pairing_api/`, `flavor_pairing_web/`, `data/sample/` — the same
   build context the image itself needs) to the VPS.
2. `cp .env.example .env` and edit it: set `DOMAIN` to your real domain;
   adjust `WEB_CONCURRENCY` if needed (default `2`). `.env` is gitignored
   and must never be committed.
3. `docker compose up -d --build`
4. Verify both services are up and the `web` service reports healthy:
   ```bash
   docker compose ps
   docker compose logs caddy   # look for "certificate obtained successfully"
   curl -f https://<your-domain>/health
   ```

`web` is never reachable directly from the VPS host or the public
internet — only `caddy` is. Confirm this with `curl 127.0.0.1:8000` on
the VPS host itself; it should fail to connect.

## HTTPS and domain configuration

Caddy's automatic HTTPS is entirely hands-off once DNS is correct: no
certificate files to generate or install, and renewal is automatic.
Certificates persist across restarts and redeploys in the `caddy_data`
named volume, so `docker compose down && docker compose up -d` does not
trigger re-issuance.

If a domain isn't ready yet, `Caddyfile` and `compose.yaml` can be run
locally with the plain "Local Docker run" steps above instead — automatic
HTTPS is only exercised once `compose.yaml` and a resolvable `DOMAIN` are
both in play.

## Rollback procedure

1. Tag images by commit SHA at build time: `docker build -t
   flavor-pairing-web:<git-sha> .`
2. Keep at least the current and previous tag available on the VPS.
3. To roll back: point `compose.yaml`'s `web.image` at the previous tag
   (or `docker tag flavor-pairing-web:<previous-sha>
   flavor-pairing-web:latest`), then `docker compose up -d --no-build` to
   restart only the `web` service.
4. `caddy` is untouched by an application rollback — no certificate
   re-issuance, no downtime on the proxy layer.
5. Confirm recovery with `curl -f https://<your-domain>/health`.

## Manual verification checklist

Docker is not available in the environment these deployment files were
authored in, so the round trip below has not been executed end to end.
`tests/test_deployment.py` includes the same build/run/health checks as
Docker-gated automated tests (they skip automatically wherever no Docker
daemon is present and run for real wherever one is) — this checklist is
the human-run equivalent, to be worked through once on any machine with
Docker before trusting this deployment:

- [ ] `docker build -t flavor-pairing-web:verify .` succeeds
- [ ] `docker run --rm flavor-pairing-web:verify id -u` prints a non-zero
      UID (confirms the container runs as `appuser`, not root)
- [ ] `docker run --rm -p 8000:8000 flavor-pairing-web:verify` then, in
      another terminal, `curl -f http://127.0.0.1:8000/health` returns
      `{"status": "ok"}`
- [ ] `curl -s http://127.0.0.1:8000/api/v1/entities/<known-name>` returns
      the same JSON the non-container development server returns for the
      same name
- [ ] `curl -s http://127.0.0.1:8000/` returns the HTML search page
- [ ] The container's Docker `HEALTHCHECK` reports `healthy` after ~30s:
      `docker inspect --format='{{.State.Health.Status}}' <container-id>`
- [ ] `cp .env.example .env`, set `DOMAIN` to a real DNS-resolved host,
      then `docker compose up -d --build` brings up both services;
      `docker compose ps` shows both running (and `web` healthy)
- [ ] Caddy obtains a certificate: `docker compose logs caddy` shows
      "certificate obtained successfully"
- [ ] `curl -f https://<domain>/health` succeeds over HTTPS
- [ ] From the VPS host itself, `curl 127.0.0.1:8000` fails to connect
      (confirms `web` publishes no host port)
- [ ] `docker compose down && docker compose up -d` (a simulated
      redeploy) does **not** trigger certificate re-issuance, because
      `caddy_data` persists it
- [ ] Rollback: retag/redeploy a previous image tag and confirm
      `/health` recovers

## Out of scope for CP11

VPS provisioning and access, zero-downtime/blue-green deploy strategies,
centralized log aggregation or metrics beyond container stdout/stderr,
autoscaling, a database, authentication, and any write operation — all
unchanged from the API/web layers' own stated scope.
