"""Create or update the database tables.

    python -m App.migrate                       bring the tables up to date
    python -m App.migrate --import-sqlite FILE  also copy the accounts of the former SQLite file
    python -m App.migrate --grant-reviewer EMAIL   let an account decide on analyzed claims
    python -m App.migrate --revoke-reviewer EMAIL  take that right away
"""

import argparse
from pathlib import Path

from App.modules.agents import module as agents
from App.modules.users import module as users


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--import-sqlite", type=Path, metavar="FILE", help="copy accounts and sessions from this file")
    reviewer = parser.add_mutually_exclusive_group()
    reviewer.add_argument("--grant-reviewer", metavar="EMAIL", help="let this account decide on analyzed claims")
    reviewer.add_argument("--revoke-reviewer", metavar="EMAIL", help="take that right away")
    args = parser.parse_args()
    if args.import_sqlite and not args.import_sqlite.is_file():
        parser.error(f"{args.import_sqlite} does not exist")
    try:
        users.upgrade_database()
        agents.upgrade_database()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("The database is up to date.")
    if args.import_sqlite:
        copied = users.import_sqlite(args.import_sqlite)
        print(f"Copied {copied['accounts']} accounts and {copied['sessions']} sessions.")
    if email := args.grant_reviewer or args.revoke_reviewer:
        if not users.set_reviewer(email, bool(args.grant_reviewer)):
            raise SystemExit("There is no such account. The person has to register first.")
        print("The account may now decide on claims." if args.grant_reviewer else "The account may no longer decide on claims.")


if __name__ == "__main__":
    main()
