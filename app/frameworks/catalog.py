"""Bundled framework test catalogs.

The published WSTG v4.2 is generated into ``data/wstg_v42.json`` by
``scripts/build_wstg_catalog.py`` and loaded into the ``framework_tests`` table at
startup. The catalog is the authoritative work list: a testing plan commits to
executing the document rather than having the model invent a handful of tests.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

from app.storage.repositories import FrameworkTestRepository

logger = logging.getLogger(__name__)

DATA_PATH = Path(__file__).resolve().parent / "data" / "wstg_v42.json"


@lru_cache(maxsize=1)
def catalog() -> dict:
    """Return the bundled catalog document."""
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def catalog_tests() -> list[dict]:
    """Return the catalog's test rows."""
    return catalog()["tests"]


async def seed_framework_tests(repository: FrameworkTestRepository) -> None:
    """Load the bundled catalog when the database does not already hold it."""
    if await repository.count("WSTG", "4.2") >= 97:
        return
    document = catalog()
    tests = document["tests"]
    if await repository.count(document["framework"], document["version"]) >= len(tests):
        return
    await repository.upsert(tests)
    logger.info("Seeded %d %s v%s tests", len(tests), document["framework"], document["version"])
