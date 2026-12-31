#!/usr/bin/env python3
"""Count all FastAPI routes in the running app."""

import sys

sys.path.insert(0, "D:/project/Clip-Grid")

from typing import Any

from app import server


def collect_routes(router: Any) -> list[tuple[str, str]]:
    collected: list[tuple[str, str]] = []
    for route in router.routes:
        sub = getattr(route, "original_router", None)
        if sub is not None:
            collected.extend(collect_routes(sub))
        else:
            methods = getattr(route, "methods", None)
            if methods:
                for x in methods:
                    if x not in ("HEAD", "OPTIONS"):
                        collected.append((x.upper(), getattr(route, "path", "?")))
    return collected


runtime = list(collect_routes(server.fastapi_app.router))
print(f"Runtime routes: {len(runtime)}")
for m, p in sorted(runtime):
    print(f"  {m:6} {p}")
