#!/usr/bin/env bash
# Check every source from this place and publish the result to the source-status branch.
#
#   scripts/run_source_check.sh us      the weekly workflow
#   scripts/run_source_check.sh india   a computer in India, once a week
#
# It checks the code on master, not the files in this folder. Set PYTHON to an
# interpreter that has commoner-probe[all] installed. NO_PUSH=1 stops before the push.
set -euo pipefail

place="${1:-}"
case "$place" in us|india) ;; *) echo "usage: $0 us|india" >&2; exit 1 ;; esac
here="$(cd "$(dirname "$0")/.." && pwd)"
python="${PYTHON:-$here/.venv/bin/python}"
remote="${REMOTE:-$(git -C "$here" remote get-url origin)}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
code="$work/code"
status="$work/status"

git clone -q --depth 1 --branch "${CODE_BRANCH:-master}" "$remote" "$code"
found=0
git ls-remote --exit-code --heads "$remote" source-status >/dev/null || found=$?
if [ "$found" -eq 0 ]; then
  git clone -q --depth 1 --branch source-status "$remote" "$status"
elif [ "$found" -ne 2 ]; then
  # Only 2 means that there is no such branch. An empty start would erase the history.
  echo "could not ask for the source-status branch (git exit code $found)" >&2
  exit 1
else
  git init -q -b source-status "$status"
  git -C "$status" remote add origin "$remote"
fi
# A fixed name, so that a check from a person's computer does not carry theirs.
git -C "$status" config user.name "commoner-probe source check"
git -C "$status" config user.email "noreply@users.noreply.github.com"
git -C "$status" config commit.gpgsign false
git -C "$status" config core.hooksPath /dev/null

export PYTHONPATH="$code"
mkdir -p "$status/$place"
cd "$code"
"$python" scripts/check_sources.py \
  --state "$status/$place/state.json" \
  --sources-json "$status/$place/sources.json" \
  ${SUMMARY:+--summary "$SUMMARY"} ${ONLY:+--only "$ONLY"}

# The other place can publish while this check runs. Then take its result and try again.
cp -R "$status/$place" "$work/result"
for attempt in 1 2 3; do
  "$python" scripts/source_status.py combine "$status"
  git -C "$status" add -A
  git -C "$status" diff --cached --quiet || git -C "$status" commit -q -m "source check from $place"
  if [ -n "${NO_PUSH:-}" ]; then cat "$status/SOURCES.md"; exit 0; fi
  if git -C "$status" push -q origin source-status; then
    [ -z "${ISSUES:-}" ] || "$python" scripts/source_status.py issues "$status"
    exit 0
  fi
  echo "push $attempt was refused" >&2
  git -C "$status" fetch -q --depth 1 origin source-status
  git -C "$status" reset -q --hard FETCH_HEAD
  rm -rf "${status:?}/$place"
  cp -R "$work/result" "$status/$place"
done
echo "could not publish the result" >&2
exit 1
