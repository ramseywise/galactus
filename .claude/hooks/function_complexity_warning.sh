#!/usr/bin/env bash

set -euo pipefail

source "$(dirname "$0")/lib.sh"
warn_needs jq python3

path=$(claude_path)
[ -z "$path" ] && exit 0
echo "$path" | grep -qE '^/?.*/src/.*\.py$|^src/.*\.py$' || exit 0

# `|| status=$?`: under `set -e` a bare exit 10 would end the script here, before
# the status branch below, and the warning would never be logged.
status=0
python3 - "$path" <<'PY' || status=$?
import ast
import os
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    tree = ast.parse(fh.read(), filename=path)

for node in ast.walk(tree):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if not hasattr(node, "end_lineno") or not hasattr(node, "lineno"):
            continue
        length = node.end_lineno - node.lineno + 1
        if length > 40:
            name = getattr(node, "name", "<anonymous>")
            print(f"Function complexity warning in {path}: {name} spans {length} lines", file=sys.stderr)
            sys.exit(10)
PY

if [ "$status" -eq 10 ]; then
  log_event "function_complexity_warning" 0 "$path"
else
  log_event "function_complexity_warning" 0 "pass: $path"
fi
exit 0
