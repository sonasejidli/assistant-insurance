#!/bin/sh
# Copies of the database, and the way back from one.
#
#   backup.sh once                      make a copy, read it back, delete the copies older than BACKUP_KEEP_DAYS
#   backup.sh every                     the same now and every BACKUP_INTERVAL_HOURS, until stopped
#   backup.sh list                      the copies there are
#   backup.sh fresh                     exit with 0 if the newest copy is not older than two intervals
#   backup.sh restore FILE              load a copy into a new database, next to the one in use
#   backup.sh restore FILE --replace    and put it in the place of the one in use, which is kept under another name
#
# The variables of PostgreSQL name the database: PGHOST, PGPORT, PGUSER, PGPASSWORD or PGPASSFILE, and PGDATABASE.
# An address with the password in it is not taken, because as an argument every user of the computer could read it.
# With BACKUP_PASSPHRASE every copy is encrypted (AES-256), and only with the same passphrase read again.
#
# A copy is one consistent moment of all tables: claims, decisions, events, the progress of the agents, accounts and
# sessions. It holds what people wrote and the hashes of their passwords, so it needs the care the database needs.
set -eu
set -o pipefail
umask 077

DIR=${BACKUP_DIR:-/backups}
KEEP=${BACKUP_KEEP_DAYS:-7}
HOURS=${BACKUP_INTERVAL_HOURS:-24}
PASS=
# Where databases are created and renamed from. No statement can rename the database it runs in.
MAINTENANCE=${BACKUP_MAINTENANCE_DB:-postgres}
PREFIX=database

fail() {
    echo "$*" >&2
    exit 1
}

for number in "$KEEP" "$HOURS"; do
    case $number in
        '' | *[!0-9]* | 0) fail "BACKUP_KEEP_DAYS and BACKUP_INTERVAL_HOURS have to be whole numbers above zero." ;;
    esac
done
if [ -n "${BACKUP_PASSPHRASE:-}" ]; then
    GNUPGHOME=$(mktemp -d)
    export GNUPGHOME
    trap 'rm -rf "$GNUPGHOME"' EXIT
    # gpg takes it from a file. As an argument, every user of the computer could read it.
    PASS=$GNUPGHOME/passphrase
    printf '%s' "$BACKUP_PASSPHRASE" > "$PASS"
fi

[ -n "${PGHOST:-}" ] && [ -n "${PGDATABASE:-}" ] || fail "Set PGHOST, PGUSER, PGPASSWORD and PGDATABASE."

sql() {
    psql --no-psqlrc --no-password --quiet --tuples-only --no-align --set ON_ERROR_STOP=1 "$@"
}

secret() {
    gpg --batch --quiet --no-tty --pinentry-mode loopback --passphrase-file "$PASS" "$@"
}

# The copy as pg_restore reads it.
plain() {
    case $1 in
        *.gpg) secret --decrypt "$1" ;;
        *) cat "$1" ;;
    esac
}

# How many tables a copy holds. It fails when the copy cannot be read.
tables_in() {
    listing=$(plain "$1" | pg_restore --list) || return 1
    echo "$listing" | grep -c ' TABLE DATA ' || true
}

copies() {
    find "$DIR" -maxdepth 1 -type f -name "$PREFIX-*.dump*" ! -name '*.sha256' | sort
}

make() {
    name=$PREFIX-$(date -u +%Y%m%dT%H%M%SZ).dump${PASS:+.gpg}
    # Unfinished under another name, which still ends the way that tells whether it is encrypted.
    part=$DIR/.part-$name
    trap 'rm -f "$part"' EXIT
    if [ -n "$PASS" ]; then
        pg_dump --format=custom --no-password | secret --symmetric --cipher-algo AES256 --output "$part"
    else
        pg_dump --format=custom --no-password --file="$part"
    fi
    # Read all of it back, the way a restore would. A copy that cannot be read is not kept and deletes nothing.
    plain "$part" | pg_restore --file=/dev/null
    tables=$(tables_in "$part")
    [ "$tables" -gt 0 ] || fail "The copy holds no table. Nothing was kept."
    sum=$(sha256sum "$part" | cut -d ' ' -f 1)
    mv "$part" "$DIR/$name"
    echo "$sum  $name" > "$DIR/$name.sha256"
    echo "Copy $name: $(wc -c < "$DIR/$name") bytes, $tables tables${PASS:+, encrypted}."
    # Only now, so that a database that cannot be copied never costs the copies there are.
    find "$DIR" -maxdepth 1 -type f -name "$PREFIX-*.dump*" -mmin +$((KEEP * 1440)) -exec rm -f {} +
    find "$DIR" -maxdepth 1 -type f -name ".part-$PREFIX-*" -mmin +1440 -exec rm -f {} +
}

