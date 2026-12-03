#!/usr/bin/env bash
# Refresh uv.lock from pyproject.toml, holding every package pinned in
# constraints-ci.txt at its pinned version (`uv lock` alone keeps whatever the
# lock already has). Used by `make lock` and the Dependabot lock-refresh job.
#
# A package pinned per Python version (`pkg==A; python_version < "3.11"` and
# `pkg==B; python_version >= "3.11"`) cannot take two `-P pkg==X` pins, so it is
# upgraded by name: uv picks the newest version each Python range allows, and
# tests/test_dependency_lock.py fails if that is not the pinned one.
#
# A package the lock contains but only requirements*.txt pins (PyYAML, pygments,
# idna) is held at that pin too, so a Dependabot bump of it moves the lock with
# it. When constraints-ci.txt also pins the package, its pin wins.
set -euo pipefail
cd "$(dirname "$0")/.."

pins=()
while read -r pin; do
  pins+=(-P "$pin")
done < <(sed -nE '/;/!s/^([A-Za-z0-9_.-]+)==([^ ;#]+).*/\1==\2/p' constraints-ci.txt | grep -v '^uv==')
while read -r name; do
  pins+=(-P "$name")
done < <(sed -nE 's/^([A-Za-z0-9_.-]+)==[^ ;#]+ *;.*/\1/p' constraints-ci.txt | sort -u)
while read -r pin; do
  pins+=(-P "$pin")
done < <(awk '
  function key(name) { name = tolower(name); gsub(/[-_.]+/, "-", name); return name }
  FILENAME == "uv.lock" {
    if ($1 == "name" && $2 == "=") { name = $3; gsub(/"/, "", name); locked[key(name)] = 1 }
    next
  }
  FILENAME == "constraints-ci.txt" {
    if ($0 ~ /^[A-Za-z0-9_.-]+==/) { split($0, part, "=="); held[key(part[1])] = 1 }
    next
  }
  $0 ~ /^[A-Za-z0-9_.-]+(\[[A-Za-z0-9_,. -]*\])?==/ && $0 !~ /;/ {
    split($0, part, "==")
    name = part[1]; sub(/\[.*/, "", name)
    version = part[2]; sub(/[ #].*/, "", version)
    if ((key(name) in locked) && !(key(name) in held) && !(key(name) in seen)) {
      seen[key(name)] = 1
      print name "==" version
    }
  }
' uv.lock constraints-ci.txt requirements*.txt)

uv lock "${pins[@]}"
