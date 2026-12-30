#!/bin/bash
set -u
target="${1:-.agents/STATE.md}"
if [ -d "$target" ]; then
  target="$target/.agents/STATE.md"
fi
if [ ! -f "$target" ]; then
  echo "check-agent-state: no $target; skipping"
  exit 0
fi
fail=0
lines="$(awk 'END { print NR }' "$target")"
bytes="$(wc -c < "$target" | tr -d ' ')"
if [ "$lines" -gt 60 ]; then
  echo "$target: $lines lines exceeds 60" >&2
  fail=1
fi
if [ "$bytes" -gt 12288 ]; then
  echo "$target: $bytes bytes exceeds 12288" >&2
  fail=1
fi
for section in VERIFIED INFERRED PENDING BLOCKED; do
  if ! grep -qw "$section" "$target"; then
    echo "$target: missing required section $section" >&2
    fail=1
  fi
done
if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "check-agent-state: OK $target ($lines lines, $bytes bytes)"
exit 0
