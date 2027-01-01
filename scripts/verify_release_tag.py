"""Authenticate an annotated release tag before checking out any candidate code.

Run from the trusted main checkout. stdin contains one JSON page of the
repository owner's public SSH signing keys per line. stdout is the verified commit only.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

SIGNATURE = b"-----BEGIN SSH SIGNATURE-----"
KEY = re.compile(
    r"((?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|"
    r"sk-(?:ssh-ed25519|ecdsa-sha2-nistp256)@openssh\.com) [A-Za-z0-9+/]+=*)"
    r"(?: [^\r\n]*)?"
)


def _signers(pages: object) -> str:
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise ValueError("expected pages of owner SSH signing keys")
    lines = []
    for page in pages:
        for item in page:
            key = item.get("key") if isinstance(item, dict) else None
            match = KEY.fullmatch(key) if isinstance(key, str) else None
            if not match:
                raise ValueError("invalid owner SSH signing key entry")
            lines.append(f"owner {match.group(1)}\n")
    if not lines:
        raise ValueError("register an SSH signing key on the repository owner's GitHub account")
    return "".join(lines)


def _git(*args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", *args], check=True, capture_output=True, timeout=30
    ).stdout


def verify(tag: str, revision: str, pages: object) -> str:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("expected a vX.Y.Z tag")
    signers = _signers(pages)
    try:
        oid = _git("rev-parse", "--verify", f"refs/tags/{tag}").strip().decode("ascii")
        data = _git("cat-file", "tag", oid)
    except subprocess.CalledProcessError as exc:
        raise ValueError("expected an existing annotated release tag") from exc

    # Verify the exact signed bytes. Peeling with ^{} alone would also allow
    # an alias of a signed tag, or a tag that points to another tag.
    header = re.match(rb"object ([0-9a-f]{40})\ntype commit\ntag ([^\n]+)\ntagger ", data)
    if not header or header[2] != tag.encode():
        raise ValueError("the signed tag name and direct commit target are required")
    commit = header[1].decode("ascii")
    if revision not in {commit, oid} or _git("cat-file", "-t", commit).strip() != b"commit":
        raise ValueError("tag target does not match the GitHub event revision")
    message, marker, rest = data.partition(SIGNATURE)
    if (
        not marker
        or not message.endswith(b"\n")
        or marker in rest
        or not rest.endswith(b"-----END SSH SIGNATURE-----\n")
    ):
        raise ValueError("sign the annotated tag using an owner SSH signing key")

    with TemporaryDirectory() as tmp:
        allowed = Path(tmp) / "signers"
        allowed.write_text(signers, encoding="ascii")
        signature = Path(tmp) / "signature"
        signature.write_bytes(marker + rest)
        result = subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(allowed),
                "-I",
                "owner",
                "-n",
                "git",
                "-s",
                str(signature),
            ],
            input=message,
            capture_output=True,
            check=False,
            timeout=30,
        )
        if result.returncode:
            raise ValueError("tag signature did not verify against the owner's SSH signing keys")
    return commit


if __name__ == "__main__":
    try:
        name, sha = sys.argv[1:]
        print(verify(name, sha, [json.loads(line) for line in sys.stdin]))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Release blocked: {error}")