once() {
    mkdir -p "$DIR"
    # One at a time: two that started in the same second would write the same file.
    (
        flock -n 9 || fail "Another copy is being made."
        make
    ) 9> "$DIR/.lock"
}

# Seconds since the newest copy was written, or nothing when there is none.
age() {
    newest=$(copies | tail -n 1)
    [ -z "$newest" ] || echo $(($(date +%s) - $(stat -c %Y "$newest")))
}

every() {
    trap 'exit 0' TERM INT
    while :; do
        # After a restart, wait for the rest of the interval and do not make a copy at every start.
        seconds=$(age)
        if [ -z "$seconds" ] || [ "$seconds" -ge $((HOURS * 3600)) ]; then
            # As a process of its own: called here as a function, the shell would go on after a step that failed.
            "$0" once || echo "No copy was made. The next attempt is in an hour." >&2
            seconds=$(age)
            wait_for=3600
            [ -z "$seconds" ] || [ "$seconds" -ge $((HOURS * 3600)) ] || wait_for=$((HOURS * 3600 - seconds))
        else
            wait_for=$((HOURS * 3600 - seconds))
        fi
        sleep "$wait_for" &
        wait $!
    done
}

fresh() {
    seconds=$(age)
    [ -n "$seconds" ] || fail "There is no copy."
    [ "$seconds" -le $((HOURS * 7200)) ] || fail "The newest copy is $((seconds / 3600)) hours old."
}

discard() {
    printf '\\connect "%s"\nDROP DATABASE IF EXISTS "%s";\n' "$MAINTENANCE" "$1" | sql || true
}

restore() {
    file=${1:-}
    replace=${2:-}
    [ -n "$file" ] || fail "Name the copy: backup.sh restore FILE [--replace]"
    [ -z "$replace" ] || [ "$replace" = --replace ] || fail "The only option is --replace."
    [ -f "$file" ] || file=$DIR/$file
    [ -f "$file" ] || fail "There is no such copy. 'backup.sh list' shows the ones there are."
    if [ -f "$file.sha256" ]; then
        [ "$(sha256sum "$file" | cut -d ' ' -f 1)" = "$(cut -d ' ' -f 1 "$file.sha256")" ] \
            || fail "The copy is not the file that was written: its checksum differs."
    fi
    case $file in
        *.gpg) [ -n "$PASS" ] || fail "The copy is encrypted. Set BACKUP_PASSPHRASE to read it." ;;
    esac
    expected=$(tables_in "$file") || fail "The copy cannot be read. The database in use was not touched."

    live=$(sql --command 'SELECT current_database()')
    stamp=$(date -u +%Y%m%dt%H%M%Sz)
    new=${live}_restored_$stamp
    old=${live}_replaced_$stamp
    {
        printf '\\connect "%s"\n' "$MAINTENANCE"
        printf 'CREATE DATABASE "%s" TEMPLATE template0;\n' "$new"
    } | sql
    # Everything belongs to the account that restores, whatever the owners were called where the copy was made.
    if ! {
        printf '\\connect "%s"\n' "$new"
        plain "$file" | pg_restore --no-owner --no-privileges --file=-
    } | sql > /dev/null; then
        discard "$new"
        fail "The copy could not be loaded. The database in use was not touched."
    fi
    tables=$(printf '\\connect "%s"\n%s\n' "$new" \
        "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema');" | sql)
    if [ "$tables" != "$expected" ]; then
        discard "$new"
        fail "The copy lists $expected tables and $tables were loaded. The database in use was not touched."
    fi
    echo "Loaded $tables tables into database $new."
    if [ -z "$replace" ]; then
        echo "The database in use, $live, was not touched. To use the copy, stop the application and run this again with --replace,"
        echo "or remove it with: DROP DATABASE \"$new\";"
        return
    fi
    # Both names change together or not at all. PostgreSQL refuses while anything is connected to either database,
    # so this cannot happen under a running application.
    if ! {
        printf '\\connect "%s"\nBEGIN;\n' "$MAINTENANCE"
        printf 'ALTER DATABASE "%s" RENAME TO "%s";\n' "$live" "$old"
        printf 'ALTER DATABASE "%s" RENAME TO "%s";\nCOMMIT;\n' "$new" "$live"
    } | sql; then
        discard "$new"
        fail "Nothing was replaced. Stop everything that uses $live and run this again."
    fi
    echo "Database $live now holds the copy. What it held before is kept as $old."
    echo "When the application works again, remove that with: DROP DATABASE \"$old\";"
}

case ${1:-} in
    once) once ;;
    every) every ;;
    list) copies | while read -r file; do echo "$(basename "$file")  $(wc -c < "$file") bytes"; done ;;
    fresh) fresh ;;
    restore) shift; restore "$@" ;;
    *) fail "Use: backup.sh once | every | list | fresh | restore FILE [--replace]" ;;
esac
