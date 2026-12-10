"""The coverage thresholds a JavaScript or Java project sets, for `coverage_threshold_lowered`.

`verify change` reads Python's `fail_under`; a JavaScript or Java project sets its minimum
elsewhere:

- Jest's `coverageThreshold` (package.json's `jest` key, `jest.config.json`, or a
  `jest.config.js/ts`), Vitest's `coverage.thresholds` (`vitest.config.js/ts`), and nyc's and
  c8's limits with `check-coverage` (package.json's `nyc`/`c8` key, `.nycrc`, `.c8rc`);
- JaCoCo's `<limit>` rules in pom.xml (`<counter>`, `<value>`, `<minimum>`).

`thresholds` gives each as {metric: value}; a metric that drops or disappears is lowered.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

_METRICS = ("lines", "branches", "functions", "statements")
_JS_CONFIG = re.compile(r"^(?:jest|vitest)\.config\.(?:js|ts|mjs|cjs|mts|cts)$")
_RC_FILES = frozenset({".nycrc", ".nycrc.json", ".c8rc", ".c8rc.json"})
_BLOCK = re.compile(r"\b(?:coverageThreshold|thresholds)\s*:\s*\{")
_JS_METRIC = re.compile(r"\b(lines|branches|functions|statements)\s*:\s*(\d+(?:\.\d+)?)")
_LIMIT = re.compile(r"<limit\b[^>]*>(.*?)</limit>", re.S)
_TAG = r"<{0}>\s*([^<]*?)\s*</{0}>"


def is_threshold_file(name: str) -> bool:
    return (
        name in ("package.json", "jest.config.json", "pom.xml")
        or name in _RC_FILES
        or bool(_JS_CONFIG.match(name))
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _jest(config: Any, prefix: str = "jest") -> dict[str, float]:
    found: dict[str, float] = {}
    threshold = config.get("coverageThreshold") if isinstance(config, Mapping) else None
    if isinstance(threshold, Mapping):
        for scope, metrics in threshold.items():
            if isinstance(metrics, Mapping):
                for metric in _METRICS:
                    value = _number(metrics.get(metric))
                    if value is not None:
                        found[f"{prefix} {scope} {metric}"] = value
    return found


def _istanbul(config: Any, prefix: str) -> dict[str, float]:
    """nyc's and c8's limits, which only gate when `check-coverage` is on."""

    if not isinstance(config, Mapping) or not (
        config.get("check-coverage") or config.get("checkCoverage")
    ):
        return {}
    return {
        f"{prefix} {metric}": value
        for metric in _METRICS
        if (value := _number(config.get(metric))) is not None
    }


def _js_source(text: str) -> dict[str, float]:
    """The metrics in a `coverageThreshold` or `thresholds` block of a JS/TS config file, in
    the order they appear (`lines`, then a second `lines` is `lines#2`)."""

    from .js_tests import mask

    masked = mask(text)
    found: dict[str, float] = {}
    for block in _BLOCK.finditer(masked):
        depth, end = 0, len(masked)
        for index in range(block.end() - 1, len(masked)):
            if masked[index] == "{":
                depth += 1
            elif masked[index] == "}":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        for metric in _JS_METRIC.finditer(masked, block.end(), end):
            key = metric.group(1)
            n = 2
            while key in found:
                key, n = f"{metric.group(1)}#{n}", n + 1
            found[key] = float(metric.group(2))
    return found


def _jacoco(text: str) -> dict[str, float]:
    found: dict[str, float] = {}
    for limit in _LIMIT.finditer(text):
        body = limit.group(1)
        counter = re.search(_TAG.format("counter"), body)
        value = re.search(_TAG.format("value"), body)
        minimum = re.search(_TAG.format("minimum"), body)
        if not minimum:
            continue
        raw = minimum.group(1).strip()
        try:
            number = float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
        except ValueError:
            continue
        key = f"jacoco {(counter.group(1) if counter else 'INSTRUCTION')}/{(value.group(1) if value else 'COVEREDRATIO')}"
        base, n = key, 2
        while key in found:
            key, n = f"{base}#{n}", n + 1
        found[key] = number
    return found


def thresholds(name: str, text: str | None) -> dict[str, float]:
    """{metric: minimum} that the file at `name` (its file name) sets; empty when none."""

    if not text:
        return {}
    if name == "pom.xml":
        return _jacoco(text)
    if _JS_CONFIG.match(name):
        return _js_source(text)
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if name == "package.json":
        return {**_jest(data.get("jest") if isinstance(data, Mapping) else None),
                **_istanbul(data.get("nyc") if isinstance(data, Mapping) else None, "nyc"),
                **_istanbul(data.get("c8") if isinstance(data, Mapping) else None, "c8")}  # fmt: skip
    if name == "jest.config.json":
        return _jest(data)
    if name in _RC_FILES:
        return _istanbul(data, "nyc" if "nyc" in name else "c8")
    return {}


def lowered(before: Mapping[str, float], after: Mapping[str, float]) -> list[str]:
    """Each metric whose minimum dropped or went away, as `metric before -> after`."""

    changes = []
    for metric, value in before.items():
        now = after.get(metric)
        if now is None:
            changes.append(f"{metric} {value:g} -> removed")
        elif now < value:
            changes.append(f"{metric} {value:g} -> {now:g}")
    return changes
