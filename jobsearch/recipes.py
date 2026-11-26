"""Per-domain recipe cache (~/.jobsearch/recipes.json).

Once a site has been figured out (which ATS, which API, or which link pattern)
the recipe is stored so later runs skip detection and the LLM entirely.
The file is plain JSON so recipes can also be hand-edited or written as overrides.
Auth/cookie/CSRF headers are never written to disk.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .discovery.replay import SENSITIVE
from .models import Recipe

CACHE = Path(os.environ.get("JOBSEARCH_HOME", Path.home() / ".jobsearch")) / "recipes.json"


def _load_all() -> dict:
    try:
        return json.loads(CACHE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def get(domain: str) -> Recipe | None:
    data = _load_all().get(domain)
    if not data:
        return None
    try:
        return Recipe.model_validate(data)
    except Exception:
        return None


def put(recipe: Recipe) -> None:
    data = _load_all()
    clean = recipe.model_copy(update={"headers": {k: v for k, v in recipe.headers.items() if not SENSITIVE.match(k)}})
    data[recipe.domain] = clean.model_dump(mode="json")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(data, indent=2))


def delete(domain: str) -> None:
    data = _load_all()
    if data.pop(domain, None) is not None:
        CACHE.write_text(json.dumps(data, indent=2))
