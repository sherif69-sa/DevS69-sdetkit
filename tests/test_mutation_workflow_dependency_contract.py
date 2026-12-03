from __future__ import annotations

import re
from pathlib import Path

MUTATION_WORKFLOW = Path(".github/workflows/mutation-tests.yml")
REQUIREMENTS_TEST = Path("requirements-test.txt")


def test_mutation_workflow_uses_requirements_test_for_mutmut() -> None:
    workflow = MUTATION_WORKFLOW.read_text(encoding="utf-8")
    requirements = REQUIREMENTS_TEST.read_text(encoding="utf-8")

    # Pinned, at whatever version Dependabot last moved it to.
    assert re.search(r"(?m)^mutmut==\S+$", requirements)
    # requirements-test.txt, through uv.lock, as the hash-checked set locks/requirements-test*.
    assert "python -m pip install --require-hashes -r locks/requirements-test-docs.txt" in workflow
    assert "python -m pip install --require-hashes -r locks/requirements-test.txt" in workflow
    assert re.search(
        r"(?m)^mutmut==\S+ \\$", Path("locks/requirements-test.txt").read_text(encoding="utf-8")
    )
    assert "python -m pip install mutmut" not in workflow
