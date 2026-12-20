"""M1A-002 (test privileges stay on the disposable test server) and M1A-003
(passwords never appear in process arguments, logs or command output).

Static checks read compose.yaml and the init scripts and always run. The live
checks (marker ``docker``) render the real compose configuration with synthetic
credentials, start throwaway containers from it (no ports, no volumes, removed
afterwards) with a psql shim that records every psql argument list, and then
inspect roles, arguments and logs. They are skipped with a visible reason when
Docker is unavailable; WA_REQUIRE_DOCKER=1 makes that a failure.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SHARED = REPO / "deploy/postgres/initdb/10-walloc-roles.sh"
TEST_ONLY = REPO / "deploy/postgres/initdb-test/20-walloc-test-admin.sh"
SCRIPTS = (SHARED, TEST_ONLY)
TEST_PRIVILEGES = ("wa_test_admin", "pg_signal_backend", "pg_read_all_stats", "CREATEDB")
REAL_PSQL = "/usr/lib/postgresql/16/bin/psql"
ARGV_LOG = "/tmp/walloc-psql-argv.log"


def _compose() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load((REPO / "compose.yaml").read_text("utf-8")))


def _service(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], _compose()["services"][name])


def _binds(service: dict[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for volume in service.get("volumes", []):
        source, target = str(volume).split(":")[:2]
        if source.startswith("./"):
            pairs.append((source, target))
    return pairs


# --- static: development configuration ----------------------------------------------------------
def test_development_service_never_receives_test_admin_configuration() -> None:
    dev = _service("db")
    env = cast(dict[str, Any], dev["environment"])
    assert not [k for k in env if "TEST" in k.upper()]
    assert not [v for v in env.values() if "TEST" in str(v).upper()]
    assert _binds(dev) == [
        (
            "./deploy/postgres/initdb/10-walloc-roles.sh",
            "/docker-entrypoint-initdb.d/10-walloc-roles.sh",
        )
    ]
    assert "profiles" not in dev


def test_test_service_adds_only_the_test_admin_script_and_password() -> None:
    test = _service("db-test")
    env = cast(dict[str, Any], test["environment"])
    dev_env = cast(dict[str, Any], _service("db")["environment"])
    assert set(env) - set(dev_env) == {"WA_TEST_ADMIN_PASSWORD"}
    assert test["profiles"] == ["test"]
    assert _binds(test) == [
        *_binds(_service("db")),
        (
            "./deploy/postgres/initdb-test/20-walloc-test-admin.sh",
            "/docker-entrypoint-initdb.d/20-walloc-test-admin.sh",
        ),
    ]
    assert "tmpfs" in test and "/var/lib/postgresql/data" in test["tmpfs"]


def test_every_bind_source_exists_and_shared_script_has_no_test_privileges() -> None:
    for name in ("db", "db-test"):
        for source, _ in _binds(_service(name)):
            assert (REPO / source).is_file(), source
    shared = SHARED.read_text("utf-8")
    for word in TEST_PRIVILEGES:
        assert word not in shared, word
    test_only = TEST_ONLY.read_text("utf-8")
    assert all(word in test_only for word in TEST_PRIVILEGES)
    assert list((REPO / "deploy/postgres/initdb").iterdir()) == [SHARED]


# --- static: passwords never reach argv, tracing or logs -------------------------------------
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_init_script_reads_passwords_with_getenv_only(script: Path) -> None:
    text = script.read_text("utf-8")
    code = [line for line in text.splitlines() if not line.lstrip().startswith(("#", "--"))]
    assert not any(re.search(r"set\s+-[a-z]*x", line) for line in code), "shell tracing"
    expanded = re.compile(r"(^|\s)(-v|--set|--variable)[\s=]+\w+=\S*\$")
    assert not any(expanded.search(line) for line in code), "psql -v var=$VALUE in argv"
    assert "\\set VERBOSITY terse" in text
    assert "SET log_min_error_statement = 'panic';" in text
    assert "SET log_statement = 'none';" in text
    for line in code:
        if "PASSWORD" not in line:
            continue
        allowed = (
            re.fullmatch(r': "\$\{WA_[A-Z_]+_PASSWORD:\?[^}$]*\}"', line.strip())
            or re.fullmatch(r"\\getenv \w+ WA_[A-Z_]+_PASSWORD", line.strip())
            or re.search(r"PASSWORD :'\w+'", line)  # psql's safe SQL-literal quoting
        )
        assert allowed, f"unexpected use of a password: {line.strip()[:40]}"
    assert not re.search(r"PASSWORD :\w", text), "unquoted psql variable"


def test_local_ci_never_traces_or_renders_configuration() -> None:
    ci = (REPO / "scripts/ci-local.sh").read_text("utf-8")
    assert not re.search(r"set\s+-[a-z]*x", ci)
    assert " config" not in ci


# --- live: the real configurations, synthetic credentials -----------------------------------
@pytest.fixture(scope="module")
def docker() -> str:
    path = shutil.which("docker")
    ok = (
        path is not None
        and subprocess.run([path, "info"], capture_output=True, check=False, timeout=60).returncode
        == 0
    )
    if not ok or path is None:
        message = "Docker is not available for the live provisioning checks"
        if os.environ.get("WA_REQUIRE_DOCKER") == "1":
            pytest.fail(message + " (WA_REQUIRE_DOCKER=1)", pytrace=False)
        pytest.skip(message + "; set WA_REQUIRE_DOCKER=1 to make this a failure")
    return path


@dataclass(frozen=True)
class Markers:
    superuser: str
    owner: str
    app: str
    admin: str

    def all(self) -> tuple[str, ...]:
        return (self.superuser, self.owner, self.app, self.admin)


@pytest.fixture(scope="module")
def markers() -> Markers:
    tag = uuid.uuid4().hex[:12]
    # Apostrophes exercise psql's SQL-literal quoting (:'var' doubles them).
    return Markers(f"SynSuper{tag}", f"SynOwn'er{tag}", f"SynApp{tag}", f"SynAdm'in{tag}")


def _render(docker: str, tmp: Path, markers: Markers, with_admin: bool) -> dict[str, Any]:
    env_file = tmp / f"synthetic-{with_admin}.env"
    lines = [
        f"WA_PG_SUPERUSER_PASSWORD={markers.superuser}",
        f'WA_PG_OWNER_PASSWORD="{markers.owner}"',
        f"WA_PG_APP_PASSWORD={markers.app}",
    ]
    if with_admin:
        lines.append(f'WA_PG_TEST_ADMIN_PASSWORD="{markers.admin}"')
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    args = [docker, "compose", "-f", str(REPO / "compose.yaml"), "--env-file", str(env_file)]
    if with_admin:
        args += ["--profile", "test"]
    done = subprocess.run(
        [*args, "config", "--format", "json"],
        capture_output=True,
        check=False,
        timeout=120,
        env={k: v for k, v in os.environ.items() if not k.startswith("WA_")},
    )
    assert done.returncode == 0, "docker compose config failed"  # output not shown: credentials
    return cast(dict[str, Any], json.loads(done.stdout))["services"]


def _shim_tar() -> bytes:
    script = (f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> {ARGV_LOG}\nexec {REAL_PSQL} "$@"\n').encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        folder = tarfile.TarInfo("walloc-shim")
        folder.type, folder.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(folder)
        shim = tarfile.TarInfo("walloc-shim/psql")
        shim.mode, shim.size = 0o755, len(script)
        tar.addfile(shim, io.BytesIO(script))
    return buffer.getvalue()


@dataclass
class Started:
    name: str
    docker: str

    def run(
        self, *args: str, check: bool = True, user: str = "root"
    ) -> subprocess.CompletedProcess[bytes]:
        done = subprocess.run(
            [self.docker, "exec", "-u", user, self.name, *args],
            capture_output=True,
            check=False,
            timeout=120,
        )
        if check:
            assert done.returncode == 0, f"docker exec {args[0]} failed"
        return done

    def sql(self, query: str) -> list[str]:
        out = self.run("psql", "-U", "wa_superuser", "-d", "postgres", "-Atc", query).stdout
        return out.decode().split()

    def logs(self) -> str:
        done = subprocess.run(
            [self.docker, "logs", self.name], capture_output=True, check=False, timeout=60
        )
        return (done.stdout + done.stderr).decode("utf-8", "replace")


def _start(docker: str, spec: dict[str, Any]) -> Iterator[Started]:
    name = f"walloc-provcheck-{uuid.uuid4().hex[:10]}"
    image_path = (
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/lib/postgresql/16/bin"
    )
    args = [docker, "create", "--name", name, "--label", "walloc-provcheck=1"]
    for key, value in cast(dict[str, str], spec["environment"]).items():
        args += ["-e", f"{key}={value}"]
    args += ["-e", f"PATH=/walloc-shim:{image_path}", "--tmpfs", "/var/lib/postgresql/data"]
    for volume in spec.get("volumes", []):
        if volume["type"] == "bind":
            args += [
                "--mount",
                f"type=bind,source={volume['source']},target={volume['target']},readonly",
            ]
    args.append(spec["image"])
    assert subprocess.run(args, capture_output=True, check=False, timeout=120).returncode == 0
    started = Started(name, docker)
    try:
        copied = subprocess.run(
            [docker, "cp", "-", f"{name}:/"], input=_shim_tar(), capture_output=True, timeout=60
        )
        assert copied.returncode == 0, copied.stderr.decode(errors="replace")[:200]
        assert (
            subprocess.run([docker, "start", name], capture_output=True, timeout=60).returncode == 0
        )
        deadline = time.monotonic() + 120
        while "PostgreSQL init process complete" not in started.logs():
            assert time.monotonic() < deadline, "container initialization did not finish"
            assert (
                "exited"
                not in subprocess.run(
                    [docker, "inspect", "-f", "{{.State.Status}}", name], capture_output=True
                ).stdout.decode()
            ), "container exited during initialization"
            time.sleep(0.5)
        while started.run(
            "pg_isready", "-U", "wa_superuser", "-d", "postgres", check=False
        ).returncode:
            assert time.monotonic() < deadline
            time.sleep(0.5)
        yield started
    finally:
        subprocess.run([docker, "rm", "-f", "-v", name], capture_output=True, timeout=60)


ROLES = "SELECT rolname FROM pg_roles WHERE rolname NOT LIKE 'pg\\_%' ORDER BY 1"
GRANTED = (
    "SELECT r.rolname || ':' || g.rolname FROM pg_auth_members m "
    "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles r ON r.oid = m.member "
    "WHERE r.rolname NOT LIKE 'pg\\_%' ORDER BY 1"
)


def _assert_no_markers(markers: Markers, *texts: str) -> None:
    # Also look for quote-free fragments, so an SQL-quoted copy ('') is caught too.
    needles = {piece for m in markers.all() for piece in (m, *m.split("'")) if len(piece) >= 6}
    for text in texts:
        leaked = [n for n in needles if n in text]
        assert not leaked, f"{len(leaked)} synthetic password fragment(s) leaked"  # no values


@pytest.mark.docker
def test_live_development_server_has_no_test_administrator(
    docker: str, tmp_path: Path, markers: Markers
) -> None:
    services = _render(docker, tmp_path, markers, with_admin=False)
    assert set(services) == {"db"}  # the test service is not even rendered without its profile
    spec = services["db"]
    assert "WA_TEST_ADMIN_PASSWORD" not in spec["environment"]
    for started in _start(docker, spec):
        assert started.sql(ROLES) == ["wa_app", "wa_owner", "wa_superuser", "walloc_runtime"]
        assert started.sql(GRANTED) == ["wa_app:walloc_runtime"]
        env = started.run("env").stdout.decode()
        assert "WA_TEST_ADMIN_PASSWORD=" not in env
        argv = started.run("cat", ARGV_LOG).stdout.decode()
        assert "--no-psqlrc --username wa_superuser --dbname postgres" in argv  # shim saw init
        _assert_no_markers(markers, argv, started.logs())


@pytest.mark.docker
def test_live_test_server_provisions_the_admin_without_leaking_passwords(
    docker: str, tmp_path: Path, markers: Markers
) -> None:
    spec = _render(docker, tmp_path, markers, with_admin=True)["db-test"]
    for started in _start(docker, spec):
        assert "wa_test_admin" in started.sql(ROLES)
        assert [g for g in started.sql(GRANTED) if g.startswith("wa_test_admin:")] == [
            "wa_test_admin:pg_read_all_stats",
            "wa_test_admin:pg_signal_backend",
        ]
        # Failure path: rerunning provisioning fails (roles exist). Its output and the
        # server log record the error, never the password.
        rerun = started.run(
            "sh", "/docker-entrypoint-initdb.d/10-walloc-roles.sh", check=False, user="postgres"
        )
        assert rerun.returncode != 0
        output = (rerun.stdout + rerun.stderr).decode("utf-8", "replace")
        assert "already exists" in output
        time.sleep(1)
        logs = started.logs()
        assert "already exists" in logs
        argv = started.run("cat", ARGV_LOG).stdout.decode()
        assert argv.count("--no-psqlrc --username wa_superuser --dbname postgres") >= 3
        _assert_no_markers(markers, argv, output, logs)
        # The quoted literal is the password: authentication works with the exact marker.
        check = subprocess.run(
            [
                started.docker,
                "exec",
                "-e",
                f"PGPASSWORD={markers.admin}",
                started.name,
                REAL_PSQL,
                "-h",
                "127.0.0.1",
                "-U",
                "wa_test_admin",
                "-d",
                "postgres",
                "-Atc",
                "SELECT 1",
            ],
            capture_output=True,
            check=False,
            timeout=60,
        )
        assert check.returncode == 0 and check.stdout.strip() == b"1"
