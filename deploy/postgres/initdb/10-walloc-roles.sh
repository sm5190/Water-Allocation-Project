#!/bin/sh
# Provision the M1a roles on first container start (runs once per data directory).
# Mounted by BOTH services (development `db` and disposable `db-test`). It never
# creates the test administrator; that lives in ../initdb-test/ and is mounted
# only into `db-test`.
#
# Credentials: passwords arrive as container environment variables from a local
# env file. psql reads them with \getenv, so they never appear in a process
# argument list; :'var' quotes them as SQL literals. The session turns off
# statement logging so a failing statement cannot write a password to the server
# log, and VERBOSITY terse keeps psql from echoing statement text on errors.
# Never add `set -x` here.
set -eu
: "${WA_OWNER_PASSWORD:?WA_OWNER_PASSWORD is not set}"
: "${WA_APP_PASSWORD:?WA_APP_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 --no-psqlrc --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\set VERBOSITY terse
SET log_min_error_statement = 'panic';
SET log_statement = 'none';
\getenv owner_pw WA_OWNER_PASSWORD
\getenv app_pw WA_APP_PASSWORD

-- Group role holding runtime privileges (SELECT, INSERT on walloc tables).
CREATE ROLE walloc_runtime NOLOGIN;

-- Migration owner: owns schema walloc and its objects. Not used at runtime.
CREATE ROLE wa_owner LOGIN PASSWORD :'owner_pw';

-- Runtime loader: may only read and append.
CREATE ROLE wa_app LOGIN PASSWORD :'app_pw' IN ROLE walloc_runtime;

-- Development database, owned by the migration owner.
CREATE DATABASE wa_dev OWNER wa_owner;
REVOKE ALL ON DATABASE wa_dev FROM PUBLIC;
GRANT CONNECT ON DATABASE wa_dev TO wa_owner, wa_app;
SQL
