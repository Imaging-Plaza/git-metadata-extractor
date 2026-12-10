# ruff: noqa: INP001, S603, S607
"""Start, check, smoke-test and stop a local GME development instance.

Standard library only, so it runs before (and independently of) the project's
dependencies and its tests run under `python -m unittest discover -s tests/dev`.
The server itself is launched with the interpreter running this script, so run
it with the project virtualenv (`.venv/bin/python` or `.venv-win/Scripts/python.exe`).

    python scripts/dev/instance.py up                 # mock providers, :1234
    python scripts/dev/instance.py up --mode live     # real APIs + GIMIE sidecar
    python scripts/dev/instance.py status
    python scripts/dev/instance.py smoke [SOURCE_URL] [--out result.json]
    python scripts/dev/instance.py down

Secrets: `up` generates a throwaway API token for the instance unless
`--token-from-env` is given. Tokens are passed through process environments
only, written to the git-ignored state file, and never printed. `.env` is read
(for live preflight and the GIMIE sidecar token), never written.

`smoke` also works against any running instance (for example the production
Compose stack): `smoke --api-url http://localhost:1234 --token-from-env`.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, NoReturn

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCES_LOCK = REPO_ROOT / "config" / "services" / "sources.lock.json"
#: What tools/deploy/docker-compose.yml builds from dev/open-pulse-sources when
#: SOURCES_IMAGE is unset.
LOCAL_SOURCES_IMAGE = "open-pulse-sources:local"
STATE_DIR = REPO_ROOT / ".cache" / "dev-instance"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = STATE_DIR / "server.log"
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "dev-instance"

GIMIE_IMAGE = os.getenv("GIMIE_API_IMAGE", "gme-gimie-api:0.7.2-gme.1")
GIMIE_CONTAINER = "gme-dev-gimie-api"
GIMIE_INTERNAL_PORT = 15400

#: The mock GitHub provider serves one fixture repository, whatever is asked.
MOCK_SOURCE_URL = "https://github.com/octocat/Hello-World"
LIVE_SOURCE_URL = "https://github.com/sdsc-ordes/gimie"

LIVE_REQUIRED_ENV = ("GME_GITHUB_TOKEN",)
TERMINAL_JOB_STATES = {"completed", "failed", "cancelled"}

#: Variables each preflight profile needs, by name only.
PREFLIGHT_REQUIRED: dict[str, tuple[str, ...]] = {
    "prod": ("API_TOKEN", "GME_GITHUB_TOKEN"),
    "live": LIVE_REQUIRED_ENV,
}
#: Non-secret switches worth seeing before a run, with the code's default.
#: `V2_USE_MOCK_PROVIDERS` defaults to true: a stack without it serves fixtures.
REPORTED_FLAGS: dict[str, str] = {
    "V2_USE_MOCK_PROVIDERS": "true",
    "V2_AGENT_RUNTIME_DEFAULT": "rule_based",
    "V2_SOURCE_MODE": "direct",
    "V2_SUBSTRATE_ENABLED": "false",
    "V2_PIPELINE_CACHE_ENABLED": "true",
    "V2_LINK_VERACITY_ENABLED": "true",
}


class InstanceError(RuntimeError):
    """A precondition failed; the message says what to do about it."""


def fail(message: str) -> NoReturn:
    raise InstanceError(message)


# --------------------------------------------------------------------------
# configuration helpers (pure, unit-tested)
# --------------------------------------------------------------------------


def parse_env_file(path: Path) -> dict[str, str]:
    """Read `KEY=VALUE` lines the way Compose and python-dotenv agree on.

    Handles comments, blank lines, `export ` prefixes and matching quotes. Not a
    full dotenv implementation: no interpolation, no multi-line values, which
    `.env.example` does not use.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        line = line.removeprefix("export ").strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:  # noqa: PLR2004
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def resolve_env(name: str, dotenv: dict[str, str]) -> str:
    """Process environment wins over `.env`, as it does for the server."""
    return os.environ.get(name) or dotenv.get(name, "")


