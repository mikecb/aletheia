#!/bin/bash
# Start a local PostgreSQL and create the development and test databases.
# Safe to run repeatedly. For Debian/Ubuntu machines where PostgreSQL is
# installed as a system service (run as root or with sudo).
set -euo pipefail

service postgresql start >/dev/null
until su postgres -c "pg_isready -q"; do sleep 1; done

q() { su postgres -c "psql -tAc \"$1\""; }

q "select 1 from pg_roles where rolname = 'aletheia'" | grep -q 1 ||
  q "create role aletheia login password 'aletheia' createdb" >/dev/null
for db in aletheia aletheia_test aletheia_eval; do
  q "select 1 from pg_database where datname = '$db'" | grep -q 1 ||
    su postgres -c "createdb -O aletheia $db"
done

echo "export ALETHEIA_DATABASE_URL=postgresql://aletheia:aletheia@localhost/aletheia"
echo "export ALETHEIA_TEST_DATABASE_URL=postgresql://aletheia:aletheia@localhost/aletheia_test"
