import sys
from pathlib import Path

bad = []

legacy_root = [
    ".gitlab-ci.cycle66-advanced-reference.yml",
    ".jenkins.cycle67-advanced-reference.Jenkinsfile",
    ".tekton.cycle68-self-hosted-reference.yaml",
]
bad.extend([f"forbidden: {p}" for p in legacy_root if Path(p).exists()])

# The reference CI templates `sdetkit ci validate-templates` checks in this repository.
required_templates = [
    "examples/ci/gitlab/gitlab-advanced-reference.yml",
    "examples/ci/jenkins/jenkins-advanced-reference.Jenkinsfile",
    "examples/ci/tekton/tekton-self-hosted-reference.yaml",
]
bad.extend([f"missing: {p}" for p in required_templates if not Path(p).exists()])

if bad:
    sys.stderr.write("Repo layout invariant violations:\n" + "\n".join(bad) + "\n")
    raise SystemExit(1)

print("ok: repo layout invariants hold")
