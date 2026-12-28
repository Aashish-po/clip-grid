"""Editing model: frozen timelines, validated operations, immutable versions.

Modules land one feature at a time:

    timeline.Timeline / from_clip / to_render_spec
    store
    service.apply / undo / versions
    registry / operations
    planner.plan
    intents.intent_ok
    dryrun.dry_run / DryResult / ChangeCard

Import sub-modules directly; nothing is re-exported here yet.
"""

import logging
import warnings

logging.basicConfig(level=logging.INFO)
warnings.filterwarnings("ignore", category=DeprecationWarning)
