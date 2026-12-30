#!/bin/bash
set -u
sha=""
reason=""
while [ $# -gt 0 ]; do
  case "$1" in
    --sha)
      [ $# -ge 2 ] || { echo "check-green-approval-input: --sha needs a value" >&2; exit 2; }
      sha="$2"; shift 2 ;;
    --reason)
      [ $# -ge 2 ] || { echo "check-green-approval-input: --reason needs a value" >&2; exit 2; }
      reason="$2"; shift 2 ;;
    -h|--help)
      echo "usage: check-green-approval-input.sh <40-hex-sha> <reason...>"
      echo "       check-green-approval-input.sh --sha <sha> --reason <reason>"
      exit 0 ;;
    *)
      if [ -z "$sha" ]; then
        sha="$1"; shift
      else
        reason="${reason:+$reason }$1"; shift
      fi ;;
  esac
done
sha="${sha:-${COMMIT_SHA:-}}"
reason="${reason:-${REASON:-}}"
fail=0
if ! printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "check-green-approval-input: commit SHA must be 40 lowercase hex chars: '$sha'" >&2
  fail=1
fi
trimmed="$(printf '%s' "$reason" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
if [ -z "$trimmed" ]; then
  echo "check-green-approval-input: reason must be non-empty" >&2
  fail=1
fi
if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "check-green-approval-input: OK sha=$sha reason=$trimmed"
exit 0
