#!/bin/sh
# Provision M1a roles on first container start (runs once per data directory).
# Passwords arrive as container environment variables from a local env file;
# psql receives them as variables, so they never appear in a command line.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v owner_pw="$WA_OWNER_PASSWORD" \
    -v app_pw="$WA_APP_PASSWORD" \
    -v admin_pw="$WA_TEST_ADMIN_PASSWORD" <<'SQL'
-- Group role holding runtime privileges (SELECT, INSERT on walloc tables).
CREATE ROLE walloc_runtime NOLOGIN;

-- Migration owner: owns schema walloc and its objects. Not used at runtime.
CREATE ROLE wa_owner LOGIN PASSWORD :'owner_pw';

-- Runtime loader: may only read and append.
CREATE ROLE wa_app LOGIN PASSWORD :'app_pw' IN ROLE walloc_runtime;

-- Disposable-test administrator: creates, clones and drops wa_test_* databases
-- and may observe and terminate their sessions (statistics only, no table data).
-- Cannot connect to or drop wa_dev.
CREATE ROLE wa_test_admin LOGIN CREATEDB PASSWORD :'admin_pw';
GRANT pg_signal_backend, pg_read_all_stats TO wa_test_admin;

-- Development database, owned by the migration owner.
CREATE DATABASE wa_dev OWNER wa_owner;
REVOKE ALL ON DATABASE wa_dev FROM PUBLIC;
GRANT CONNECT ON DATABASE wa_dev TO wa_owner, wa_app;
SQL
