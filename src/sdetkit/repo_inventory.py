"""Walk the repository tree and cache the file inventory."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .security import safe_path

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".sdetkit",
        ".hypothesis",
        ".nox",
        ".tox",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
        "site",
    }
)


SKIP_FILES: frozenset[str] = frozenset({".coverage"})


INVENTORY_STRICT_MAX_FILES_DEFAULT = 5000


INVENTORY_STRICT_MAX_FILES_ENV = "SDETKIT_INVENTORY_STRICT_MAX_FILES"


def _iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIP_DIRS and not d.endswith(".egg-info") and not d.startswith(".venv")
        )
        for fname in sorted(filenames):
            if fname in SKIP_FILES:
                continue
            p = Path(dirpath) / fname
            if p.is_file():
                files.append(p)
    files.sort(key=lambda x: x.relative_to(root).as_posix())
    return files


def _resolve_inventory_strict_max_files(cli_value: int | None = None) -> int:
    if cli_value is not None:
        return max(0, int(cli_value))

    strict_limit_raw = os.environ.get(INVENTORY_STRICT_MAX_FILES_ENV, "").strip()
    if strict_limit_raw:
        try:
            return max(0, int(strict_limit_raw))
        except ValueError:
            return INVENTORY_STRICT_MAX_FILES_DEFAULT
    return INVENTORY_STRICT_MAX_FILES_DEFAULT


@dataclass(frozen=True)
class FileInfo:
    path: str
    mtime_ns: int
    size: int
    ctime_ns: int = -1

    @property
    def rel_path(self) -> str:
        return self.path

    def to_dict(self) -> dict[str, int | str]:
        return {
            "path": self.path,
            "mtime_ns": self.mtime_ns,
            "size": self.size,
            "ctime_ns": self.ctime_ns,
        }

    @classmethod
    def from_dict(cls, d: dict[str, object]) -> FileInfo:
        path = d.get("path")
        mtime_ns = d.get("mtime_ns")
        size = d.get("size")
        ctime_ns = d.get("ctime_ns", -1)
        if not isinstance(path, str):
            raise TypeError("path must be str")
        if not isinstance(mtime_ns, int):
            raise TypeError("mtime_ns must be int")
        if not isinstance(size, int):
            raise TypeError("size must be int")
        if not isinstance(ctime_ns, int):
            raise TypeError("ctime_ns must be int")
        return cls(path=path, mtime_ns=mtime_ns, size=size, ctime_ns=ctime_ns)


def _inventory_for_root(repo_root: Path) -> list[FileInfo]:
    out: list[FileInfo] = []
    for fp in _iter_files(repo_root):
        st = fp.stat()
        out.append(
            FileInfo(
                path=fp.relative_to(repo_root).as_posix(),
                mtime_ns=st.st_mtime_ns,
                size=st.st_size,
                ctime_ns=int(getattr(st, "st_ctime_ns", 0)),
            )
        )
    return out


class _FileInventoryCache:
    def __init__(self, root: Path, *, strict_max_files: int | None = None) -> None:
        self.root = root
        self.strict_max_files = strict_max_files
        self._stats: dict[str, int] = {"hits": 0, "misses": 0, "writes": 0, "invalidations": 0}

    def stats(self) -> dict[str, int]:
        return dict(self._stats)

    def _path_for_root(self, repo_root: Path) -> Path:
        h = hashlib.sha256(str(repo_root.resolve()).encode("utf-8")).hexdigest()
        return self.root / h[:2] / f"{h}.json"

    def _load_cache(self, cache_path: Path) -> tuple[dict[str, int], list[FileInfo]] | None:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return None
        if not isinstance(raw, dict):
            return None
        if raw.get("schema_version") != 1:
            return None
        dirs_raw = raw.get("dirs")
        files_raw = raw.get("files")
        if not isinstance(dirs_raw, list) or not isinstance(files_raw, list):
            return None

        dirs: dict[str, int] = {}
        for d in dirs_raw:
            if not isinstance(d, dict):
                return None
            p = d.get("path")
            m = d.get("mtime_ns")
            if not isinstance(p, str) or not isinstance(m, int):
                return None
            dirs[p] = m

        files: list[FileInfo] = []
        for f in files_raw:
            if not isinstance(f, dict):
                return None
            files.append(FileInfo.from_dict(f))

        return dirs, files

    def _validate_dirs(self, repo_root: Path, dirs: dict[str, int]) -> bool:
        for rel, expected in dirs.items():
            p = repo_root if rel == "." else (repo_root / rel)
            try:
                st = p.stat()
            except FileNotFoundError:
                return False
            if st.st_mtime_ns != expected:
                return False
        return True

    def _validate_files(self, repo_root: Path, files: list[FileInfo]) -> bool:
        expected_paths = {f.path for f in files}
        for f in files:
            p = repo_root / f.path
            try:
                st = p.stat()
            except FileNotFoundError:
                return False
            if st.st_mtime_ns != f.mtime_ns:
                return False
            if st.st_size != f.size:
                return False
            expected_ctime = int(getattr(f, "ctime_ns", -1))
            if expected_ctime != -1 and int(getattr(st, "st_ctime_ns", 0)) != expected_ctime:
                return False

        strict_limit = _resolve_inventory_strict_max_files(self.strict_max_files)
        if len(files) > strict_limit:
            return True

        current_paths = {fp.relative_to(repo_root).as_posix() for fp in _iter_files(repo_root)}
        if current_paths != expected_paths:
            return False
        return True

    def _dirs_for_inventory(self, inventory: list[FileInfo]) -> list[str]:
        seen: set[str] = {"."}
        for f in inventory:
            parents = Path(f.path).parents
            for parent in parents:
                s = parent.as_posix()
                if s == ".":
                    break
                seen.add(s)
        return sorted(seen)

    def _atomic_write_json(self, path: Path, payload: object) -> None:
        b = (
            json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        f = None
        try:
            f = tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
            )
            tmp = f.name
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            f = None
            os.replace(tmp, path)
            try:
                dfd = os.open(str(path.parent), getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY)
            except Exception:
                return
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if f is not None:
                try:
                    f.close()
                    # Ignore errors while closing temporary file in best-effort cleanup.
                except Exception as exc:
                    logging.debug(
                        "Failed to close temporary file %r in _atomic_write_json: %s",
                        getattr(f, "name", None),
                        exc,
                        # Ignore errors while removing temporary file in best-effort cleanup.
                        exc_info=True,
                    )
            if tmp is not None and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except Exception as exc:
                    logging.debug(
                        "Failed to remove temporary file %r in _atomic_write_json: %s",
                        tmp,
                        exc,
                        exc_info=True,
                    )

    def save(self, repo_root: Path | None = None, inventory: list[FileInfo] | None = None) -> None:
        if repo_root is None or inventory is None:
            return

        cache_path = self._path_for_root(repo_root)
        inv = sorted(inventory, key=lambda f: f.path)

        dirs_list = self._dirs_for_inventory(inv)
        dirs_payload: list[dict[str, int | str]] = []
        for d in dirs_list:
            rp = repo_root if d == "." else (repo_root / d)
            dirs_payload.append({"path": d, "mtime_ns": rp.stat().st_mtime_ns})

        payload = {
            "schema_version": 1,
            "dirs": dirs_payload,
            "files": [f.to_dict() for f in inv],
        }

        try:
            self._atomic_write_json(cache_path, payload)
            self._stats["writes"] = int(self._stats.get("writes", 0)) + 1
        except Exception:
            return

    def get_inventory(self, repo_root: Path) -> list[FileInfo]:
        cache_path = self._path_for_root(repo_root)
        cache_path.parent.mkdir(parents=True, exist_ok=True)

        loaded: tuple[dict[str, int], list[FileInfo]] | None = None
        try:
            loaded = self._load_cache(cache_path)
        except FileNotFoundError:
            self._stats["misses"] = int(self._stats.get("misses", 0)) + 1
        except Exception:
            self._stats["misses"] = int(self._stats.get("misses", 0)) + 1
            loaded = None

        if loaded is not None:
            dirs, files = loaded
            ok = False
            try:
                ok = self._validate_dirs(repo_root, dirs) and self._validate_files(repo_root, files)
            except Exception:
                ok = False

            if ok:
                self._stats["hits"] = int(self._stats.get("hits", 0)) + 1
                return files

            self._stats["invalidations"] = int(self._stats.get("invalidations", 0)) + 1
            self._stats["misses"] = int(self._stats.get("misses", 0)) + 1

        inventory = _inventory_for_root(repo_root)
        inventory = sorted(inventory, key=lambda f: f.path)
        self.save(repo_root, inventory)
        return inventory

    def digest_for(self, repo_root: Path, rel: str | Path | None = None) -> str:
        if rel is None:
            files = self.get_inventory(repo_root)
            items = [f.to_dict() for f in sorted(files, key=lambda f: f.path)]
            b = json.dumps(items, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
            return hashlib.sha256(b).hexdigest()

        rel_s = str(rel).replace("\\", "/")
        if rel_s == "__repo_tree__":
            return _repo_audit_tree_sig(repo_root, self.root)
        try:
            files = self.get_inventory(repo_root)
        except Exception:
            files = []

        mtime_ns = None
        size = None
        ctime_ns = None
        for f in files:
            fp = getattr(f, "path", None) or getattr(f, "rel_path", None)
            if fp == rel_s:
                mtime_ns = int(getattr(f, "mtime_ns", 0))
                size = int(getattr(f, "size", 0))
                ctime_ns = int(getattr(f, "ctime_ns", -1))
                break

        payload: dict[str, object]
        if mtime_ns is None:
            payload = {"path": rel_s, "missing": True}
        else:
            payload = {"path": rel_s, "mtime_ns": mtime_ns, "size": size, "ctime_ns": ctime_ns}

        b = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(b).hexdigest()


class RepoRuleExecutionContext:
    def __init__(
        self, root: Path, inventory: _FileInventoryCache, changed: set[str] | None = None
    ) -> None:
        self._root = root
        self._inventory = inventory
        self._deps: set[str] = set()
        self.changed_files = set(changed or set())

    def track_file(self, path: str | Path) -> None:
        rel = Path(path).as_posix() if not isinstance(path, Path) else path.as_posix()
        rel = rel.lstrip("/") or "."
        self._deps.add(rel)

    def track_repo_tree(self) -> None:
        self._deps.add("__repo_tree__")

    def read_text(self, path: str | Path, *, encoding: str = "utf-8") -> str:
        rel = Path(path).as_posix() if not isinstance(path, Path) else path.as_posix()
        self.track_file(rel)
        target = safe_path(self._root, rel, allow_absolute=False)
        return target.read_text(encoding=encoding)

    def dependency_manifest(self) -> dict[str, str | None]:
        manifest: dict[str, str | None] = {}
        for rel in sorted(self._deps):
            manifest[rel] = self._inventory.digest_for(self._root, rel)
        return manifest


def _repo_audit_tree_sig(repo_root: Path, ignore_dir: Path | None = None) -> str:
    ignore_prefixes: list[str] = [".git"]
    if ignore_dir is not None:
        try:
            rel = ignore_dir.relative_to(repo_root).as_posix().rstrip("/")
        except ValueError:
            rel = ""
        if rel:
            ignore_prefixes.append(rel)

    def _skip(relp: str) -> bool:
        for pref in ignore_prefixes:
            if relp == pref or relp.startswith(pref + "/"):
                return True
        return False

    items: list[tuple[str, int, int, int]] = []
    tracked: list[str] | None = None

    if (repo_root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-z"],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            if proc.returncode == 0:
                parts = proc.stdout.split(b"\x00")
                tracked = [p.decode("utf-8", errors="surrogateescape") for p in parts if p]
        except OSError:
            tracked = None

    if tracked is not None:
        for relp in tracked:
            relp = relp.replace("\\\\", "/").lstrip("/")
            if not relp or _skip(relp):
                continue
            fp = repo_root / relp
            try:
                st = fp.stat()
            except OSError:
                continue
            items.append(
                (relp, int(st.st_mtime_ns), int(st.st_size), int(getattr(st, "st_ctime_ns", 0)))
            )
    else:
        for fp in _iter_files(repo_root):
            relp = fp.relative_to(repo_root).as_posix()
            if _skip(relp):
                continue
            st = fp.stat()
            items.append(
                (relp, int(st.st_mtime_ns), int(st.st_size), int(getattr(st, "st_ctime_ns", 0)))
            )

    items.sort()
    b = json.dumps(items, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(b).hexdigest()
