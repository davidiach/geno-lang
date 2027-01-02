# Deploying Geno Hosted Applications

## Overview

The Geno hosted runtime (`geno serve`) provides an HTTP server with
health checks, metrics, a `/run` endpoint for executing Geno programs,
and a `/constrain` endpoint for prefix validation and next-token guidance.

## Starting the Server

```bash
# Local development (loopback only, no auth required)
geno serve

# Production (replace geno.example.com with the public proxy hostname)
GENO_API_KEY="$(openssl rand -hex 32)" \
GENO_ALLOWED_HOSTS="geno.example.com" \
geno serve --host 0.0.0.0 --port 8000
```

Non-loopback binding without `GENO_API_KEY` is refused by default.
Production deployments must also set `GENO_ALLOWED_HOSTS` to the exact public
hostname or hostnames accepted from their trusted reverse proxy.
Pass `--allow-insecure` to explicitly opt in to unauthenticated access
(not recommended for production).

### Options

| Flag               | Default     | Description                              |
|--------------------|-------------|------------------------------------------|
| `--host`           | `127.0.0.1` | Bind address                            |
| `--port`           | `8000`      | Listen port                             |
| `--service`        | `geno-api`  | Service name (for metrics)              |
| `--revision`       | (none)      | Deployment revision identifier           |
| `--allow-insecure` | (off)       | Allow non-loopback without API key auth  |
| `--allow-capability` | `clock`, `print`, `random` | Capability `POST /run` may grant; repeatable, and replaces the default |

Environment variables: `GENO_SERVICE`, `GENO_REVISION`, `GENO_API_KEY`,
`GENO_ALLOWED_HOSTS`, `GENO_CORS_ALLOWED_ORIGINS`,
`GENO_REQUIRE_AUTH_FOR_METRICS`, and `GENO_REQUIRE_AUTH_FOR_PLAYGROUND`.

Host validation is enabled by default. Loopback servers accept `localhost`,
`127.0.0.1`, and `[::1]` for the bound port; production deployments should set
comma-separated `GENO_ALLOWED_HOSTS` to the public hostnames accepted by the
reverse proxy.

Browser CORS responses are fail-closed by default: the server reflects an
`Origin` only when it appears in comma-separated `GENO_CORS_ALLOWED_ORIGINS`.
Set this variable to the exact playground or application origins that should
call hosted endpoints from a browser.

## Endpoints

| Endpoint      | Method    | Description                             |
|---------------|-----------|-----------------------------------------|
| `/readyz`     | GET, HEAD | Readiness check; HTTP 503 when checks fail |
| `/healthz`    | GET, HEAD | Compatibility alias for readiness       |
| `/livez`      | GET, HEAD | Liveness check; HTTP 200 while serving   |
| `/metrics`    | GET, HEAD | Prometheus-format metrics               |
| `/run`        | POST      | Execute Geno source, returns JSON result |
| `/constrain`  | POST      | Validate a Geno prefix and return allowed-next-token guidance |

`/` and `/playground` serve the browser playground, to `GET` and `HEAD`. A query
string does not change the endpoint and is ignored.

Health endpoints are intentionally public for load balancers. When `GENO_API_KEY`
is configured, unauthenticated readiness checks return only the overall status; send
the same API-key headers to receive the full diagnostic health payload. Metrics
require API-key auth by default when `GENO_API_KEY` is configured. Set
`GENO_REQUIRE_AUTH_FOR_METRICS=0` only when a trusted proxy already protects
`/metrics`, and set `GENO_REQUIRE_AUTH_FOR_PLAYGROUND=1` to require auth for
`/` and `/playground`.

