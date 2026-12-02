"""Patches kept byte for byte.

A diff from git holds each file's own bytes: CRLF line endings, text that is not UTF-8.
Python's text mode changes both. It turns CRLF into LF when it reads, writes LF as CRLF on
Windows, and decodes with the locale's encoding there, so a patch that went through it no
longer applies with `git apply`. These helpers carry git's output as text without changing a
byte: UTF-8, with any byte that is not UTF-8 kept as a surrogate (`surrogateescape`).
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["decode_git_output", "patch_bytes", "read_patch", "write_patch"]


def decode_git_output(data: bytes) -> str:
    """git's output as text, every byte kept and line endings as git wrote them."""

    return data.decode("utf-8", errors="surrogateescape")


def patch_bytes(text: str) -> bytes:
    """The bytes of a patch held as text by `decode_git_output` or `read_patch`."""

    return text.encode("utf-8", errors="surrogateescape")


def read_patch(path: Path) -> str:
    """A patch file as text, every byte kept."""

    return decode_git_output(path.read_bytes())


def write_patch(path: Path, text: str) -> None:
    """Write a patch with exactly the bytes git gave it, on every platform."""

    path.write_bytes(patch_bytes(text))
