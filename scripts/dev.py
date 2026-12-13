#!/usr/bin/env python3
"""ConnectPlus developer commands. Same on Windows, macOS and Linux.

Needs only Python 3.10+, Docker and Node 22. uv and pnpm are used when installed;
without uv, tests and lint run inside a throwaway Docker container instead.

    python scripts/dev.py setup      # create .env, pick free ports, check your tools
    python scripts/dev.py up         # start the stack  -> http://localhost:8000
    python scripts/dev.py smoke      # end-to-end check through the gateway
    python scripts/dev.py web        # web app           -> http://localhost:3000
    python scripts/dev.py ci         # everything GitHub CI runs, locally

Run `python scripts/dev.py -h` for the full list.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "infra" / "docker-compose.yml"
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
NETWORK = "connectplus_default"  # compose project "connectplus" + "_default"
UV_IMAGE = "ghcr.io/astral-sh/uv:python3.12-bookworm-slim"
PNPM_VERSION = "10.28.0"

DEFAULT_PORTS = {
    "POSTGRES_PORT": 5432,
    "REDIS_PORT": 6379,
    "GATEWAY_PORT": 8000,
    "KONG_ADMIN_PORT": 8001,
    "MAIL_UI_PORT": 8025,
    "WEB_PORT": 3000,
    "SCYLLA_PORT": 9042,
    "KAFKA_PORT": 19092,
}


# ---------------------------------------------------------------- helpers


def read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def port(name: str) -> int:
    return int(read_env().get(name, DEFAULT_PORTS[name]))


def run(cmd: list[str], env: dict[str, str] | None = None, check: bool = True) -> int:
    print("$", " ".join(cmd), flush=True)
    code = subprocess.run(cmd, cwd=ROOT, env={**os.environ, **(env or {})}).returncode
    if check and code != 0:
        sys.exit(code)
    return code


def compose(*args: str, check: bool = True) -> int:
    cmd = ["docker", "compose", "-f", str(COMPOSE_FILE)]
    if ENV_FILE.exists():
        cmd += ["--env-file", str(ENV_FILE)]
    return run(cmd + list(args), check=check)


def tool(name: str) -> str | None:
    return shutil.which(name)


def pnpm() -> list[str]:
    if found := tool("pnpm"):
        return [found]
    npx = tool("npx")
    if not npx:
        sys.exit("Node.js is not installed: get Node 22 from https://nodejs.org")
    return [npx, "-y", f"pnpm@{PNPM_VERSION}"]


def port_in_use(p: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", p)) == 0


def stack_running() -> bool:
    out = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "ps", "-q"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return bool(out.stdout.strip())


def in_python_container(script: str, env: dict[str, str] | None = None) -> None:
    """Run a shell script with uv + the repo's Python deps, inside Docker.

    The repo is mounted read-only and copied in, so nothing is written to your
    checkout. The container joins the compose network to reach postgres and redis."""
    envs: list[str] = []
    for key, value in {
        "UV_PROJECT_ENVIRONMENT": "/venv",
        "UV_LINK_MODE": "copy",
        **(env or {}),
    }.items():
        envs += ["-e", f"{key}={value}"]
    prepare = (
        "mkdir -p /work && cd /src && "
        "cp -r pyproject.toml uv.lock libs services scripts /work/ && cd /work && "
        "find . -name __pycache__ -prune -exec rm -rf {} + && "
        "uv sync --frozen -q && "
    )
    run(
        ["docker", "run", "--rm", "--network", NETWORK]
        + ["-v", f"{ROOT}:/src:ro", "-v", "connectplus-uv-cache:/root/.cache/uv"]
        + envs
        + [UV_IMAGE, "sh", "-ec", prepare + script]
    )


def need_stack() -> None:
    if not stack_running():
        sys.exit("The stack is not running. Start it with:  python scripts/dev.py up")


# ---------------------------------------------------------------- commands


def cmd_setup(_: argparse.Namespace) -> None:
    """Create .env, move any clashing host ports, report missing tools."""
    if not ENV_FILE.exists():
        shutil.copy(ENV_EXAMPLE, ENV_FILE)
        print("Created .env from .env.example")

    text = ENV_FILE.read_text(encoding="utf-8")
    env = read_env()
    running = stack_running()
    taken: set[int] = set()
    for name, default in DEFAULT_PORTS.items():
        current = int(env.get(name, default))
        if running or not port_in_use(current):
            taken.add(current)
            continue
        new = current + 1
        while port_in_use(new) or new in taken:
            new += 1
        taken.add(new)
        if f"{name}=" in text:
            text = text.replace(f"{name}={env.get(name, default)}", f"{name}={new}")
        else:
            text += f"\n{name}={new}\n"
        print(f"  {name}: {current} is busy, using {new}")
    # Keep the URLs used outside Docker in step with the chosen ports.
    env_now = dict(
        line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#")
    )
    pg, rd = env_now.get("POSTGRES_PORT", "5432"), env_now.get("REDIS_PORT", "6379")
    lines = []
    for line in text.splitlines():
        if line.startswith("DATABASE_URL="):
            line = f"DATABASE_URL=postgresql+asyncpg://connectplus:connectplus@localhost:{pg}/auth"
        elif line.startswith("REDIS_URL="):
            line = f"REDIS_URL=redis://localhost:{rd}/0"
        lines.append(line)
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\nPorts (from .env):")
    for name in DEFAULT_PORTS:
        print(f"  {name:<16} {port(name)}")

    print("\nTools:")
    checks = {
        "docker": "required: https://docs.docker.com/get-docker/",
        "node": "required for the web app: https://nodejs.org (v22)",
        "uv": "optional: without it tests run in Docker. https://docs.astral.sh/uv/",
        "pnpm": f"optional: falls back to `npx pnpm@{PNPM_VERSION}`",
    }
    for name, hint in checks.items():
        print(f"  {name:<7} {'ok' if tool(name) else 'missing - ' + hint}")


def cmd_install(_: argparse.Namespace) -> None:
    """Install Python (uv) and JS (pnpm) dependencies."""
    if tool("uv"):
        run(["uv", "sync"])
    else:
        print("uv not found: skipping the local Python env (tests will run in Docker).")
    run(pnpm() + ["install"])


def print_urls() -> None:
    gw, mail = port("GATEWAY_PORT"), port("MAIL_UI_PORT")
    print(
        f"\n  Gateway   http://localhost:{gw}"
        f"\n  API docs  http://localhost:{gw}/auth/docs   http://localhost:{gw}/chat/docs"
        f"\n  Sockets   ws://localhost:{gw}/ws"
        f"\n  Emails    http://localhost:{mail}   (Mailpit catches every email)"
        f"\n  Web app   python scripts/dev.py web  ->  http://localhost:{port('WEB_PORT')}\n"
    )


def cmd_up(args: argparse.Namespace) -> None:
    """Start the stack (add --full for RabbitMQ and MinIO too)."""
    profile = ["--profile", "full"] if args.full else []
    compose(*profile, "up", "-d", "--build", "--wait")
    print_urls()


def cmd_infra(_: argparse.Namespace) -> None:
    """Start only Postgres, Redis and Mailpit (to run services on your machine)."""
    compose("up", "-d", "--wait", "postgres", "redis", "mailpit")


def cmd_down(_: argparse.Namespace) -> None:
    """Stop containers, keep data."""
    compose("--profile", "full", "down")


def cmd_nuke(_: argparse.Namespace) -> None:
    """Stop containers and delete all data volumes."""
    compose("--profile", "full", "down", "-v")


def cmd_logs(args: argparse.Namespace) -> None:
    """Follow logs, e.g. `logs auth`."""
    compose("logs", "-f", *args.services, check=False)


def cmd_ps(_: argparse.Namespace) -> None:
    """List running containers."""
    compose("ps")


def cmd_smoke(_: argparse.Namespace) -> None:
    """End-to-end check through the gateway."""
    need_stack()
    run(
        [sys.executable, str(ROOT / "scripts" / "smoke.py")],
        env={
            # 127.0.0.1, not localhost: Docker Desktop on Windows sometimes leaves a
            # stuck IPv6 (::1) relay on published ports, and "localhost" may pick it.
            "GW": f"http://127.0.0.1:{port('GATEWAY_PORT')}",
            "MAIL": f"http://127.0.0.1:{port('MAIL_UI_PORT')}",
            "WEB_ORIGIN": f"http://localhost:{port('WEB_PORT')}",
        },
    )


def cmd_lint(_: argparse.Namespace) -> None:
    """Ruff lint + format check."""
    script = "uv run ruff check . && uv run ruff format --check ."
    if tool("uv"):
        run(["uv", "run", "ruff", "check", "."])
        run(["uv", "run", "ruff", "format", "--check", "."])
    else:
        need_stack()
        in_python_container(script)


def cmd_fmt(_: argparse.Namespace) -> None:
    """Auto-format Python (needs uv)."""
    if not tool("uv"):
        sys.exit("fmt rewrites your files, so it needs uv installed locally.")
    run(["uv", "run", "ruff", "check", "--fix", "."])
    run(["uv", "run", "ruff", "format", "."])


def cmd_test(args: argparse.Namespace) -> None:
    """Python tests (SQLite + the stack's Redis). --pg also runs them on Postgres."""
    need_stack()
    if tool("uv"):
        env = {
            "TEST_REDIS_URL": f"redis://localhost:{port('REDIS_PORT')}/15",
            "TEST_SCYLLA_HOSTS": "localhost",
        }
        run(["uv", "run", "pytest", "-q"], env=env)
        if args.pg:
            reset_db("auth_test")
            pg = f"postgresql+asyncpg://connectplus:connectplus@localhost:{port('POSTGRES_PORT')}"
            run(
                ["uv", "run", "pytest", "-q", "services"],
                env={**env, "TEST_DATABASE_URL": f"{pg}/auth_test"},
            )
        return
    script = "uv run pytest -q"
    if args.pg:
        reset_db("auth_test")
        script += " && TEST_DATABASE_URL=$PG/auth_test uv run pytest -q services"
    in_python_container(script, env=CONTAINER_ENV)


CONTAINER_ENV = {
    "TEST_REDIS_URL": "redis://redis:6379/15",
    "TEST_SCYLLA_HOSTS": "scylla",  # chat store contract tests also run on real Scylla
    "PG": "postgresql+asyncpg://connectplus:connectplus@postgres:5432",
}


def reset_db(name: str) -> None:
    """Drop and recreate a scratch database, so tests never touch the dev `auth` db."""
    for sql in (f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", f"CREATE DATABASE {name}"):
        compose(
            "exec", "-T", "postgres", "psql", "-q", "-U", "connectplus", "-d", "postgres", "-c", sql
        )


def cmd_ci(_: argparse.Namespace) -> None:
    """Run the same checks as GitHub CI: lint, tests (SQLite + Postgres), migration
    drift, the web typecheck and build. Runs Python in Docker, so uv isn't needed."""
    need_stack()
    reset_db("auth_test")
    reset_db("auth_migrate")
    print("\n== Python: lint, tests on SQLite and Postgres, migrations match models")
    in_python_container(
        "uv run ruff check . && uv run ruff format --check . && "
        "uv run pytest -q && "
        "TEST_DATABASE_URL=$PG/auth_test uv run pytest -q services && "
        "cd services/auth && DATABASE_URL=$PG/auth_migrate uv run alembic upgrade head && "
        "DATABASE_URL=$PG/auth_migrate uv run alembic check",
        env=CONTAINER_ENV,
    )
    print("\n== Web: typecheck and production build")
    run(pnpm() + ["install", "--frozen-lockfile"])
    run(pnpm() + ["--filter", "web", "typecheck"])
    run(pnpm() + ["--filter", "web", "build"])
    print("\n== End to end through the gateway")
    cmd_smoke(_)
    print("\nAll CI checks passed.")


def cmd_web(_: argparse.Namespace) -> None:
    """Run the web app in dev mode."""
    web, gw = port("WEB_PORT"), port("GATEWAY_PORT")
    if port_in_use(web):
        sys.exit(f"Port {web} is busy. Set WEB_PORT in .env (or run `dev.py setup`).")
    print(f"Web app on http://localhost:{web}  (API: http://localhost:{gw})")
    run(
        pnpm() + ["--filter", "web", "exec", "next", "dev", "-p", str(web)],
        env={"NEXT_PUBLIC_API_URL": f"http://localhost:{gw}"},
        check=False,
    )


# ---------------------------------------------------------------- CLI


def main() -> None:
    parser = argparse.ArgumentParser(prog="dev.py", description="ConnectPlus developer commands")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, fn, **kwargs) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=(fn.__doc__ or "").strip().splitlines()[0], **kwargs)
        p.set_defaults(fn=fn)
        return p

    add("setup", cmd_setup)
    add("install", cmd_install)
    add("up", cmd_up).add_argument("--full", action="store_true", help="also RabbitMQ, MinIO")
    add("infra", cmd_infra)
    add("down", cmd_down)
    add("nuke", cmd_nuke)
    add("logs", cmd_logs).add_argument("services", nargs="*")
    add("ps", cmd_ps)
    add("smoke", cmd_smoke)
    add("lint", cmd_lint)
    add("fmt", cmd_fmt)
    add("test", cmd_test).add_argument("--pg", action="store_true", help="also run on Postgres")
    add("ci", cmd_ci)
    add("web", cmd_web)

    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