Startup checks execute a small program in the same resource-limited worker
process used by `/run`. Readiness reflects those checks and worker infrastructure
health without spawning a worker for each probe. A user program error or
resource limit reached after worker startup does not make a healthy server
unready. A successful later request clears a transient worker failure; recorded
startup-check failures require a restart after correcting the cause. Use
`/readyz` for traffic admission and `/livez` to determine whether the HTTP server
is alive. Normal startup refuses failed checks. `GENO_SKIP_STARTUP_CHECKS=1` is an
explicit operator override: the server starts, and readiness reports failed
checks as `skipped` with overall status `degraded` and HTTP 200.

### Graceful shutdown

On SIGTERM or keyboard interrupt the server stops accepting connections and
allows active requests to finish for `GENO_SHUTDOWN_GRACE_SECONDS` (default 5
seconds). At the deadline it closes remaining request sockets and terminates
their workers, with at most 2 additional seconds for cleanup. Configure the
deployment's termination grace period to exceed both budgets. The process then
exits 0 after SIGTERM and ends by SIGINT (status 130 in a shell) after a
keyboard interrupt.

### POST /run

```bash
curl -X POST http://localhost:8000/run \
  -H 'Content-Type: application/json' \
  -d '{"source": "func main() -> Int\n  return 42\nend func"}'
```

Response (success, HTTP 200):

```json
{
  "ok": true,
  "value": 42,
  "output": "",
  "diagnostics": [],
  "timing": {
    "total_ms": 12.5,
    "lex_ms": 0.1,
    "parse_ms": 0.3,
    "typecheck_ms": 0.5,
    "run_ms": 11.6
  },
  "steps_used": 15
}
```

Response (error, HTTP 400):

```json
{
  "ok": false,
  "value": null,
  "output": "",
  "diagnostics": [
    {
      "code": "E300",
      "message": "Return type mismatch: expected Int, got String",
      "severity": "error",
      "location": {
        "line": 2,
        "column": 5,
        "filename": "<http>"
      }
    }
  ],
  "timing": { "total_ms": 1.2, "lex_ms": 0.1, "parse_ms": 0.2, "typecheck_ms": 0.9, "run_ms": 0.0 },
  "steps_used": 0
}
```

A runtime failure is also an HTTP 400 with `"ok": false`. In Geno 0.7 (accepted
[proposal 0018](../proposals/0018-runtime-failure-diagnostics.md)) its
diagnostic carries the failure `location` and the Geno `stack`, outermost
frame first and each positioned inside its own function, plus
`stack_omitted` when a stack of more than 20 frames kept only its first and
last 10, and a `contract` object for a failed `requires` or `ensures`. A
program whose `main` calls `half(3)` against `requires n % 2 == 0` gets:

```json
{
  "code": "E499",
  "message": "Precondition failed: half(n: 3) requires n % 2 == 0",
  "severity": "error",
  "location": {"line": 2, "column": 14, "filename": "<http>"},
  "stack": [
    {"function": "main", "location": {"line": 8, "column": 12, "filename": "<http>"}},
    {"function": "half", "location": {"line": 2, "column": 14, "filename": "<http>"}}
  ],
  "contract": {
    "clause": "requires",
    "reason": "false",
    "clause_index": 0,
    "function": "half",
    "clause_text": "n % 2 == 0",
    "arguments": [{"name": "n", "value": "3"}],
    "result": null
  }
}
```

The keys are additive, and the stack (at most 20 frames) and each argument
value (at most 64 code points) are bounded, so responses stay within
`GENO_MAX_RESPONSE_BODY_BYTES` as before. Frames are Geno functions of the
submitted program's modules (`<http>`, `<module:Name>`) or of the standard
library; a failure inside a standard-library function names that library
file as `std/<Name>.geno`, never by the server's install path. No server,
sandbox or worker frame and no host traceback reaches a client, and the
server ignores `GENO_TRACEBACK`.

### POST /constrain

```bash
curl -X POST http://localhost:8000/constrain \
  -H 'Content-Type: application/json' \
  -d '{"prefix": "func "}'
```

Response:

```json
{
  "valid": true,
  "allowed_next": {
    "allow_identifier": true
  }
}
```

