"""Named databases. One running pipeline can serve several, SQL and MongoDB mixed.

config/databases.yaml:

    default: shop                     # optional; used when a request does not name a database
    databases:
      shop:
        url_env: SHOP_DATABASE_URL    # the connection string lives in an environment variable (preferred)
        bundle: okf_bundle/shop       # the notes folder made by okf_generator.py for THIS database
        description: Online shop: customers, orders, products
      events:
        url: mongodb://localhost:27017/events     # literal URLs are allowed for local use; never with passwords in production
        bundle: okf_bundle/events
        description: Clickstream and sessions

Every database has its own engine, notes, cache and access rules; nothing is shared except the model clients,
the rate limiter and the metrics sink.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_INLINE_PASSWORD = re.compile(r"://[^/@:\s]+:[^/@\s]+@")


@dataclass(frozen=True)
class DatabaseSpec:
    name: str
    url: str
    bundle: str
    description: str = ""

    @property
    def kind(self) -> str:
        return "mongodb" if self.url.startswith(("mongodb://", "mongodb+srv://")) else "sql"


def specs_from_mapping(data: dict, production: bool = False) -> tuple[list[DatabaseSpec], str | None]:
    """Validate a parsed databases.yaml and resolve connection strings from the environment."""
    entries = (data or {}).get("databases")
    if not isinstance(entries, dict) or not entries:
        raise ValueError("databases.yaml must contain a non-empty 'databases:' mapping.")
    specs = []
    for name, entry in entries.items():
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ValueError(f"Invalid database name {name!r}: use a-z, 0-9, '_' or '-', starting with a letter (max 40).")
        if not isinstance(entry, dict) or not entry.get("bundle"):
            raise ValueError(f"Database '{name}' needs a 'bundle' folder.")
        if bool(entry.get("url")) == bool(entry.get("url_env")):
            raise ValueError(f"Database '{name}' needs exactly one of 'url' or 'url_env'.")
        if entry.get("url_env"):
            url = os.environ.get(str(entry["url_env"]), "").strip()
            if not url:
                raise ValueError(f"Environment variable {entry['url_env']} (database '{name}') is not set.")
        else:
            url = str(entry["url"])
            if production and _INLINE_PASSWORD.search(url):
                raise ValueError(f"Database '{name}': put the credentials in an environment variable (url_env), not in the file.")
        specs.append(DatabaseSpec(name, url, str(entry["bundle"]), " ".join(str(entry.get("description", "")).split())[:200]))
    default = data.get("default")
    if default is not None and default not in entries:
        raise ValueError(f"default database '{default}' is not defined.")
    return specs, default


def load_specs(path: str | Path, production: bool = False) -> tuple[list[DatabaseSpec], str | None]:
    return specs_from_mapping(yaml.safe_load(Path(path).read_text(encoding="utf-8")), production)
