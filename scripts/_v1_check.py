from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path("D:/project/Clip-Grid")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config

config.API = True

from app.api import api_router


def walk(router: Any) -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = []
    for route in router.routes:
        sub = getattr(route, "original_router", None)
        if sub is not None:
            routes.extend(walk(sub))
            continue
        methods = getattr(route, "methods", None)
        if not methods:
            continue
        path = str(getattr(route, "path", "?"))
        for method in sorted(methods):
            if method not in ("HEAD", "OPTIONS"):
                routes.append((method, path))
    return routes


def main() -> None:
    routes = walk(api_router)
    print(f"v1 routes: {len(routes)}")
    for method, path in routes:
        print(f"  {method:6} {path}")


if __name__ == "__main__":
    main()
