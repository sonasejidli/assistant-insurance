"""Create or update the database tables.

    python -m App.migrate                       bring the tables up to date
    python -m App.migrate --import-sqlite FILE  also copy the accounts of the former SQLite file
"""

import argparse
from pathlib import Path

from App.modules.users import module as users


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--import-sqlite", type=Path, metavar="FILE", help="copy accounts and sessions from this file")
    args = parser.parse_args()
    if args.import_sqlite and not args.import_sqlite.is_file():
        parser.error(f"{args.import_sqlite} does not exist")
    try:
        users.upgrade_database()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("The database is up to date.")
    if args.import_sqlite:
        copied = users.import_sqlite(args.import_sqlite)
        print(f"Copied {copied['accounts']} accounts and {copied['sessions']} sessions.")


if __name__ == "__main__":
    main()