## Docker

The repository Dockerfile builds and runs Geno on the same digest-pinned
Python 3.13 slim image. The runtime installs the checked wheel and runs as
the unprivileged `geno` user. From the repository root, build and run the
image with a local port binding.

```bash
docker build -t geno-server .
export GENO_API_KEY="$(openssl rand -hex 32)"
docker run --rm \
  -e GENO_API_KEY \
  -e GENO_ALLOWED_HOSTS="localhost:8000" \
  -p 127.0.0.1:8000:8000 geno-server
```

## Kubernetes

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: geno-server
spec:
  replicas: 2
  selector:
    matchLabels:
      app: geno-server
  template:
    metadata:
      labels:
        app: geno-server
    spec:
      containers:
        - name: geno
          image: geno-server:latest
          ports:
            - containerPort: 8000
          livenessProbe:
            httpGet:
              path: /livez
              port: 8000
              httpHeaders:
                - name: Host
                  value: geno.example.com
            initialDelaySeconds: 5
            periodSeconds: 10
          readinessProbe:
            httpGet:
              path: /readyz
              port: 8000
              httpHeaders:
                - name: Host
                  value: geno.example.com
            initialDelaySeconds: 3
            periodSeconds: 5
          env:
            - name: GENO_SERVICE
              value: "geno-api"
            - name: GENO_API_KEY
              valueFrom:
                secretKeyRef:
                  name: geno-api-key
                  key: api-key
            - name: GENO_ALLOWED_HOSTS
              value: "geno.example.com"
---
apiVersion: v1
kind: Service
metadata:
  name: geno-server
spec:
  selector:
    app: geno-server
  ports:
    - port: 80
      targetPort: 8000
```

## Cloud Platforms

### AWS ECS / Fargate

1. Push Docker image to ECR
2. Create a task definition with port 8000 and use the image's Python health
   check: `python -c "import sys, urllib.request; sys.exit(0 if `
   `urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2).status `
   `== 200 else 1)"`.
3. Create a Network Load Balancer with a TCP target-group health check on port
   8000. An ALB's HTTP health check uses the target's private IP in `Host`, which
   intentionally fails Geno's allow-list; use a local reverse-proxy health
   sidecar that supplies the configured Host if an ALB is required.
4. Terminate TLS at the NLB and pass `GENO_API_KEY` as a task secret.
5. Set `GENO_ALLOWED_HOSTS` to the NLB's public DNS name (or your custom
   domain).

### Google Cloud Run

```bash
gcloud run deploy geno-server \
  --image gcr.io/PROJECT/geno-server \
  --port 8000 \
  --set-secrets GENO_API_KEY=geno-api-key:latest \
  --set-env-vars GENO_ALLOWED_HOSTS=geno.example.com \
  --allow-unauthenticated
```

### Fly.io

```toml
# fly.toml
app = "geno-server"
[env]
  GENO_ALLOWED_HOSTS = "geno.example.com"

[http_service]
  internal_port = 8000
  force_https = true

[[http_service.checks]]
  path = "/readyz"
  interval = 10000
  timeout = 2000

[http_service.checks.headers]
  Host = "geno.example.com"
```

```bash
fly deploy
```
Replace `geno.example.com` in the managed-platform examples with the exact
public hostname clients use. Local loopback health probes may use the bound
loopback Host value; managed probes must send an explicitly allowed Host. Every
execution endpoint requires an allowed Host value.

## Security

Production deployments that bind to a non-loopback address must use
`GENO_API_KEY` and terminate TLS at the edge (for example with an ingress, ALB,
Caddy, nginx, Fly.io, or platform-managed HTTPS). An API key sent over plaintext
HTTP is not a production security boundary.

The hosted runtime executes user-provided Geno code in a sandboxed
environment with:

