"""Publish the events that were saved together with a change."""

from collections.abc import Callable
import logging

from App.modules.agents.application.ports import EventPublisher, Outbox, PublishFailed
from App.modules.agents.domain.retry import backoff


log = logging.getLogger(__name__)


class RelayEvents:
    def __init__(self, outbox: Outbox, publisher: EventPublisher, batch_size: Callable[[], int]):
        self.outbox = outbox
        self.publisher = publisher
        self.batch_size = batch_size

    def __call__(self) -> int:
        """Publish one batch, oldest first, and return how many events the broker took.

        A stop between publishing and marking publishes an event again later, so consumers have to expect duplicates.
        """
        published = 0
        with self.outbox.batch(self.batch_size()) as batch:
            for pending in batch.events:
                event = pending.event
                try:
                    self.publisher.publish(event, trace=pending.trace)
                except PublishFailed as exc:
                    wait = backoff(pending.attempts + 1)
                    batch.postponed(event.event_id, wait, str(exc))
                    log.warning("Event %s (%s) was not published (%s), next attempt in %.0f s", event.event_id, event.type, exc, wait)
                    break  # the broker is probably away, so the other events wait as they are
                batch.published(event.event_id)
                published += 1
        return published
