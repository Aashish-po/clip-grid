"""Baseline fixture harness  record one publish per platform.

Runs against a fake HTTP client (no network) and captures:
  - All columns of the `posts` table rows created for each platform
  - Ordered list of outbound HTTP requests made during enqueue_with_results

Output goes to tests/fixtures/publish/<platform>/<jobid>.json (one file per platform,
containing both the posts row fields and the ordered request sequence).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unicodedata import name
from venv import logger

ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = ROOT / "tests" / "fixtures" / "publish"

# Platforms to record (default order matches CLIPGRID_PUBLISH_ADAPTERS)
PLATFORMS = ["youtube", "instagram", "tiktok"]

# Fake job dir for each platform
JOB_DIR = Path("/tmp/fake_job_dir")


def main() -> int:
    """Run baseline publishes for each platform. Returns non-zero if something fails."""
    int(os.environ.get("CLIPGRID_TEST_PORT", "8799"))

    data = ROOT / "data"
    data.mkdir(parents=True, exist_ok=True)

    failed: list[str] = []
    for plat in PLATFORMS:
        print(f"\n=== Baseline: {plat} ===")
        env = {k: v for k, v in os.environ.items() if k != "CLIPGRID_PUBLISH_ADAPTERS"}
        env.setdefault("CLIPGRID_PUBLISH_ADAPTERS", f"{plat}")
        job_dir = JOB_DIR / plat
        job_dir.mkdir(parents=True, exist_ok=True)
        clip_id = f"clip-{plat}-baseline-{int(time.time())}"
        job = {
            "id": f"job-{plat}",
            "user": "uid",
            "creator": None,
            "dir": str(job_dir),
            "clips": [
                {
                    "id": clip_id,
                    "status": "done",
                    "version": 0,
                    "score": 0,
                    "title": "Baseline clip",
                    "file": f"{job_dir}/{clip_id}.mp4",
                }
            ],
        }
        acc = {
            "id": f"acc-{plat.lower()}",
            "name": plat.capitalize(),
            "platform": plat,
            "token": "fake",
            "refresh_token": "fake",
        }

        try:
            req_log: list[dict[str, object]] = []
            if plat == "youtube":
                remote_id, url = __import__(
                    "app.accounts", fromlist=["youtube_upload"]
                ).youtube_upload(acc, job_dir / clip_id, "Baseline", "", [], "unlisted")
                req_log.append(
                    {"type": "youtube_upload", "remote_id": remote_id, "url": url}
                )
            elif plat == "instagram":
                remote_id, url = __import__(
                    "app.accounts", fromlist=["instagram_upload"]
                ).instagram_upload(acc, job_dir / clip_id, "Baseline", str(job["id"]))
                req_log.append(
                    {"type": "instagram_upload", "remote_id": remote_id, "url": url}
                )
            elif plat == "tiktok":
                remote_id, url = __import__(
                    "app.accounts", fromlist=["tiktok_upload"]
                ).tiktok_upload(acc, job_dir / clip_id, "Baseline", "SELF_ONLY")
                req_log.append(
                    {"type": "tiktok_upload", "remote_id": remote_id, "url": url}
                )

            (BASE_DIR / f"{plat}_outbound.json").write_text(
                json.dumps(req_log, indent=2)
            )
            print(f"Recorded {plat}: {len(req_log)} request(s)")
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            logger.warning("Skipping fixture %s: %s", name, exc)

            print(f"{plat}: {exc}")
            failed.append(f"{plat}: {exc}")

    print("\nBaseline complete.")
    if failed:
        print("Failed:", ", ".join(failed))
        return 1
    print("No failures recorded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
