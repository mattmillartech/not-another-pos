#!/bin/sh
# Install RPM packages on Fedora (DNF5) with progress-aware transfer bounds,
# mirror failover, explicit failure classification, and at most one bounded
# retry on classified transient download/mirror failures.
#
#   install-rpm.sh [dnf-install-args...]
set -eu

if [ "$#" -eq 0 ]; then
    echo "[install-rpm] usage: install-rpm.sh [dnf-install-args...]" >&2
    exit 2
fi

dnf_bin=${NAPOS_DNF_BIN:-dnf}
download_timeout=${NAPOS_DNF_DOWNLOAD_TIMEOUT:-180}

case "$download_timeout" in
    '' | *[!0-9]* | 0)
        echo "[install-rpm] invalid NAPOS_DNF_DOWNLOAD_TIMEOUT: $download_timeout" >&2
        exit 2
        ;;
esac

# Verified against Fedora 45 dnf5 5.4.6.0 / libdnf5 5.4.6.0 (--dump-repo-config=fedora):
# - timeout=15: 15s connect and low-speed window (down from 30s default)
# - minrate=16384: abort mirrors trickling below 16 KiB/s for 15s (up from 1000 B/s)
# - retries=4: bound per-target mirror retries (down from 10)
# - max_downloads_per_mirror=1: prevent parallel slots piling onto one degraded mirror
# - fastestmirror=1: avoid fixed metalink ordering pinning a degraded top mirror
# - ip_resolve=4: avoid dual-stack/IPv6 connect stalls on CI runners
dnf_timeout=15
dnf_minrate=16384
dnf_retries=4
dnf_max_per_mirror=1
max_download_attempts=2

log_file=$(mktemp)
trap 'rm -f "$log_file"' EXIT

classify_download_failure() {
    rc=$1
    file=$2

    # Never retry integrity, OpenPGP signature, or package/depsolve errors.
    if grep -Eiq \
        'gpg check failed|openpgp check|public key for .* is not installed|signature verification|bad signature|checksum mismatch|digest mismatch|sha256.*mismatch|does not match intended download|verification failed|verify failed' \
        "$file"; then
        printf '%s\n' "checksum-or-signature"
        return 0
    fi

    if grep -Eiq \
        'no match for argument|unable to find a match|nothing provides|conflicting requests|cannot install the best|problem:|failed to resolve the transaction|can not load rpm file|cannot open .*\.rpm|is not a valid rpm' \
        "$file"; then
        printf '%s\n' "package-or-dependency"
        return 0
    fi

    if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ] || [ "$rc" -eq 143 ]; then
        printf '%s\n' "transient-download-stall"
        return 0
    fi

    if grep -Eiq \
        'status code: 5[0-9][0-9]|http[^0-9]*50[0-9]|curl error|librepo error|cannot download|failed to download|timeout was reached|operation too slow|connection timed out|connection reset|could not resolve host|empty reply from server|no more mirrors to try|ssl connect error|recv failure|send failure|error downloading packages' \
        "$file"; then
        printf '%s\n' "transient-download"
        return 0
    fi

    printf '%s\n' "unclassified-download-error"
}

classify_install_failure() {
    file=$1

    if grep -Eiq \
        'gpg check failed|openpgp check|public key for .* is not installed|signature verification|bad signature|checksum mismatch|digest mismatch|sha256.*mismatch|verification failed|verify failed' \
        "$file"; then
        printf '%s\n' "checksum-or-signature"
        return 0
    fi

    printf '%s\n' "install-transaction"
}

# Phase 1: progress-aware download-only fetch (no RPM DB mutation).
attempt=1
while [ "$attempt" -le "$max_download_attempts" ]; do
    : >"$log_file"
    if [ "$attempt" -eq 1 ]; then
        parallel=3
        printf '[install-rpm] phase=download attempt=%s/%s max_parallel_downloads=%s timeout=%ss minrate=%sB/s retries=%s max_downloads_per_mirror=%s wall_timeout=%ss\n' \
            "$attempt" "$max_download_attempts" "$parallel" "$dnf_timeout" "$dnf_minrate" "$dnf_retries" "$dnf_max_per_mirror" "$download_timeout" >&2
        set +e
        timeout --kill-after=15 "$download_timeout" \
            "$dnf_bin" install -y --downloadonly \
            "--setopt=timeout=$dnf_timeout" \
            "--setopt=minrate=$dnf_minrate" \
            "--setopt=retries=$dnf_retries" \
            "--setopt=max_downloads_per_mirror=$dnf_max_per_mirror" \
            "--setopt=max_parallel_downloads=$parallel" \
            --setopt=fastestmirror=1 \
            --setopt=ip_resolve=4 \
            "$@" >"$log_file" 2>&1
        rc=$?
        set -e
    else
        # Single bounded retry: refresh mirror metadata (already-downloaded RPMs stay
        # cached) and serialize transfers to avoid parallel libcurl/librepo stalls.
        parallel=1
        printf '[install-rpm] phase=download attempt=%s/%s mode=refresh max_parallel_downloads=%s timeout=%ss minrate=%sB/s retries=%s max_downloads_per_mirror=%s wall_timeout=%ss\n' \
            "$attempt" "$max_download_attempts" "$parallel" "$dnf_timeout" "$dnf_minrate" "$dnf_retries" "$dnf_max_per_mirror" "$download_timeout" >&2
        set +e
        timeout --kill-after=15 "$download_timeout" \
            "$dnf_bin" install -y --downloadonly --refresh \
            "--setopt=timeout=$dnf_timeout" \
            "--setopt=minrate=$dnf_minrate" \
            "--setopt=retries=$dnf_retries" \
            "--setopt=max_downloads_per_mirror=$dnf_max_per_mirror" \
            "--setopt=max_parallel_downloads=$parallel" \
            --setopt=fastestmirror=1 \
            --setopt=ip_resolve=4 \
            "$@" >"$log_file" 2>&1
        rc=$?
        set -e
    fi

    cat "$log_file"

    if [ "$rc" -eq 0 ]; then
        break
    fi

    classification=$(classify_download_failure "$rc" "$log_file")
    case "$classification" in
        transient-download | transient-download-stall)
            if [ "$attempt" -lt "$max_download_attempts" ]; then
                printf '[install-rpm] phase=download attempt=%s/%s classification=%s exit_code=%s; retrying once with --refresh and max_parallel_downloads=1\n' \
                    "$attempt" "$max_download_attempts" "$classification" "$rc" >&2
                attempt=$((attempt + 1))
                continue
            fi
            printf '[install-rpm] phase=download attempt=%s/%s classification=%s exit_code=%s; aborting (no further retries)\n' \
                "$attempt" "$max_download_attempts" "$classification" "$rc" >&2
            exit "$rc"
            ;;
        *)
            printf '[install-rpm] phase=download attempt=%s/%s classification=%s exit_code=%s; not retrying non-transient failure\n' \
                "$attempt" "$max_download_attempts" "$classification" "$rc" >&2
            exit "$rc"
            ;;
    esac
done

# Phase 2: install purely from local cache (preserves RPM/OpenPGP checks, never retried).
printf '[install-rpm] phase=install mode=cacheonly\n' >&2
: >"$log_file"
set +e
"$dnf_bin" install -y --cacheonly "$@" >"$log_file" 2>&1
rc=$?
set -e
cat "$log_file"

if [ "$rc" -ne 0 ]; then
    classification=$(classify_install_failure "$log_file")
    printf '[install-rpm] phase=install classification=%s exit_code=%s\n' "$classification" "$rc" >&2
    exit "$rc"
fi

printf '[install-rpm] status=ok\n' >&2
