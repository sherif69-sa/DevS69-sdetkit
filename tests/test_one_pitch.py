"""The public introduction and the example readers can run from the checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from markdown_it import MarkdownIt

PITCH = (
    "SDETKit checks your project before you ship. "
    "One verdict shows the evidence, what to fix, and what went untested."
)
ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
HOME = (ROOT / "docs/index.md").read_text(encoding="utf-8")


def test_package_site_and_front_pages_share_one_pitch() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["description"] == PITCH
    # The rest of the site config includes MkDocs-specific YAML tags.
    config = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    description = next(line for line in config.splitlines() if line.startswith("site_description:"))
    assert yaml.safe_load(description)["site_description"] == PITCH
    for page in (README, HOME):
        assert PITCH in page.split("## ", 1)[0]


def test_readme_leads_with_output_from_the_bundled_project(tmp_path: Path) -> None:
    example = "examples/adoption/real-repo"
    args = ["-m", "sdetkit", "attack", "--root", example, "--lane", "repo_health"]
    command = "python " + " ".join(args)
    introduction = README.partition("sdetkit==2.1.0")[0]
    assert command in introduction
    shutil.copytree(ROOT / example, tmp_path / example)
    result = subprocess.run(
        [sys.executable, *args],
        cwd=tmp_path,
        env={**os.environ, "SDETKIT_CACHE_DIR": str(tmp_path / "cache")},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout.startswith("# SDETKit attack: NO_SHIP")
    summary = result.stdout.split("\n## Problems", 1)[0].rstrip()
    assert f"```text\n{summary}\n```" in introduction
    finding = next(
        block
        for block in result.stdout.split("\n\n")
        if block.startswith("- **repo_health**: release_meta:")
    )
    assert "missing changelog heading" in finding
    assert f"```text\n{finding}\n```" in introduction


def test_front_pages_distinguish_source_and_release_and_explain_writes() -> None:
    for page in (README, HOME):
        source, pin, release = page.partition("sdetkit==2.1.0")
        assert "`main`" in source and "python -m sdetkit attack" in source
        assert pin and "python -m sdetkit gate fast" in release
        assert "auto-fix --dry-run" in page
        assert "auto-fix --apply" in page
        assert "user cache" in page
        assert "field-corpus.md" in page
        assert "planted-defect-proof.md" in page
        assert "public-launch-proof.md" not in page


def test_docs_distinguish_pytest_replay_paths() -> None:
    for name in ("attack", "lanes", "faq", "security-model", "flake-hunter"):
        page = (ROOT / "docs" / f"{name}.md").read_text(encoding="utf-8")
        assert "lanes/flakiness/capsules/" in page, name
        if name in {"flake-hunter", "faq", "security-model"}:
            assert "`capsules/`" in page, name
            assert "--capsule-dir" in page, name


class _PackageLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"a", "img"}:
            self.urls.append(dict(attrs).get("href" if tag == "a" else "src") or "")


def test_package_description_links_work_outside_github() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    parser = _PackageLinks()
    parser.feed(MarkdownIt().render((ROOT / project["readme"]).read_text(encoding="utf-8")))
    parser.close()
    assert any(url.endswith("/docs/release-verification.md") for url in parser.urls)
    for url in parser.urls:
        link = urlsplit(url)
        assert link.scheme == "https" and link.hostname, url
        # PyPI has no repository-relative paths. Check the linked checkout too.
        for kind in ("blob", "tree"):
            prefix = f"https://github.com/sherif69-sa/DevS69-sdetkit/{kind}/main/"
            if url.startswith(prefix):
                target = ROOT / urlsplit(url.removeprefix(prefix)).path
                assert target.is_file() if kind == "blob" else target.is_dir(), url
