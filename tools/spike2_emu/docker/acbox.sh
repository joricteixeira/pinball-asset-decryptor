#!/bin/bash
# acbox.sh - the `docker` commands padbox.sh uses, answered by Apple's own
# `container` tool (github.com/apple/container: Apple silicon, macOS 26+).
#
#   PAD_MAC_ENGINE=container bash padbox.sh watch.sh 30
#
# padbox.sh puts this in front of PATH as `docker` when PAD_MAC_ENGINE is
# `container` (the app sets it: emulate_core.mac_engine()), so padbox.sh stays
# the ONE script that knows how a Mac runs the rig, on either engine. This
# file knows only how to say each of its docker commands to `container`.
#
# WHY NOT DOCKER/COLIMA: `container` is one Homebrew package with no separate
# VM download and no Docker Desktop account, and every container is its own
# small VM with its own kernel.
#
# WHAT IS DIFFERENT, and what this does about it:
#
#   1. EVERY CONTAINER IS ITS OWN VM. Docker has one Linux VM for every
#      container, so padbox.sh registers the 32-bit ARM handler (binfmt.sh)
#      once, in a throwaway box, and every later box sees it. Here a
#      throwaway box registers it in a VM that is gone a second later. So
#      `run` registers it inside the box itself, first thing, every time
#      (padbox.sh skips its own binfmt step on this engine).
#   2. No --device, --security-opt or --privileged. /dev/fuse exists in every
#      box's kernel and no seccomp profile is shared, so --device and
#      --security-opt are dropped; --privileged becomes --cap-add ALL.
#      /dev/fuse comes up root-only (crw-------), and Docker's --device is
#      what made it usable by `pad`, so `run` opens it up (chmod 666).
#   3. A fresh named volume is root's. Docker seeds a new volume from the
#      image's own folder, which is pad's; `container` does not. So `run`
#      gives a volume's top folder to pad while it is still root's.
#   4. Docker's default memory is the VM's; `container` gives a box 1 GiB,
#      which the game does not boot in. A run with no --cpus / --memory gets
#      half this Mac's cores (2 to 8) and a quarter of its memory (2 to 8 GiB).
#      PAD_BOX_CPUS / PAD_BOX_MEMORY override.
#
# Because of 1-3 every box starts as root and drops to the user the caller
# asked for (-u), or the image's own (pad), with runuser -p, which keeps
# HOME=/pad/home. Xvfb and the game's renderer must share one uid for MIT-SHM;
# a black game window is what a mismatch looks like.
set -u

C=${PAD_CONTAINER:-container}
die() { echo "[abox] $*" >&2; exit 1; }

# docker images REPO --format '{{.Repository}}:{{.Tag}}' - the only form
# padbox.sh asks for, so the only one answered
images() {
    local repo=${1:-}
    "$C" image list 2>/dev/null |
        awk -v r="$repo" 'NR>1 && (r=="" || $1==r) {print $1":"$2}'
}

# The image's Entrypoint / Cmd / User, for the arch this Mac runs. plutil
# reads JSON, and keeps python3 out of it (on a Mac without the developer
# tools, `python3` is Apple's install dialog, not a Python).
img_json=""
img_load() {
    [ -n "$img_json" ] && return 0
    img_json=$(mktemp "${TMPDIR:-/tmp}/abox-img.XXXXXX") || return 1
    "$C" image inspect "$1" > "$img_json" 2>/dev/null || return 1
}
img_variant() {
    local n i a
    n=$(plutil -extract 0.variants raw -o - "$img_json" 2>/dev/null) || n=0
    for ((i = 0; i < n; i++)); do
        a=$(plutil -extract "0.variants.$i.config.architecture" raw -o - "$img_json" 2>/dev/null)
        [ "$a" = arm64 ] && { echo "$i"; return; }
    done
    echo 0
}
# img_list KEY: an array value, one element per line
img_list() {
    local v n i
    v=$(img_variant)
    n=$(plutil -extract "0.variants.$v.config.config.$1" raw -o - "$img_json" 2>/dev/null) || return 0
    for ((i = 0; i < n; i++)); do
        plutil -extract "0.variants.$v.config.config.$1.$i" raw -o - "$img_json"
    done
}
img_user() {
    plutil -extract "0.variants.$(img_variant).config.config.User" raw -o - "$img_json" 2>/dev/null
}