- **Step limit**: Prevents infinite loops
- **Memory guards**: Operator-fixed collection and integer magnitude limits
- **Capability restrictions**: No filesystem or network access by default
- **Timeout**: Per-request execution timeout capped by server configuration
- **API key authentication**: Required for non-loopback bindings. Set
  `GENO_API_KEY` env var. Accepts `Authorization: Bearer <key>` or
  `X-API-Key: <key>` headers. Uses constant-time comparison.
- **GET endpoint auth controls**: Health endpoints stay public, but authenticated
  deployments expose only the overall status unless callers provide a valid API
  key. `/metrics` requires API-key auth by default when `GENO_API_KEY` is set;
  use `GENO_REQUIRE_AUTH_FOR_METRICS=0` only behind a trusted protected metrics
  path. Set `GENO_REQUIRE_AUTH_FOR_PLAYGROUND=1` to require auth for the
  playground GET endpoints.
- **Per-IP rate limiting**: Sliding-window throttle, configurable via
  `GENO_RATE_LIMIT_REQUESTS` (default: 60/min) and
  `GENO_RATE_LIMIT_WINDOW_SECONDS` (default: 60s). Active client buckets
  are capped by `GENO_RATE_LIMIT_MAX_BUCKETS` (default: 4096) to bound
  memory use when many distinct client keys appear. Returns HTTP 429 when
  exceeded. Set requests to 0 to disable.
  **Behind a reverse proxy you must set `GENO_TRUSTED_PROXY`** (see below) —
  otherwise every external client is keyed by the proxy's IP and shares one
  bucket, so a single client can exhaust the whole service's budget and the
  per-client protection effectively does not exist.

### Running behind a reverse proxy

Every deployment topology in this document (ALB, Kubernetes ingress, Cloud
Run, Fly.io) terminates client connections at a proxy, so the server's TCP
peer is the proxy, not the client. Set `GENO_TRUSTED_PROXY` to the proxy's
address (the immediate upstream peer) so the server trusts the client IP from
the `X-Forwarded-For` header for rate-limiting and logging. Without it, per-IP
rate limiting keys on the proxy IP (one shared bucket for all clients). Only
set it when a trusted proxy actually fronts the server — trusting
`X-Forwarded-For` from an untrusted peer lets clients spoof their IP.
The client is the rightmost entry that is not the proxy itself, as `ip` or
`ip:port`. If that entry is not an address, the proxy's IP is used.

`GENO_TRUSTED_PROXY` also enables the public scheme from
`X-Forwarded-Proto` for same-origin browser checks. The immediate proxy must
overwrite that header with exactly `http` or `https`; duplicate or malformed
values fail closed. Without a matching trusted immediate peer, forwarded scheme
headers do not affect security decisions.

### Operator environment variables