def missing_names(names: tuple[str, ...], dotenv: dict[str, str]) -> list[str]:
    return [name for name in names if not resolve_env(name, dotenv).strip()]


def single_github_token(dotenv: dict[str, str]) -> str:
    """GIMIE accepts one PAT; GME_GITHUB_TOKEN may be a comma-separated pool."""
    explicit = resolve_env("GIMIE_ACCESS_TOKEN", dotenv).strip()
    if explicit:
        return explicit
    pool = resolve_env("GME_GITHUB_TOKEN", dotenv)
    return next((tok.strip() for tok in pool.split(",") if tok.strip()), "")


def server_command(python: str, host: str, port: int, *, reload: bool) -> list[str]:
    command = [
        python, "-m", "uvicorn", "git_metadata_extractor.app:app",
        "--host", host, "--port", str(port),
    ]
    if reload:
        command += [
            "--reload", "--reload-dir", "git_metadata_extractor",
            "--reload-include", "*.py",
        ]
    return command


def server_env(
    base: dict[str, str],
    *,
    mode: str,
    api_token: str | None,
    gimie_url: str | None,
    dotenv: dict[str, str] | None = None,
) -> dict[str, str]:
    """The instance's environment: `.env` < process environment < mode overrides.

    Mirrors `just`'s `dotenv-load` (the app reads most settings from the process
    environment at request time, so `.env` must be loaded before it starts), and
    the mode-specific values set here win over both. Each mode gets its own
    provider/pipeline cache, so mock results never answer a live request
    (AGENTS.md: one cache path per run profile).
    """
    env = {**(dotenv or {}), **base}
    env["PYTHONUNBUFFERED"] = "1"
    # Log lines carry emoji; a cp1252 Windows stream would raise on each one.
    env["PYTHONUTF8"] = "1"
    env["V2_USE_MOCK_PROVIDERS"] = "true" if mode == "mock" else "false"
    env["V2_PROVIDER_CACHE_PATH"] = str(STATE_DIR / mode / "providers.db")
    if api_token:
        env["API_TOKEN"] = api_token
    if gimie_url:
        env["GIMIE_API_URL"] = gimie_url
    return env


def summarize_result(result: dict[str, Any]) -> dict[str, Any]:
    """A short, printable digest of a `/v2/extract` response."""
    output = result.get("output") or {}
    graph = output.get("@graph", []) if isinstance(output, dict) else []
    types: Counter[str] = Counter()
    for node in graph:
        node_type = node.get("@type", "?")
        types[node_type if isinstance(node_type, str) else ",".join(node_type)] += 1
    report = result.get("run_report") or {}
    validations = [
        {key: v.get(key) for key in ("name", "status", "violations", "warnings")}
        for v in report.get("validations", []) or []
        if isinstance(v, dict)
    ]
    substrate = result.get("substrate") or {}
    return {
        "source_url": result.get("source_url"),
        "detected_type": result.get("detected_type"),
        "run_id": (result.get("stats") or {}).get("run_id"),
        "duration_ms": (result.get("stats") or {}).get("duration_ms"),
        "entities_by_type": dict(types.most_common()),
        "warnings": len(result.get("warnings") or []),
        "run_status": report.get("status"),
        "validations": validations,
        "substrate_graphs": len(substrate.get("@graph", [])) if substrate else 0,
    }


# --------------------------------------------------------------------------
# process / network helpers
# --------------------------------------------------------------------------


