"""Run the background processes of claim analysis, and look after their queues.

    python -m App.worker analysis                 run the agents and finish decisions, as events arrive
    python -m App.worker relay                    publish the events that were saved with a change
    python -m App.worker status                   show what waits, what is tried again and what was given up
    python -m App.worker dlq list                 show the events that were given up
    python -m App.worker dlq replay               send them to their queue again
    python -m App.worker republish                after a restore of the database: publish the events of unfinished analyses again
    python -m App.worker health                   exit with 0 if the process in this container showed life lately

analysis and relay run until they are stopped. Stopping lets the work in progress finish.
dlq takes --queue analysis or finalization, --limit N and, for replay, --event-id ID.
"""

import argparse
import json

from App.modules.agents import module as agents
from App.shared.infrastructure import telemetry


QUEUES = ("analysis", "finalization")
HEALTHY_SECONDS = 60


def run_worker():
    # The search models are loaded here and not for the other commands, which have no use for them.
    from App import bootstrap
    bootstrap.create_worker().run()


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def dead_letters(args):
    operations = agents.Operations()
    for queue in [args.queue] if args.queue else QUEUES:
        if args.action == "list":
            show({"queue": queue, "dead_letters": operations.dead_letters(queue, args.limit)})
        else:
            print(f"{queue}: {operations.replay(queue, args.limit, args.event_id)} sent again")


def health():
    age = agents.heartbeat_age()
    if age is None or age > HEALTHY_SECONDS:
        raise SystemExit("No sign of life" if age is None else f"The last sign of life is {age:.0f} s old")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("analysis", "relay", "status", "health", "republish"):
        commands.add_parser(name)
    dlq = commands.add_parser("dlq")
    dlq.add_argument("action", choices=("list", "replay"))
    dlq.add_argument("--queue", choices=QUEUES, help="only this queue")
    dlq.add_argument("--limit", type=int, default=20, help="how many of the oldest events (default 20)")
    dlq.add_argument("--event-id", help="replay only this event")
    args = parser.parse_args()
    if args.command in ("analysis", "relay"):
        agents.configure_logging()
        telemetry.configure("worker" if args.command == "analysis" else "relay")
    try:
        if args.command == "analysis":
            run_worker()
        elif args.command == "relay":
            agents.EventRelay().run()
        elif args.command == "status":
            show(agents.Operations().status())
        elif args.command == "health":
            health()
        elif args.command == "republish":
            print(f"{agents.Operations().publish_unfinished()} events of unfinished analyses will be published again")
        else:
            dead_letters(args)
    except ValueError as exc:  # a wrong setting
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        if args.command in ("analysis", "relay"):
            raise
        # The text of a connection error can hold the address of the broker or the database, with its password.
        raise SystemExit(f"The command failed ({type(exc).__name__}). Check that the broker and the database are reachable.") from None


if __name__ == "__main__":
    main()
