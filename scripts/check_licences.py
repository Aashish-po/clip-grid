"""Licence gate for ClipGrid (plan 01 / CMP-05).

Scans the declared Python (requirements*.txt) and JS (ui/package.json) dependency
graphs against the allow/deny policy below. Unknown licence fails. Exit 1 with a
readable table on any violation.

    python scripts/check_licences.py            # check
    python scripts/check_licences.py --sbom out # also write a CycloneDX SBOM (JSON)

Override for one package (needs reviewer approval in the PR):

    LICENCE_OK="<package>: <reason>"
"""

from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ALLOW = {
    "MIT",
    "MIT-CMU",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BSD-3-Clause AND Apache-2.0",
    "Apache-2.0",
    "Apache-2.0 OR BSD-3-Clause",
    "ISC",
    "Unlicense",
    "PSF-2.0",
    "CC-BY-4.0",
    "OFL-1.1",
    "CC0-1.0",
    "HPND",
    "MPL-2.0",
}
DENY_PREFIXES = ("AGPL", "GPL", "SSPL")
REVIEW_PREFIXES = ("LGPL",)

# Packages whose metadata does not state a licence; each needs one line of evidence.
# Evidence: sherpa-onnx LICENSE in the wheel; the rest declare it via a project
# classifier or their repo LICENSE (numpy/httpx/opencv/soundfile BSD-3, bandit/pip-audit
# Apache-2.0, pyyaml MIT, python-multipart Apache-2.0).
MANUAL = {
    "sherpa-onnx": "Apache-2.0",
    "bandit": "Apache-2.0",
    "pyyaml": "MIT",
    "numpy": "BSD-3-Clause",
    "httpx": "BSD-3-Clause",
    "opencv-python-headless": "Apache-2.0",
    "soundfile": "BSD-3-Clause",
    "pip-audit": "Apache-2.0",
    "python-multipart": "Apache-2.0",
    # Its metadata says only "MIT License"; the repo LICENSE is MIT.
    "onnxruntime": "MIT",
    # CI installs unpinned versions; this one's metadata only says "BSD License".
    "websockets": "BSD-3-Clause",
    # Metadata reports human-readable "Apache Software License" (not SPDX "Apache-2.0").
    "opentimelineio": "Apache-2.0",
    "otio-fcp-adapter": "Apache-2.0",
    "otio-fcpx-xml-adapter": "Apache-2.0",  # Pillow 13.0.0 is MIT; bundled dependency, not distributed binary.
    "pillow": "MIT",
    # Playwright 1.66.0 is Apache-2.0; installed in dev deps only.
    "playwright": "Apache-2.0",
}
# Packages with no metadata we could resolve at all: treated as unknown unless listed.
JS_FALLBACK: dict[str, str] = {}


def _norm(lic: str) -> str:
    return re.sub(r"\s+", " ", lic or "").strip().rstrip(".")


def _python_licence(name: str) -> str:
    if name in MANUAL:
        return MANUAL[name]
    try:
        meta = md.metadata(name)
    except md.PackageNotFoundError:
        return "NOT INSTALLED"
    expr = (meta.get_all("License-Expression") or [""])[0]
    if expr:
        return _norm(expr)
    for c in meta.get_all("Classifier") or []:
        if c.startswith("License ::"):
            return _norm(
                c.replace("License :: OSI Approved :: ", "").replace("License :: ", "")
            )
    lic = _norm(
        (meta.get("License") or "").splitlines()[0] if meta.get("License") else ""
    )
    return lic or "UNKNOWN"


def _python_graph() -> dict[str, str]:
    names: list[str] = []
    for f in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / f).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                # Extract package name before any version specifier (==, >=, <=, >, <, ~=, etc.)
                # and before optional extras in []
                m = re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]*", line)
                if m:
                    names.append(m.group(0))
    return {n: _python_licence(n) for n in names}


