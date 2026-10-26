#!/bin/sh
set -eu

project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output_dir=${1:-"$project_root/.private/debian-validation"}
package_name=duo-control
package_version=${DUO_CONTROL_PACKAGE_VERSION:-0.1.0}
architecture=$(dpkg --print-architecture)
cargo_bin=${CARGO_BIN:-cargo}
display_writes=${DUO_CONTROL_PACKAGE_DISPLAY_WRITES:-0}

case "$display_writes" in
    0)
        cargo_features=packaged-helper-paths
        package_dependencies='libkf5screen-bin (>= 4:5.27.5-2)'
        description='Read-only hardware and KDE KScreen inventory for ASUS Duo laptops.'
        feature_description=' Display-write features are not included in this Debian package.'
        ;;
    1)
        cargo_features=packaged-display-writes
        package_dependencies='libkf5screen-bin (>= 4:5.27.5-2), util-linux (>= 2.38.1-5+deb12u3)'
        description='Hardware discovery and experimental timed display control for ASUS Duo laptops.'
        feature_description=' Display writes are experimental, opt-in, and not enabled by default.'
        ;;
    *)
        printf '%s\n' 'DUO_CONTROL_PACKAGE_DISPLAY_WRITES must be 0 or 1' >&2
        exit 2
        ;;
esac

case "$package_version" in
    ''|*[!0-9A-Za-z.+:~-]*)
        printf '%s\n' "invalid Debian package version" >&2
        exit 2
        ;;
esac

mkdir -p "$output_dir"
temporary_root=$(mktemp -d "${TMPDIR:-/tmp}/duo-control-deb.XXXXXX")
trap 'rm -rf "$temporary_root"' EXIT HUP INT TERM

if [ "$display_writes" = 1 ]; then
    DUO_KSCREEN_DOCTOR_PATH=/usr/bin/kscreen-doctor DUO_SETSID_PATH=/usr/bin/setsid \
        "$cargo_bin" build --locked --release --features "$cargo_features" --manifest-path "$project_root/Cargo.toml"
else
    DUO_KSCREEN_DOCTOR_PATH=/usr/bin/kscreen-doctor \
        "$cargo_bin" build --locked --release --features "$cargo_features" --manifest-path "$project_root/Cargo.toml"
fi

stage="$temporary_root/$package_name"
mkdir -p "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/doc/$package_name"

cat > "$stage/DEBIAN/control" <<CONTROL
Package: $package_name
Version: $package_version
Section: utils
Priority: optional
Maintainer: Quentin Cartier <daoliangshumaishuji@gmail.com>
Architecture: $architecture
Depends: $package_dependencies
Description: ASUS Duo hardware discovery CLI
 $description
$feature_description
CONTROL

install -m 0755 "$project_root/target/release/duo-control" "$stage/usr/bin/duo-control"
install -m 0644 "$project_root/README.md" "$stage/usr/share/doc/$package_name/README.md"
install -m 0644 "$project_root/LICENSE" "$stage/usr/share/doc/$package_name/LICENSE"

dpkg-deb --build --root-owner-group "$stage" "$output_dir/$package_name.deb" >/dev/null
python3 "$project_root/packaging/candidate_manifest.py" \
    "$output_dir/$package_name.manifest.json" "$output_dir/$package_name.deb" >/dev/null
printf '%s\n' "$output_dir/$package_name.deb"
