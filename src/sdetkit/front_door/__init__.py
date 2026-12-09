"""The front door's lanes (PRODUCT_PLAN.md 2.2): each wraps an existing engine.

Importing this package registers the built-in lanes with `sdetkit.lanes`, so `run_lanes` and
the conformance test (`tests/test_lanes_contract.py`) find them.
"""

from __future__ import annotations

from .. import lanes
from . import project_checks

for _lane in (project_checks.LANE,):
    lanes.register_lane(_lane)

__all__ = ["project_checks"]
