#!/bin/sh
# Starts a read-only copy of the primary.
# The first start copies the whole primary. Later starts continue from the volume and catch up.
set -eu

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    mkdir -p "$PGDATA"
    chown -R postgres:postgres /var/lib/postgresql
    chmod 700 "$PGDATA"
    # --write-recovery-conf stores where the primary is, so the server starts as a replica and keeps following.
    PGPASSWORD="$POSTGRES_PASSWORD" gosu postgres pg_basebackup --host="$PRIMARY_HOST" --username="$POSTGRES_USER" \
        --pgdata="$PGDATA" --wal-method=stream --write-recovery-conf --no-password
fi
exec docker-entrypoint.sh postgres -c hot_standby=on -c hba_file=/etc/postgresql/pg_hba.conf