def _js_graph() -> dict[str, str]:
    pkg = json.loads((ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    direct = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    lock_path = ROOT / "ui" / "package-lock.json"
    if not lock_path.is_file():
        return {n: "UNKNOWN" for n in direct}
    lock = json.loads(lock_path.read_text(encoding="utf-8")).get("packages", {})
    found: dict[str, str] = {}
    for path, meta in lock.items():
        if not path.startswith("node_modules/"):
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        if name in direct and name not in found:
            found[name] = _norm(meta.get("license") or "UNKNOWN")
    return {n: found.get(n, JS_FALLBACK.get(n, "UNKNOWN")) or "UNKNOWN" for n in direct}


def _verdict(name: str, lic: str, overrides: dict[str, str]) -> str:
    if name in overrides:
        return "override"
    if lic in ("UNKNOWN", "NOT INSTALLED"):
        return "unknown"
    first = lic.split(" OR ")[0].split(" AND ")[0].strip()
    if re.match(r"^(AGPL|GPL|SSPL)", first) or any(
        re.search(rf"(^|\s)({p})", lic) for p in DENY_PREFIXES
    ):
        return "deny"
    if first.startswith(REVIEW_PREFIXES):
        return "review"
    if lic in ALLOW:
        return "ok"
    return "unknown"


def _sbom(py: dict[str, str], js: dict[str, str]) -> dict[str, object]:
    components: list[dict[str, object]] = [
        {
            "type": "library",
            "name": n,
            "version": _py_version(n),
            "licenses": [{"license": {"id": lic}}],
        }
        for n, lic in py.items()
    ]
    components += [
        {
            "type": "library",
            "name": n,
            "version": _js_version(n),
            "licenses": [{"license": {"id": lic}}],
        }
        for n, lic in js.items()
    ]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": "clipgrid"}},
        "components": components,
    }


def _py_version(name: str) -> str:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return "unknown"


_js_lock: dict[str, str] | None = None


def _js_version(name: str) -> str:
    global _js_lock
    if _js_lock is None:
        lock = json.loads(
            (ROOT / "ui" / "package-lock.json").read_text(encoding="utf-8")
        )
        _js_lock = {
            p.rsplit("node_modules/", 1)[-1]: m.get("version", "")
            for p, m in lock.get("packages", {}).items()
            if "node_modules/" in p
        }
    return _js_lock.get(name, "unknown")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--sbom",
        metavar="PATH",
        help="write a CycloneDX SBOM (JSON) here ('-' for stdout)",
    )
    args = ap.parse_args(argv)

    overrides = dict(
        part.split(":", 1)
        for part in os.environ.get("LICENCE_OK", "").split(";")
        if ":" in part
    )
    overrides = {k.strip(): v.strip() for k, v in overrides.items()}

    py = _python_graph()
    js = _js_graph()
    rows = [
        (eco, n, lic, _verdict(n, lic, overrides))
        for eco, g in (("py", py), ("js", js))
        for n, lic in g.items()
    ]

    bad = [r for r in rows if r[3] in ("deny", "unknown")]
    review = [r for r in rows if r[3] == "review"]
    for eco, name, lic, verdict in review:
        print(f"REVIEW  {eco} {name}: {lic} (needs reviewer ack in the PR)")
    if bad:
        print(
            f"{'RESULT':7} {'ECO':3} {'PACKAGE':30} {'LICENCE':28} RULE",
            file=sys.stderr,
        )
        for eco, name, lic, verdict in bad:
            rule = (
                "deny-list"
                if verdict == "deny"
                else "unknown licence (allow-list it or record MANUAL evidence)"
            )
            print(
                f"{verdict.upper():7} {eco:3} {name:30} {lic:28} {rule}",
                file=sys.stderr,
            )
        print(
            f"\n{len(bad)} forbidden/unknown licence(s). See docs/FORBIDDEN-DEPENDENCIES.md.",
            file=sys.stderr,
        )
        return 1

    print(
        f"Licence check passed: {len(rows)} packages ({len(py)} python, {len(js)} js), {len(review)} review."
    )
    if args.sbom:
        data = json.dumps(_sbom(py, js), indent=2)
        if args.sbom == "-":
            print(data)
        else:
            Path(args.sbom).write_text(data + "\n", encoding="utf-8")
            print(f"SBOM written to {args.sbom}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