# Runs as root at the start of every box, then becomes the command.
# $1 is the user to drop to; the rest is the command.
PRELUDE='
u=$1; shift
for b in /pad/rig/docker/binfmt.sh /pad/app/tools/spike2_emu/docker/binfmt.sh; do
    [ -f "$b" ] || continue
    r=$(PAD_RIG=${b%/docker/binfmt.sh} bash "$b" 2>&1 | tail -n 1)
    case "$r" in "binfmt: present"*|"binfmt: registered"*|"binfmt: enabled"*) ;;
        *) echo "[abox] 32-bit ARM handler: $r" >&2 ;; esac
    break
done
chmod 666 /dev/fuse 2>/dev/null
for d in /pad/home /pad/rootfs; do
    [ -d "$d" ] && [ "$(stat -c %u "$d")" = 0 ] && id pad >/dev/null 2>&1 &&
        chown pad:pad "$d"
done
case "$u" in ""|0|root) exec "$@" ;; esac
exec runuser -p -u "$u" -- "$@"
'

run() {
    local args=() user="" entry=() have_entry=0 have_cpu=0 have_mem=0 image=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --device|--security-opt) shift ;;
            --device=*|--security-opt=*) ;;
            --privileged) args+=(--cap-add ALL) ;;
            -u|--user) user=$2; shift ;;
            --user=*) user=${1#*=} ;;
            --entrypoint) have_entry=1; entry=("$2"); shift ;;
            --entrypoint=*) have_entry=1; entry=("${1#*=}") ;;
            -c|--cpus) have_cpu=1; args+=("$1" "$2"); shift ;;
            -m|--memory) have_mem=1; args+=("$1" "$2"); shift ;;
            --rm|--init|-i|-t|-it|-ti|-d|--detach|--interactive|--tty|--read-only)
                args+=("$1") ;;
            --*=*) args+=("$1") ;;
            -*) args+=("$1" "$2"); shift ;;
            *) image=$1; shift; break ;;
        esac
        shift
    done
    [ -n "$image" ] || die "run: no image named"
    img_load "$image" || die "no image $image"
    if [ "$have_entry" = 0 ]; then
        while IFS= read -r l; do entry+=("$l"); done < <(img_list Entrypoint)
    fi
    local cmd=("$@")
    if [ $# -eq 0 ]; then
        while IFS= read -r l; do cmd+=("$l"); done < <(img_list Cmd)
    fi
    [ -n "$user" ] || user=$(img_user)
    rm -f "$img_json"
    if [ "$have_cpu" = 0 ]; then
        local n; n=$(sysctl -n hw.ncpu 2>/dev/null || echo 4)
        n=$(( n / 2 )); [ "$n" -lt 2 ] && n=2; [ "$n" -gt 8 ] && n=8
        args+=(--cpus "${PAD_BOX_CPUS:-$n}")
    fi
    if [ "$have_mem" = 0 ]; then
        local mb; mb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 8589934592) / 1048576 / 4 ))
        [ "$mb" -lt 2048 ] && mb=2048; [ "$mb" -gt 8192 ] && mb=8192
        args+=(--memory "${PAD_BOX_MEMORY:-${mb}M}")
    fi
    # SYS_ADMIN on every box: the prelude mounts the binfmt table, and the
    # box is a VM of its own, so this reaches nothing of the Mac's
    exec "$C" run "${args[@]}" --cap-add CAP_SYS_ADMIN -u 0 --entrypoint /bin/bash \
        "$image" -c "$PRELUDE" prelude "$user" \
        ${entry[@]+"${entry[@]}"} ${cmd[@]+"${cmd[@]}"}
}

sub=${1:-}; shift || true
case "$sub" in
    info|version) exec "$C" system status ;;
    ps)  exec "$C" list -q ;;
    exec) exec "$C" exec "$@" ;;
    run) run "$@" ;;
    stop) exec "$C" stop "$@" ;;
    rm) [ "${1:-}" = -f ] && shift; exec "$C" delete --force "$@" ;;
    images) images "${1:-}" ;;
    rmi) exec "$C" image delete "$@" ;;
    pull) exec "$C" image pull "$@" ;;
    tag) exec "$C" image tag "$@" ;;
    build) exec "$C" build --progress plain "$@" ;;
    image)
        s=${1:-}; shift || true
        case "$s" in
            inspect) exec "$C" image inspect "$@" ;;
            *) exec "$C" image "$s" "$@" ;;
        esac ;;
    volume)
        s=${1:-}; shift || true
        case "$s" in
            # docker's create is a no-op on a volume that is there
            create) "$C" volume list -q 2>/dev/null | grep -qx "$1" && exit 0
                    exec "$C" volume create "$1" ;;
            rm) exec "$C" volume delete "$@" ;;
            *) exec "$C" volume "$s" "$@" ;;
        esac ;;
    *) die "docker $sub has no Apple container equivalent here" ;;
esac
