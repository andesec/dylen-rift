#!/bin/bash
# Stage the self-contained Apple Silicon backend without user configuration.
set -euo pipefail

repo_root=$(cd "$(dirname "$0")/../.." && pwd)
package_dir="$repo_root/desktop/.packaging"
archive_name='cpython-3.13.18+20261110-aarch64-apple-darwin-install_only_stripped.tar.gz'
archive_sha='7a2384641584ab9984221fcb0fc9265df465922af71be71410529e2a9c3f0540'
archive_url="https://github.com/astral-sh/python-build-standalone/releases/download/20261110/$archive_name"

mkdir -p "$package_dir/downloads"
archive_path="$package_dir/downloads/$archive_name"
if [ ! -f "$archive_path" ]; then
  curl --fail --location --output "$archive_path.part" "$archive_url"
  mv "$archive_path.part" "$archive_path"
fi
printf '%s  %s\n' "$archive_sha" "$archive_path" | shasum -a 256 -c -

stage_dir=$(mktemp -d "$package_dir/backend.XXXXXX")
trap 'rm -rf "$stage_dir"' EXIT
tar -xzf "$archive_path" -C "$stage_dir"

uv export --project "$repo_root" --frozen --no-dev --no-emit-project --output-file "$stage_dir/requirements.txt" > /dev/null
uv pip sync --python "$stage_dir/python/bin/python3.13" --target "$stage_dir/site-packages" --require-hashes "$stage_dir/requirements.txt"

# Ship runtime sources and resources, excluding developer caches and local state.
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' "$repo_root/app" "$repo_root/migrations" "$repo_root/skills" "$stage_dir/"
cp "$repo_root/Dockerfile" "$stage_dir/"
mkdir -p "$stage_dir/runtime" "$stage_dir/tests/fixtures" "$stage_dir/desktop/src/main" "$stage_dir/desktop/src/preload"
for relative in \
  runtime/seccomp-browser.json \
  runtime/gateway-requirements.lock \
  tests/fixtures/runtime_acceptance.py \
  tests/fixtures/runtime_probe.py \
  tests/test_runtime_isolation.py \
  desktop/src/main/index.ts \
  desktop/src/main/pythonBridge.ts \
  desktop/src/main/terminalState.ts \
  desktop/src/preload/index.ts; do
  cp "$repo_root/$relative" "$stage_dir/$relative"
done

rm -rf "$package_dir/backend"
mv "$stage_dir" "$package_dir/backend"
trap - EXIT
printf 'Staged self-contained backend at %s\n' "$package_dir/backend"
