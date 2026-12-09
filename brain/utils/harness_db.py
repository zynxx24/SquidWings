"""The harness database: SQLite databases the owner and the agents make, run by the Rust core (rust/core/src/db/).

Every action is one request to ``rust_core.core().db.call``: this module only says where the databases live and which
harness stores are shown read-only next to them. The Database page (web/db_api.py) and the ``hdb_*`` tools
(tools/toolbox/harness_db_tools.py) both come through here, so they see the same databases and the same rules.

    from brain.utils import harness_db
    harness_db.call("create_table", db="toko", table="produk", columns=[{"name": "id", "type": "INTEGER", "pk": True}])
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.config import paths
from brain.utils import rust_core


class DbError(ValueError):
    """A request the database refused. The message is for the owner, in Indonesian."""


def root() -> Path:
    """The owner's databases: ``<data>/databases/<name>.sqlite3`` (the data folder moves with the user's data)."""
    return paths.data_dir() / "databases"


def system_stores() -> list[dict[str, str]]:
    """The harness's own SQLite files, shown read-only so the owner can look inside without breaking them."""
    from brain.config import credentials
    from brain.model.router.store import store_dir

    team = Path(credentials.get("team_db_sqlite_path") or "web/data/teams/flow.sqlite3")
    return [
        {"name": "sistem-router", "path": str(store_dir() / "usage.db"),
         "note": "Router: token, biaya, dan waktu tiap request model"},
        {"name": "sistem-grup-ai", "path": str(paths.data_dir() / "groups" / "groups.sqlite3"),
         "note": "Grup AI: grup dan semua pesannya"},
        {"name": "sistem-tim-agent", "path": str(team if team.is_absolute() else paths.ROOT / team),
         "note": "Tim agent: hasil yang disimpan alur kerja"},
    ]


def call(action: str, **request: Any) -> dict[str, Any]:
    """Run one action (see rust/core/src/db/mod.rs ``call`` for the list). Raises DbError with the reason."""
    payload = json.dumps({"action": action, **request}, ensure_ascii=False, default=str)
    try:
        answer = rust_core.core().db.call(root(), json.dumps(system_stores()), payload)
    except ValueError as exc:
        raise DbError(str(exc)) from exc
    result: dict[str, Any] = json.loads(answer)
    return result
