#!/bin/sh
# Export a publishable copy WITHOUT git history into <target>, then scan it for private markers.
# Usage: AGENTMEM_DENY_FILE=/path/outside/repo/deny.txt scripts/export_public.sh <target>
set -eu
src=$(cd "$(dirname "$0")/.." && pwd)
target=${1:?target directory}
[ -e "$target" ] && { echo "refusing: $target exists"; exit 1; }
mkdir -p "$target"
cd "$src"
git ls-files | grep -v -E '^(eval/adapters/)' | while read -r f; do
  mkdir -p "$target/$(dirname "$f")"; cp "$f" "$target/$f"
done
python3 "$src/scripts/privacy_scan.py" "$target"
cd "$target" && git init -q && git add -A && git -c user.name="agentmem" -c user.email="agentmem@example.org" commit -qm "agentmem 0.1.0"
echo "exported to $target (fresh history, not pushed)"
