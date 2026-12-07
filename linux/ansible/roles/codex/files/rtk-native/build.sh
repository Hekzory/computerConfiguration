#!/usr/bin/env bash
set -euo pipefail

target=${1:?Pass a Linux musl target}
build_dir=${2:?Pass a build directory}
case "$target" in
    x86_64-unknown-linux-musl|aarch64-unknown-linux-musl) ;;
    *) printf 'Unsupported RTK target: %s\n' "$target" >&2; exit 2 ;;
esac
files=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=/dev/null
source "$files/source.env"
mkdir -p -- "$build_dir"
build_dir=$(cd -- "$build_dir" && pwd)
workspace=$(mktemp -d "$build_dir/source.XXXXXXXX")
archive="$workspace/upstream.tar.gz"
curl --fail --show-error --silent --location --proto '=https' --retry 3 \
    "https://codeload.github.com/rtk-ai/rtk/tar.gz/refs/tags/v$RTK_VERSION" -o "$archive"
printf '%s  %s\n' "$RTK_SOURCE_SHA256" "$archive" | sha256sum --check
tar -xzf "$archive" -C "$workspace"
cd "$workspace/rtk-$RTK_VERSION"
git apply --unidiff-zero --check "$files/rtk.patch"
git apply --unidiff-zero "$files/rtk.patch"

export CARGO_TARGET_DIR="$build_dir/target"
cargo "+$RTK_RUST_VERSION" test --locked --no-default-features --target "$target" \
    --lib core::conservative_view::tests
cargo "+$RTK_RUST_VERSION" build --locked --no-default-features --release --target "$target" --bin rtk
binary="$CARGO_TARGET_DIR/$target/release/rtk"
python3 "$files/verify.py" "$binary"

install -Dm755 "$binary" "$workspace/package/rtk"
install -Dm644 LICENSE "$workspace/package/LICENSE"
tar -czf "$build_dir/rtk-oss-$target.tar.gz" -C "$workspace/package" rtk LICENSE
(
    cd "$build_dir"
    sha256sum "rtk-oss-$target.tar.gz" > "rtk-oss-$target.tar.gz.sha256"
)
