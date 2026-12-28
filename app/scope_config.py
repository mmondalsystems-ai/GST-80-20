"""Client-maintained defaults for the calculation form, never calculation rules."""
import json
import os
from pathlib import Path

from .config import DATA_DIR


def calculation_defaults():
    path = Path(os.getenv("GST8020_SCOPE_CONFIG", str(DATA_DIR / "calculation-config.json")))
    inline_config = os.getenv("GST8020_SCOPE_CONFIG_JSON", "").strip()
    if not inline_config and not path.exists():
        return {}
    try:
        data = json.loads(inline_config if inline_config else path.read_text(encoding="utf-8-sig"))
        companies = data.get("companies")
        if not isinstance(companies, list):
            raise ValueError('"companies" must be a list')
        result = {}
        seen = set()
        for item in companies:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
                raise ValueError("each company needs a non-empty name")
            name = item["name"].strip()
            if name.casefold() in seen:
                raise ValueError("company names must be unique")
            projects = item.get("projects", [])
            if not isinstance(projects, list) or any(not isinstance(p, str) or not p.strip() for p in projects):
                raise ValueError("projects must be a list of non-empty names")
            result[name] = [p.strip() for p in projects]
            seen.add(name.casefold())
        return result
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Calculation configuration {'environment' if inline_config else path}: {exc}") from exc
