#!/bin/sh
#
# Install the system libraries that packages of a lock need and the base image lacks.
#
#   sh sysreqs.sh <lock.tsv>
#   sh sysreqs.sh --list <lock.tsv>    print the steps without running them

set -eu

RSVG_PACKAGES="rsvg"
# The base images have no Rust compiler.
RUST_PACKAGES="cellchatr eulerr fru WebGestaltR yaml12"
# rjags 5 needs JAGS 5; Ubuntu 26.04 has 4.3.2.
JAGS_PACKAGES="rjags"
# RBioFormats downloads this library when it is loaded, unless its cache has it.
BIOFORMATS_PACKAGES="RBioFormats"

RUST_VERSION=1.97
JAGS_VERSION=5.0.3
JAGS_SHA256=008af6ef47bc0e4407fc038f25f77dcb8c2fc561f93cd566f0a7411eab5f00a2
JAGS_URL="https://downloads.sourceforge.net/project/mcmc-jags/JAGS/5.x/Source/JAGS-${JAGS_VERSION}.tar.gz"
BIOFORMATS_VERSION=7.3.0
BIOFORMATS_SHA256=2bb2d7bef3dbbeebb3c07b8e59cfc2dae7decd42042760365580352f437b6a85
BIOFORMATS_URL="https://github.com/ome/bioformats/releases/download/v${BIOFORMATS_VERSION}/bioformats_package.jar"

APT_ATTEMPTS=5

apt_updated=0

uses() {
    lock=$1
    shift
    for package in "$@"; do
        if tail -n +2 "$lock" | cut -f1 | grep -qxF "$package"; then
            return 0
        fi
    done
    return 1
}

steps() {
    if uses "$1" $RSVG_PACKAGES; then echo rsvg; fi
    if uses "$1" $RUST_PACKAGES; then echo rust; fi
    if uses "$1" $JAGS_PACKAGES; then echo jags; fi
    if uses "$1" $BIOFORMATS_PACKAGES; then echo bioformats; fi
}

# Ubuntu mirrors serve mismatched indexes for a few minutes while they sync.
apt_update() {
    attempt=1
    until apt-get update -qq; do
        if [ "$attempt" -ge "$APT_ATTEMPTS" ]; then
            echo "sysreqs: apt-get update failed $attempt times" >&2
            return 1
        fi
        sleep $((attempt * 30))
        attempt=$((attempt + 1))
    done
}

apt_install() {
    if [ "$apt_updated" -eq 0 ]; then
        apt_update
        apt_updated=1
    fi
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$@"
}

install_rsvg() {
    apt_install librsvg2-dev
}

install_rust() {
    apt_install "rustc-${RUST_VERSION}" "cargo-${RUST_VERSION}" xz-utils
    for tool in rustc cargo; do
        ln -sf "/usr/lib/rust-${RUST_VERSION}/bin/${tool}" "/usr/local/bin/${tool}"
    done
    rustc --version
}

install_jags() {
    if pkg-config --atleast-version=5 jags 2>/dev/null; then
        return 0
    fi
    apt_install curl ca-certificates pkg-config liblapack-dev
    work=$(mktemp -d)
    curl -fsSL --retry 5 --retry-all-errors -o "$work/jags.tar.gz" "$JAGS_URL"
    echo "${JAGS_SHA256}  $work/jags.tar.gz" | sha256sum -c -
    tar -xzf "$work/jags.tar.gz" -C "$work"
    (
        cd "$work/JAGS-${JAGS_VERSION}"
        ./configure --prefix=/usr/local --quiet
        make -j"$(nproc)"
        make install
    )
    ldconfig
    rm -rf "$work"
    pkg-config --atleast-version=5 jags
}

install_bioformats() {
    apt_install curl ca-certificates
    cache=$(Rscript -e 'cat(tools::R_user_dir("RBioFormats", which = "cache"))')
    mkdir -p "$cache"
    jar="$cache/bioformats_package_${BIOFORMATS_VERSION}.jar"
    curl -fsSL --retry 5 --retry-all-errors -o "$jar" "$BIOFORMATS_URL"
    echo "${BIOFORMATS_SHA256}  $jar" | sha256sum -c -
}

main() {
    list=0
    if [ "${1:-}" = "--list" ]; then
        list=1
        shift
    fi
    if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
        echo "usage: sysreqs.sh [--list] <lock.tsv>" >&2
        exit 2
    fi
    needed=$(steps "$1")
    if [ "$list" -eq 1 ]; then
        if [ -n "$needed" ]; then echo "$needed"; fi
        return 0
    fi
    if [ -z "$needed" ]; then
        return 0
    fi
    # Base images that ship without apt lists keep shipping without them.
    lists_empty=0
    if [ -z "$(find /var/lib/apt/lists -maxdepth 1 -type f ! -name lock 2>/dev/null)" ]; then
        lists_empty=1
    fi
    for step in $needed; do
        echo "sysreqs: $step"
        "install_$step"
    done
    if [ "$lists_empty" -eq 1 ]; then
        rm -rf /var/lib/apt/lists/*
    fi
}

main "$@"
