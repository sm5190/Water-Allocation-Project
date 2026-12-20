#!/bin/sh
# DISPOSABLE TEST SERVER ONLY (mounted into `db-test`, never into `db`).
# Creates the integration-test administrator: it creates, clones and drops
# wa_test_* databases and may observe and terminate their sessions. Its
# monitoring and termination rights are cluster-wide, which is why this role must
# never exist on a development or production server. It cannot connect to wa_dev.
#
# The password is read with psql \getenv (never a process argument); see
# ../initdb/10-walloc-roles.sh for the logging precautions. Never add `set -x`.
set -eu
: "${WA_TEST_ADMIN_PASSWORD:?WA_TEST_ADMIN_PASSWORD is not set; it is required only for db-test}"

psql -v ON_ERROR_STOP=1 --no-psqlrc --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\set VERBOSITY terse
SET log_min_error_statement = 'panic';
SET log_statement = 'none';
\getenv admin_pw WA_TEST_ADMIN_PASSWORD

CREATE ROLE wa_test_admin LOGIN CREATEDB PASSWORD :'admin_pw';
GRANT pg_signal_backend, pg_read_all_stats TO wa_test_admin;
SQL
