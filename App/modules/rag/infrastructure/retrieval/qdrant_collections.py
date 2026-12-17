"""Mark the collection in use with an alias, and find the collections that are no longer needed."""

import logging
import re

from qdrant_client import QdrantClient, models

from App.modules.rag.infrastructure.config.settings import QDRANT_COLLECTION
from App.modules.rag.infrastructure.retrieval.qdrant_index import ACTIVE, PREVIOUS, aliases, with_retries


log = logging.getLogger(__name__)


def activate(client: QdrantClient, collection: str) -> str | None:
    """Switch the active alias in one atomic step and return the collection it replaces."""
    current = aliases(client)
    replaced = current.get(ACTIVE)
    if replaced == collection:
        return None
    targets = {ACTIVE: collection, **({PREVIOUS: replaced} if replaced else {})}
    operations = []
    for name, target in targets.items():
        alias = f"{QDRANT_COLLECTION}_{name}"
        if name in current:
            operations.append(models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias)))
        operations.append(models.CreateAliasOperation(
            create_alias=models.CreateAlias(collection_name=target, alias_name=alias)))
    client.update_collection_aliases(change_aliases_operations=operations)
    log.info("Active Qdrant collection is now %s (before: %s)", collection, replaced,
             extra={"event": "vector_index_activated", "collection_name": collection})
    return replaced


def overview(client: QdrantClient) -> list[dict]:
    """List this application's collections. Each role is active, previous or old."""
    roles = {collection: role for role, collection in aliases(client).items()}
    pattern = re.compile(re.escape(QDRANT_COLLECTION) + r"_[0-9a-f]{24}")
    names = sorted(item.name for item in with_retries(client.get_collections).collections if pattern.fullmatch(item.name))
    return [{"name": name, "role": roles.get(name, "old"), "points": with_retries(client.count, name).count} for name in names]


def delete_old(client: QdrantClient) -> list[str]:
    """Delete every collection except the active and the previous one."""
    if ACTIVE not in aliases(client):
        raise RuntimeError("No collection is marked as active, so nothing was deleted. Run python -m App.prepare_index first.")
    names = [item["name"] for item in overview(client) if item["role"] == "old"]
    for name in names:
        client.delete_collection(name)
        log.info("Deleted old Qdrant collection %s", name, extra={"event": "vector_index_deleted", "collection_name": name})
    return names
