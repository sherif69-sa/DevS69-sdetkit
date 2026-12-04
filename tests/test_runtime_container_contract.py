from __future__ import annotations

from pathlib import Path


def test_runtime_dockerfile_uses_sdetkit_entrypoint() -> None:
    dockerfile = Path("Dockerfile.runtime")
    assert dockerfile.exists()
    text = dockerfile.read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["sdetkit"]' in text
    assert 'CMD ["--help"]' in text
    # Hash-checked dependencies, then the project's own wheel without dependencies.
    assert "python -m pip install --no-cache-dir --require-hashes -r locks/runtime.txt" in text
    assert "python -m pip install --no-cache-dir --no-deps /tmp/wheels/*.whl" in text