Beyond the request-facing variables listed under [Options](#options), the
server reads these operator knobs (all optional; defaults in parentheses):

| Variable | Purpose |
| --- | --- |
| `GENO_TRUSTED_PROXY` | Immediate upstream proxy address; enables strict `X-Forwarded-For` client-IP trust and `X-Forwarded-Proto` scheme trust (unset — peer IP and connection scheme used) |
| `GENO_ALLOWED_ENV_NAMES` / `GENO_ALLOWED_ENV_PREFIXES` | Allowlist for the `env` capability; without one, granting `env` on `/run` is rejected |
| `GENO_SKIP_STARTUP_CHECKS` | Skip fail-closed startup checks (readiness reports those checks as skipped) |
| `GENO_MAX_REQUEST_BODY_BYTES` | Cap on `/run` and `/constrain` request body size |
| `GENO_MAX_REQUEST_HEADER_BYTES` | Aggregate request-line and header size cap before request dispatch (64 KiB) |
| `GENO_MAX_RESPONSE_BODY_BYTES` | Maximum serialized JSON response body (8 MiB); oversized results receive a fixed `413` response |
| `GENO_MAX_JSON_NESTING_DEPTH` | Maximum object/array nesting depth accepted in JSON request bodies (128) |
| `GENO_REQUEST_TIMEOUT_SECONDS` | Time a client has to send the whole request body (30 seconds) |
| `GENO_MAX_CONNECTIONS` | Connections open at once (64); at most half of them may be sending a request body |
| `GENO_SHUTDOWN_GRACE_SECONDS` | Time allowed for active requests to finish before forced cleanup (5 seconds) |
| `GENO_DEFAULT_MAX_STEPS` / `GENO_MAX_STEPS` | Default and hard cap for interpreter steps; the default is lowered to the cap when only the cap is set |
| `GENO_MAX_RECURSION_DEPTH` | Geno call depth for hosted runs (default 500; local lanes default to 10,000) |
| `GENO_MAX_MODULES` / `GENO_MAX_MODULE_SOURCE_BYTES` | Multi-module submission limits |
| `GENO_CONSTRAIN_WALL_CLOCK_SECONDS` | Wall-clock ceiling for `/constrain` |
| `GENO_SANDBOX_DEBUG` | Attach the sandbox worker traceback to server logs for compiler-bug diagnosis (off by default; log-only, never returned to clients) |

The repeatable `--allow-capability` CLI flag controls which capabilities
`POST /run` may grant (see `geno serve --help`).
- **Worker startup grace**: Spawned worker processes get a separate startup
  grace period before user-code wall time starts. Configure with
  `GENO_WORKER_STARTUP_GRACE_SECONDS` (default: 10s) for slower cold-start
  environments.
- **Worker process limits**: On platforms with `resource.setrlimit`, spawned
  workers apply operator-configured OS limits before hosted code runs:
  `GENO_WORKER_MAX_MEMORY_BYTES` (default: 536870912 on Darwin and 268435456
  elsewhere), `GENO_WORKER_MAX_CPU_TIME` (default:
  `GENO_MAX_WALL_CLOCK_SECONDS`), `GENO_WORKER_MAX_FILE_SIZE_BYTES` (default:
  0, meaning no file writes), and `GENO_WORKER_MAX_PROCESSES` (default: 1).
  Set memory or CPU limits to 0 to disable that specific cap. A run that
  reaches the CPU limit is answered with an E504 diagnostic. On Darwin, the
  memory value is a VM address-space growth budget above the already-spawned
  trusted worker's raw VM-map size. Before reading untrusted input, Geno probes
  XNU's actual soft-limit acceptance boundary to account for native, exotic,
  and translated VM maps without architecture or kernel-version assumptions.
  Any stricter inherited hard limit remains authoritative.
- **Bounded concurrency**: Limits simultaneous executions via
  `GENO_MAX_CONCURRENT_REQUESTS` (default: 16). A request counts once its body
  has arrived and is valid, so clients that stall while sending take no
  execution slot. They can hold at most half of `GENO_MAX_CONNECTIONS`; a
  further request then takes the place of the one that has been sending the
  longest, which is answered with HTTP 503.
- **Departed clients**: When a client closes its connection, or only its sending
  side, before the result is ready, the server stops the worker and frees the
  slot. `/metrics` counts the request with the outcome `client_gone`. This does
  not apply where the server itself was given TLS connections by an embedding
  application.

Hosted `/run` clients may set only these resource controls:

- `timeout`: positive seconds, capped by `GENO_MAX_TIMEOUT_SECONDS` (default: 5,
  or the cap if that is lower)
- `max_steps`: positive interpreter steps, capped by `GENO_MAX_STEPS`

Other sandbox resource limits are operator-controlled and fixed for the hosted
service: `max_memory_bytes`, `max_cpu_time`, `max_file_size_bytes`,
`max_processes`, `max_recursion_depth`, `max_output_length`,
`max_collection_size`, and `max_integer_bits`. Requests that include those
fields are rejected with HTTP 400 so clients cannot weaken or accidentally
depend on deployment-specific guardrails.
