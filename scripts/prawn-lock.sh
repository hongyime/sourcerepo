#!/bin/bash
set -u
usage() {
  echo "usage: prawn-lock.sh [--repo <name>] [--timeout <seconds>] -- <command...>" >&2
  echo "       prawn-lock.sh <repo-name> -- <command...>" >&2
}
repo=""
timeout=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo)
      [ $# -ge 2 ] || { usage; exit 2; }
      repo="$2"; shift 2 ;;
    --timeout)
      [ $# -ge 2 ] || { usage; exit 2; }
      timeout="$2"; shift 2 ;;
    --)
      shift; break ;;
    -*)
      usage; exit 2 ;;
    *)
      if [ -z "$repo" ]; then
        repo="$1"; shift
      else
        break
      fi ;;
  esac
done
if [ $# -eq 0 ]; then
  usage
  exit 2
fi
if ! command -v flock >/dev/null 2>&1; then
  echo "prawn-lock: flock not found in PATH" >&2
  exit 1
fi
if [ -z "$repo" ]; then
  toplevel="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
  repo="$(basename "$toplevel")"
fi
repo="$(printf '%s' "$repo" | tr -c 'A-Za-z0-9._-' '_')"
lock_dir="/tmp/prawn-locks"
mkdir -p "$lock_dir"
lock_file="$lock_dir/$repo.lock"
if [ -n "$timeout" ]; then
  exec flock -w "$timeout" "$lock_file" "$@"
else
  exec flock "$lock_file" "$@"
fi