def port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, check=False,
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def spawn_detached(command: list[str], env: dict[str, str], log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("ab")
    kwargs: dict[str, Any] = {
        "cwd": REPO_ROOT, "env": env, "stdout": log, "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(command, **kwargs)
    return process.pid


def kill_tree(pid: int) -> None:
    """Stop the server and its reloader children."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, check=False,
        )
        return
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return
    os.killpg(pgid, signal.SIGTERM)
    for _ in range(20):
        if not pid_alive(pid):
            return
        time.sleep(0.25)
    os.killpg(pgid, signal.SIGKILL)


def http_json(
    method: str, url: str, *, token: str | None = None,
    body: dict[str, Any] | None = None, timeout: float = 30.0,
) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            return error.code, json.loads(payload or b"null")
        except json.JSONDecodeError:
            return error.code, payload.decode(errors="replace")[:500]


def wait_for_health(api_url: str, *, timeout: float, pid: int | None = None) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_error = "no response"
    while time.monotonic() < deadline:
        if pid is not None and not pid_alive(pid):
            fail("server process exited during startup; see the log tail above")
        try:
            status, payload = http_json("GET", f"{api_url}/v2/health", timeout=5)
            if status == 200 and isinstance(payload, dict):  # noqa: PLR2004
                return payload
            last_error = f"HTTP {status}"
        except (urllib.error.URLError, OSError) as error:
            last_error = str(error)
        time.sleep(1)
    fail(f"/v2/health did not answer within {timeout:.0f}s ({last_error})")


def log_tail(lines: int = 40) -> str:
    if not LOG_FILE.is_file():
        return ""
    return "\n".join(LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


def docker(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=False, env=env,
    )


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------


def load_state() -> dict[str, Any] | None:
    if not STATE_FILE.is_file():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    if os.name != "nt":
        STATE_FILE.chmod(0o600)


def public_state(state: dict[str, Any]) -> dict[str, Any]:
    """The state without its token, for printing."""
    return {k: v for k, v in state.items() if k != "api_token"}


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def start_gimie(port: int, dotenv: dict[str, str]) -> str:
    if docker("version", "--format", "{{.Server.Version}}").returncode != 0:
        fail("live mode needs Docker for the GIMIE sidecar (or pass --gimie-url)")
    running = docker("ps", "-q", "--filter", f"name=^{GIMIE_CONTAINER}$").stdout.strip()
    if running:
        print(f"reusing running container {GIMIE_CONTAINER}")
        return GIMIE_CONTAINER
    if docker("image", "inspect", GIMIE_IMAGE).returncode != 0:
        print(f"building {GIMIE_IMAGE} from tools/gimie-api ...")
        built = docker("build", "-t", GIMIE_IMAGE, str(REPO_ROOT / "tools" / "gimie-api"))
        if built.returncode != 0:
            fail(f"GIMIE image build failed:\n{built.stderr[-2000:]}")
    token = single_github_token(dotenv)
    if not token:
        fail("missing GME_GITHUB_TOKEN (or GIMIE_ACCESS_TOKEN) for the GIMIE sidecar")
    # `-e NAME` without a value makes the Docker CLI read it from its own
    # environment, so the token never appears on a command line.
    env = {**os.environ, "GITHUB_TOKEN": token, "ACCESS_TOKEN": token}
    started = docker(
        "run", "-d", "--rm", "--name", GIMIE_CONTAINER,
        "-p", f"127.0.0.1:{port}:{GIMIE_INTERNAL_PORT}",
        "-e", "GITHUB_TOKEN", "-e", "ACCESS_TOKEN", GIMIE_IMAGE,
        env=env,
    )
    if started.returncode != 0:
        fail(f"could not start {GIMIE_CONTAINER}:\n{started.stderr[-2000:]}")
    return GIMIE_CONTAINER


def cmd_up(args: argparse.Namespace) -> int:
    existing = load_state()
    if existing and pid_alive(int(existing.get("pid", 0))):
        print(f"an instance is already running: {existing['api_url']} (pid {existing['pid']})")
        print("run `instance.py down` first, or `instance.py status`")
        return 1

    if importlib_missing("uvicorn"):
        fail(
            f"{sys.executable} cannot import uvicorn; run this script with the "
            "project virtualenv (.venv/bin/python or .venv-win/Scripts/python.exe)",
        )
    if not port_is_free(args.host, args.port):
        fail(f"port {args.port} is busy on {args.host}; pass --port")

    dotenv = parse_env_file(REPO_ROOT / ".env")
    gimie_url, container = prepare_live(args, dotenv) if args.mode == "live" else (None, None)
    api_token, auth_origin, injected = choose_api_token(args, dotenv)

    env = server_env(
        dict(os.environ), mode=args.mode, api_token=injected, gimie_url=gimie_url, dotenv=dotenv,
    )
    command = server_command(sys.executable, args.host, args.port, reload=not args.no_reload)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE.write_text("", encoding="utf-8")
    pid = spawn_detached(command, env, LOG_FILE)
    api_url = f"http://{'127.0.0.1' if args.host in {'0.0.0.0', '::'} else args.host}:{args.port}"  # noqa: S104
    state = {
        "pid": pid, "mode": args.mode, "api_url": api_url, "reload": not args.no_reload,
        "token_source": auth_origin, "api_token": api_token,
        "gimie_container": container, "gimie_url": gimie_url,
        "log": str(LOG_FILE), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    save_state(state)
    try:
        health = wait_for_health(api_url, timeout=args.wait, pid=pid)
    except InstanceError:
        print(log_tail())
        cmd_down(argparse.Namespace())
        raise
    print(json.dumps({"instance": public_state(state), "health": health}, indent=2))
    print(f"\nSwagger UI: {api_url}/docs   log: {LOG_FILE}")
    print(f"token: {auth_origin} (stored in {STATE_FILE}, not printed)")
    return 0


def prepare_live(args: argparse.Namespace, dotenv: dict[str, str]) -> tuple[str, str | None]:
    """Check live-mode credentials and make a GIMIE sidecar reachable: (url, container)."""
    missing = missing_names(LIVE_REQUIRED_ENV, dotenv)
    if missing:
        fail(f"live mode needs {', '.join(missing)} in the environment or .env")
    if args.gimie_url:
        return args.gimie_url, None
    if not port_is_free("127.0.0.1", args.gimie_port):
        fail(f"GIMIE port {args.gimie_port} is busy; pass --gimie-port or --gimie-url")
    return f"http://127.0.0.1:{args.gimie_port}", start_gimie(args.gimie_port, dotenv)


def choose_api_token(args: argparse.Namespace, dotenv: dict[str, str]) -> tuple[str, str, str | None]:
    """(token, where it came from, value to inject into the server env or None)."""
    if args.token_from_env:
        configured = resolve_env("API_TOKEN", dotenv)
        if not configured:
            fail("--token-from-env given but API_TOKEN is not set")
        return configured, "env", None
    generated = secrets.token_urlsafe(32)
    return generated, "generated", generated


def importlib_missing(module: str) -> bool:
    import importlib.util  # noqa: PLC0415

    return importlib.util.find_spec(module) is None


def cmd_status(_args: argparse.Namespace) -> int:
    state = load_state()
    if not state:
        print("no dev instance recorded")
        return 1
    alive = pid_alive(int(state.get("pid", 0)))
    print(json.dumps({"instance": public_state(state), "process_alive": alive}, indent=2))
    if not alive:
        return 1
    try:
        print(json.dumps(wait_for_health(state["api_url"], timeout=5), indent=2))
    except InstanceError as error:
        print(f"health: {error}")
        return 1
    return 0


def cmd_down(_args: argparse.Namespace) -> int:
    state = load_state()
    if not state:
        print("no dev instance recorded")
        return 0
    pid = int(state.get("pid", 0))
    if pid and pid_alive(pid):
        kill_tree(pid)
        print(f"stopped server pid {pid}")
    container = state.get("gimie_container")
    if container:
        docker("stop", container)
        print(f"stopped {container}")
    STATE_FILE.unlink(missing_ok=True)
    return 0


def slug_for(source_url: str) -> str:
    path = urllib.parse.urlparse(source_url if "://" in source_url else f"https://{source_url}").path
    return "--".join(part for part in path.strip("/").split("/") if part) or "extraction"


def cmd_smoke(args: argparse.Namespace) -> int:
    state = load_state() or {}
    dotenv = parse_env_file(REPO_ROOT / ".env")
    api_url = (args.api_url or state.get("api_url") or "http://127.0.0.1:1234").rstrip("/")
    if args.token_from_env or not state or args.api_url:
        token = resolve_env("API_TOKEN", dotenv)
    else:
        token = state.get("api_token", "")
    if not token:
        fail("no API token: start an instance with `up`, or set API_TOKEN")

    mode = state.get("mode") if not args.api_url else None
    source_url = args.source_url or (MOCK_SOURCE_URL if mode == "mock" else LIVE_SOURCE_URL)
    body: dict[str, Any] = {
        "source_url": source_url, "output_format": "jsonld",
        "include_run_report": True, "refresh": args.refresh,
    }
    if args.runtime:
        body["agent_runtime"] = args.runtime
    if args.source_mode:
        body["source_mode"] = args.source_mode

    status, accepted = http_json("POST", f"{api_url}/v2/extract", token=token, body=body)
    if status not in {200, 202} or not isinstance(accepted, dict):
        fail(f"POST /v2/extract -> HTTP {status}: {accepted}")
    job_id = accepted["job_id"]
    print(f"job {job_id} submitted for {source_url}")

    deadline = time.monotonic() + args.timeout
    job_status = accepted.get("status", "pending")
    while job_status not in TERMINAL_JOB_STATES:
        if time.monotonic() > deadline:
            fail(f"job {job_id} still {job_status} after {args.timeout}s")
        time.sleep(2)
        _, compact = http_json("GET", f"{api_url}/v2/crawl/{job_id}", token=token)
        job_status = compact.get("status", job_status) if isinstance(compact, dict) else job_status

    status, job = http_json("GET", f"{api_url}/v2/jobs/{job_id}", token=token, timeout=120)
    if job_status != "completed" or not isinstance(job, dict) or not job.get("result"):
        error = job.get("error") if isinstance(job, dict) else job
        fail(f"job {job_id} ended {job_status}: {error}")

    result = job["result"]
    out = Path(args.out) if args.out else DEFAULT_OUT_DIR / f"{slug_for(source_url)}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summarize_result(result), indent=2))
    print(f"\nfull response: {out}")
    return 0


def effective_flags(dotenv: dict[str, str]) -> dict[str, str]:
    return {name: resolve_env(name, dotenv) or f"{default} (default)" for name, default in REPORTED_FLAGS.items()}


def sources_row(dotenv: dict[str, str]) -> tuple[str, str, str]:
    """The sources preflight row: a published image, or the checkout compose builds.

    Compose builds `open-pulse-sources:local` from `dev/open-pulse-sources` unless
    `SOURCES_IMAGE` names another image. A published image needs no checkout, only
    the version `config/services/sources.lock.json` pairs with this release.
    """
    image = resolve_env("SOURCES_IMAGE", dotenv).strip()
    if image and image != LOCAL_SOURCES_IMAGE:
        lock = json.loads(SOURCES_LOCK.read_text(encoding="utf-8"))
        version = str(lock.get("version", ""))
        if image.rsplit(":", 1)[-1] == version:
            return ("ok", "sources image", f"{image} (the lock pairs with {version})")
        return ("warn", "sources image", f"{image}: the lock pairs with {version}")
    check = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "dev" / "sources_checkout.py"),
            "--check",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    detail = (check.stdout or check.stderr).strip().splitlines()
    return (
        "ok" if check.returncode == 0 else "FAIL",
        "sources checkout vs lock",
        detail[-1] if detail else f"exit {check.returncode}",
    )


def cmd_preflight(args: argparse.Namespace) -> int:
    """Report readiness by name and status only; never prints a value of a secret."""
    dotenv = parse_env_file(REPO_ROOT / ".env")
    rows: list[tuple[str, str, str]] = []  # (status, check, detail)

    env_file = REPO_ROOT / ".env"
    rows.append(("ok" if env_file.is_file() else "FAIL", ".env", "present" if env_file.is_file() else "missing"))
    missing = missing_names(PREFLIGHT_REQUIRED[args.profile], dotenv)
    rows.append((
        "FAIL" if missing else "ok", "required variables",
        f"missing: {', '.join(missing)}" if missing else ", ".join(PREFLIGHT_REQUIRED[args.profile]),
    ))
    docker_ok = docker("version", "--format", "{{.Server.Version}}").returncode == 0
    rows.append(("ok" if docker_ok else "FAIL", "docker daemon", "reachable" if docker_ok else "not reachable"))
    if args.profile == "prod":
        compose_ok = docker("compose", "version").returncode == 0
        rows.append(("ok" if compose_ok else "FAIL", "docker compose", "available" if compose_ok else "missing"))
        rows.append(sources_row(dotenv))
        for name, default in (("APP_PORT", "1234"), ("SOURCES_PORT", "8080")):
            port = int(resolve_env(name, dotenv) or default)
            free = port_is_free("127.0.0.1", port) and port_is_free("0.0.0.0", port)  # noqa: S104
            rows.append(("ok" if free else "warn", f"port {port} ({name})", "free" if free else "busy (stack already up?)"))

    flags = effective_flags(dotenv)
    if not flags["V2_USE_MOCK_PROVIDERS"].lower().startswith("false"):
        rows.append(("warn", "V2_USE_MOCK_PROVIDERS", "not false: the API will serve fixture data"))
    width = max(len(check) for _, check, _ in rows)
    for status, check_name, detail in rows:
        print(f"[{status:>4}] {check_name:<{width}}  {detail}")
    print("\neffective flags (process env > .env > code default):")
    for name, value in flags.items():
        print(f"  {name}={value}")
    return 1 if any(status == "FAIL" for status, _, _ in rows) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="start a local instance in the background")
    up.add_argument("--mode", choices=("mock", "live"), default="mock")
    up.add_argument("--host", default="127.0.0.1")
    up.add_argument("--port", type=int, default=int(os.getenv("PORT", "1234")))
    up.add_argument("--no-reload", action="store_true", help="disable auto-reload")
    up.add_argument("--token-from-env", action="store_true", help="use API_TOKEN from env/.env")
    up.add_argument("--gimie-port", type=int, default=7000, help="host port for the GIMIE sidecar")
    up.add_argument("--gimie-url", help="use an already running GIMIE sidecar instead")
    up.add_argument("--wait", type=float, default=90.0, help="seconds to wait for /v2/health")
    up.set_defaults(func=cmd_up)

    sub.add_parser("status", help="show the recorded instance and its health").set_defaults(func=cmd_status)
    sub.add_parser("down", help="stop the instance and its sidecar").set_defaults(func=cmd_down)

    smoke = sub.add_parser("smoke", help="run one extraction job and summarize it")
    smoke.add_argument("source_url", nargs="?")
    smoke.add_argument("--api-url", help="target another instance (implies the env token)")
    smoke.add_argument("--token-from-env", action="store_true")
    smoke.add_argument("--runtime", choices=("rule_based", "hybrid", "llm"))
    smoke.add_argument("--source-mode", choices=("direct", "snapshot"))
    smoke.add_argument("--refresh", action="store_true", help="bypass caches for this run")
    smoke.add_argument("--timeout", type=float, default=900.0)
    smoke.add_argument("--out", help="where to save the full response JSON")
    smoke.set_defaults(func=cmd_smoke)

    preflight = sub.add_parser("preflight", help="check prerequisites without starting anything")
    preflight.add_argument("--profile", choices=tuple(PREFLIGHT_REQUIRED), default="prod")
    preflight.set_defaults(func=cmd_preflight)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except InstanceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
