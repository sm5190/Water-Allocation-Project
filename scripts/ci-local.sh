#!/usr/bin/env sh
# Local CI for M1a (D5). Runs every gate; PostgreSQL tests (and, when Docker is
# installed, the live provisioning checks) may not skip.
#
#   scripts/ci-local.sh PATH/TO/pg.env
#
# The env file (outside the repository) defines the WA_PG_*_PASSWORD values and
# the WA_TEST_PG_*_URL settings for the disposable test server. Its contents are
# never printed. The script starts the disposable `db-test` service if Docker is
# available, and leaves it running for inspection; stop it with
#   docker compose --env-file PATH/TO/pg.env --profile test down
set -eu
env_file=${1:?usage: scripts/ci-local.sh PATH/TO/pg.env}
cd "$(dirname "$0")/.."
set -a
. "$env_file"
set +a
export WA_REQUIRE_PG=1

step() { printf '\n== %s\n' "$1"; }
start=$(date +%s)

if command -v docker >/dev/null 2>&1; then
  # With Docker present, the live provisioning checks may not skip either.
  export WA_REQUIRE_DOCKER=1
  step "disposable PostgreSQL (db-test)"
  docker compose --env-file "$env_file" --profile test up -d --wait db-test
fi
step "ruff format --check";  uv run ruff format --check .
step "ruff check";           uv run ruff check .
step "pyright (strict)";     uv run pyright
step "kit verify";           uv run python -B water-allocation-context/design/verify.py
step "M0 without db extra";  uv run --isolated --no-dev --with pytest --with hypothesis \
                               pytest tests --ignore=tests/db -p no:cacheprovider
step "pytest, PostgreSQL required"
uv run pytest -p no:cacheprovider -rfEsx --durations=10
printf '\nall gates passed in %ss\n' "$(( $(date +%s) - start ))"
