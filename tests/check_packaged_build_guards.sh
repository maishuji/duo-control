#!/bin/sh
set -eu

check_failure() {
    expected="$1"
    shift

    if output=$("$@" 2>&1); then
        printf 'command unexpectedly succeeded: %s\n' "$*" >&2
        exit 1
    fi

    if ! printf '%s\n' "$output" | grep -F "$expected" >/dev/null; then
        printf 'command failed without expected diagnostic: %s\n' "$expected" >&2
        printf '%s\n' "$output" >&2
        exit 1
    fi
}

check_failure \
    'DUO_KSCREEN_DOCTOR_PATH is required by the selected packaged feature' \
    env -u DUO_KSCREEN_DOCTOR_PATH cargo check --locked --features packaged-helper-paths

check_failure \
    'DUO_KSCREEN_DOCTOR_PATH must be a non-empty absolute path' \
    env DUO_KSCREEN_DOCTOR_PATH= cargo check --locked --features packaged-helper-paths

check_failure \
    'DUO_KSCREEN_DOCTOR_PATH must be a non-empty absolute path' \
    env DUO_KSCREEN_DOCTOR_PATH=relative/kscreen-doctor cargo check --locked --features packaged-helper-paths

check_failure \
    'DUO_SETSID_PATH is required by the selected packaged feature' \
    env -u DUO_SETSID_PATH cargo check --locked --features packaged-display-writes

check_failure \
    'DUO_SETSID_PATH must be a non-empty absolute path' \
    env DUO_SETSID_PATH= cargo check --locked --features packaged-display-writes

check_failure \
    'DUO_SETSID_PATH must be a non-empty absolute path' \
    env DUO_SETSID_PATH=relative/setsid cargo check --locked --features packaged-display-writes
