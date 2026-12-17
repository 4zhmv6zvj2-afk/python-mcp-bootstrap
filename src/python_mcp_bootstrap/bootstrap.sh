#!/bin/sh
# Thin, Python-free starter for macOS and Linux.
# Vendors byte-for-byte alongside python_mcp_bootstrap.py (via scripts/vendor.py).

set -eu

# Configurable defaults (override via environment or edit at top of file).
APP_NAME="${MCP_BOOTSTRAP_APP:-${APP_NAME:-mcp-app}}"
ENTRYPOINT="${MCP_BOOTSTRAP_ENTRYPOINT:-${ENTRYPOINT:-first_run.py}}"
PIN="${MCP_BOOTSTRAP_PIN:-${PIN:-3.15}}"
REQUIRED="${MCP_BOOTSTRAP_REQUIRED:-${REQUIRED:-3.12}}"
VENV_DIR="${MCP_BOOTSTRAP_VENV_DIR:-${VENV_DIR:-.venv}}"
PYTHON_DIR="${MCP_BOOTSTRAP_PYTHON_DIR:-${PYTHON_DIR:-.uv-python}}"
UV_BIN_DIR="${MCP_BOOTSTRAP_UV_BIN_DIR:-${UV_BIN_DIR:-.uv-bin}}"

# Pinned uv release manifest (kept in sync with core.py and bootstrap.ps1).
UV_VERSION="0.13.7"
UV_MIN_FOR_PIN="0.13.0"
UV_DOWNLOAD_BASE="https://github.com/astral-sh/uv/releases/download"
UV_ARCHIVE_DARWIN_ARM64="uv-aarch64-apple-darwin.tar.gz"
UV_SHA256_DARWIN_ARM64="81b811b57e4624df7ed3aac148e0359100d9962f3d9dce00aec533dc2e086731"
UV_ARCHIVE_DARWIN_X86_64="uv-x86_64-apple-darwin.tar.gz"
UV_SHA256_DARWIN_X86_64="20c47e4c1f630b8abaff8c291fa9b9aa300fef92c4fbff95adf198b55287cda7"
UV_ARCHIVE_LINUX_X86_64="uv-x86_64-unknown-linux-gnu.tar.gz"
UV_SHA256_LINUX_X86_64="c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83"
UV_ARCHIVE_LINUX_AARCH64="uv-aarch64-unknown-linux-gnu.tar.gz"
UV_SHA256_LINUX_AARCH64="71279f8d3c67241e807b9d8db872d1bf541579fb9f08b7d1eb1682196d1e57dc"

UV_INSTALL_TIP="uv is not installed. Install it from the official instructions, then re-run with --install-python: https://docs.astral.sh/uv/getting-started/installation/"
CARD="Set up needs a project-local Python ${PIN} on this computer (one-time download). Your system Python is not changed; a mismatched .venv is moved aside. Continue?"

if [ -n "${MCP_BOOTSTRAP_ROOT:-}" ]; then
    ROOT="$MCP_BOOTSTRAP_ROOT"
else
    case "$0" in */*) _sd="${0%/*}"; [ -n "$_sd" ] || _sd="/" ;; *) _sd="." ;; esac
    ROOT=$(CDPATH='' cd -- "$_sd" && pwd)
fi
TMP_WORKDIR=""
cleanup() { if [ -n "$TMP_WORKDIR" ] && [ -d "$TMP_WORKDIR" ]; then rm -rf -- "$TMP_WORKDIR"; fi; TMP_WORKDIR=""; }
trap cleanup EXIT HUP INT TERM

json_escape() {
    printf '%s' "$1" | awk 'BEGIN{ORS=""}{gsub(/\\/,"\\\\");gsub(/"/,"\\\"");gsub(/\r/,"\\r");gsub(/\t/,"\\t");if(NR>1)printf"\\n";printf"%s",$0}'
}

redact_text() {
    printf '%s' "$1" | awk '
        function wb(s, p) { return (p <= 1 || substr(s, p - 1, 1) !~ /[A-Za-z0-9_-]/) }
        function mpref(line, pat, ppat,    low, out, rest, m, rem, lm, kept) {
            out = ""; rest = line
            while (length(rest) > 0) {
                low = tolower(rest); if (!match(low, pat)) break
                if (!wb(rest, RSTART)) { out = out substr(rest, 1, RSTART); rest = substr(rest, RSTART + 1); continue }
                out = out substr(rest, 1, RSTART - 1)
                m = substr(rest, RSTART, RLENGTH); rem = substr(rest, RSTART + RLENGTH); lm = tolower(m)
                kept = match(lm, ppat) ? substr(m, 1, RLENGTH) : ""
                out = out kept "***"; rest = rem
            }
            return out rest
        }
        function murl(line,    out, rest, m, sl) {
            out = ""; rest = line
            while (length(rest) > 0) {
                if (!match(rest, /[A-Za-z][A-Za-z0-9+.-]*:\/\/[^[:space:]]*@/)) break
                out = out substr(rest, 1, RSTART - 1)
                m = substr(rest, RSTART, RLENGTH); rest = substr(rest, RSTART + RLENGTH)
                sl = index(m, "://") + 2; out = out substr(m, 1, sl) "***@"
            }
            return out rest
        }
        BEGIN {
            ORS = ""; full = ""
            QV = "(\\\\\"(\\\\\\\\\\\\\"|\\\\\\\\|\\\\[^\"\\\\]|[^\"\\\\])*\\\\\"|\"(\\\\.|[^\"\\\\])*\"|'\''(\\\\.|[^'\''\\\\])*'\'')"
            K_AUTH_Q = "(\\\\[\"'\'']|[\"'\''])?((proxy-)?authorization|(set-)?cookie)(\\\\[\"'\'']|[\"'\''])?[[:space:]]*[:=][[:space:]]*"
            P_AUTH_Q = K_AUTH_Q QV
            K_AUTH_L = "(proxy-)?authorization[[:space:]]*:[[:space:]]*((basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[[:space:]]+)?"
            P_AUTH_L = K_AUTH_L "[^\r\n]+"
            K_COOKIE_L = "(set-)?cookie[[:space:]]*:[[:space:]]*"
            P_COOKIE_L = K_COOKIE_L "[^\r\n]+"
            K_BEARER = "bearer[[:space:]]+"
            P_BEARER = K_BEARER "(" QV "|[a-z0-9._~+/=-]{8,})"
        }
        {
            line = murl($0); line = mpref(line, P_AUTH_Q, K_AUTH_Q)
            line = mpref(line, P_AUTH_L, K_AUTH_L); line = mpref(line, P_COOKIE_L, K_COOKIE_L)
            line = mpref(line, P_BEARER, K_BEARER)
            full = (NR > 1 ? full "\n" : "") line
        }
        END { if (length(full) > 2000) full = substr(full, length(full) - 1999); printf "%s", full }
    '
}

emit_consent_report() {
    found_json="null"; [ -z "$2" ] || found_json="\"$(json_escape "$2")\""
    if [ "${3:-false}" = "true" ]; then
        printf '{"ok":false,"installed":false,"app":"%s","reason":"%s","found":%s,"required":">=%s","pin":"%s","override":true}\n' \
            "$(json_escape "$APP_NAME")" "$(json_escape "$1")" "$found_json" "$(json_escape "$REQUIRED")" "$(json_escape "$PIN")"
    else
        printf '{"ok":false,"installed":false,"app":"%s","reason":"%s","found":%s,"required":">=%s","pin":"%s","needs_consent":true,"card":"%s","next": "./bootstrap.sh --install-python"}\n' \
            "$(json_escape "$APP_NAME")" "$(json_escape "$1")" "$found_json" "$(json_escape "$REQUIRED")" "$(json_escape "$PIN")" "$(json_escape "$CARD")"
    fi
}

emit_error_report() {
    detail=$(redact_text "$2")
    extra=""; [ -z "${3:-}" ] || extra=",\"$(json_escape "$3")\":\"$(json_escape "${4:-}")\""
    printf '{"ok":false,"installed":false,"app":"%s","reason":"%s","card":"%s"%s,"detail":"%s"}\n' \
        "$(json_escape "$APP_NAME")" "$(json_escape "$1")" "$(json_escape "$CARD")" "$extra" "$(json_escape "$detail")"
}

emit_flag_missing() {
    printf '{"ok":false,"installed":false,"app":"%s","reason":"python_flag_missing"}\n' "$(json_escape "$APP_NAME")"
}

validate_project_relpath() {
    val="$2"
    [ -n "$val" ] || { emit_error_report "provision_failed" "$1 must not be empty"; exit 5; }
    _norm=$(printf '%s' "$val" | tr '\134' '/')
    case "$_norm" in /*|[A-Za-z]:*) emit_error_report "provision_failed" "$1 must stay inside the project: $val"; exit 5 ;; esac
    case "/$_norm/" in */../*) emit_error_report "provision_failed" "$1 must stay inside the project: $val"; exit 5 ;; esac
}

validate_project_relpath "ENTRYPOINT" "$ENTRYPOINT"
validate_project_relpath "VENV_DIR" "$VENV_DIR"
validate_project_relpath "PYTHON_DIR" "$PYTHON_DIR"
validate_project_relpath "UV_BIN_DIR" "$UV_BIN_DIR"

# Parse final X[.Y[.Z]] version strings; reject pre-releases (rc/a/b/dev).
parse_final_version_var() {
    PARSED_VER=""; raw="$1"
    raw="${raw#"${raw%%[![:space:]]*}"}"; raw="${raw%"${raw##*[![:space:]]}"}"
    case "$raw" in [Pp][Yy][Tt][Hh][Oo][Nn]*) raw="${raw#??????}"; raw="${raw#"${raw%%[![:space:]]*}"}" ;; esac
    [ -n "$raw" ] || return 1
    _rest="$raw"; _major="${_rest%%[!0-9]*}"; [ -n "$_major" ] || return 1
    _rest="${_rest#"$_major"}"; _minor="0"; _patch="0"
    case "$_rest" in
        .[0-9]*)
            _rest="${_rest#.}"; _minor="${_rest%%[!0-9]*}"; _rest="${_rest#"$_minor"}"
            case "$_rest" in .[0-9]*) _rest="${_rest#.}"; _patch="${_rest%%[!0-9]*}"; _rest="${_rest#"$_patch"}" ;; esac
            ;;
    esac
    case "$_rest" in ""|+*|.post*) ;; *) return 1 ;; esac
    PARSED_VER="$_major.$_minor.$_patch"
}

ver_ge() {
    v1="$1"; v2="$2"; old_ifs="$IFS"; IFS='.'; set -f
    # shellcheck disable=SC2086
    set -- $v1; a1="${1:-0}"; a2="${2:-0}"; a3="${3:-0}"
    # shellcheck disable=SC2086
    set -- $v2; b1="${1:-0}"; b2="${2:-0}"; b3="${3:-0}"
    set +f; IFS="$old_ifs"
    [ "$a1" -gt "$b1" ] && return 0; [ "$a1" -lt "$b1" ] && return 1
    [ "$a2" -gt "$b2" ] && return 0; [ "$a2" -lt "$b2" ] && return 1
    [ "$a3" -ge "$b3" ]
}

if parse_final_version_var "$REQUIRED"; then REQUIRED_NORM="$PARSED_VER"; else REQUIRED_NORM="3.12.0"; fi
if parse_final_version_var "$UV_MIN_FOR_PIN"; then UV_MIN_NORM="$PARSED_VER"; else UV_MIN_NORM="0.13.0"; fi

probe_python_version_var() {
    PROBED_PY_VER=""
    [ -f "$1" ] && [ -x "$1" ] || return 1
    raw=$("$1" -c 'import sys; print(sys.version.split()[0])' 2>/dev/null || true)
    [ -n "$raw" ] && parse_final_version_var "$raw" && PROBED_PY_VER="$PARSED_VER"
}

probe_uv_version_var() {
    PROBED_UV_VER=""
    [ -f "$1" ] && [ -x "$1" ] || return 1
    raw=$("$1" --version 2>/dev/null || true)
    PROBED_UV_VER=$(printf '%s' "$raw" | sed -n 's/.*\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)
    [ -n "$PROBED_UV_VER" ]
}

# Scan CLI flags without mutating "$@" so all flags forward cleanly.
INSTALL_PYTHON=0; PYTHON_OVERRIDE=""; EXPECT_PYTHON_VAL=0; STOP_FLAGS=0
for arg in "$@"; do
    if [ "$EXPECT_PYTHON_VAL" -eq 1 ]; then
        case "$arg" in ""|-*) emit_flag_missing; exit 2 ;; esac
        PYTHON_OVERRIDE="$arg"; EXPECT_PYTHON_VAL=0; continue
    fi
    [ "$STOP_FLAGS" -eq 0 ] || continue
    case "$arg" in
        --) STOP_FLAGS=1 ;;
        --install-python) INSTALL_PYTHON=1 ;;
        --python) EXPECT_PYTHON_VAL=1 ;;
        --python=*) val="${arg#--python=}"; case "$val" in ""|-*) emit_flag_missing; exit 2 ;; esac; PYTHON_OVERRIDE="$val" ;;
    esac
done
if [ "$EXPECT_PYTHON_VAL" -eq 1 ]; then emit_flag_missing; exit 2; fi

handoff_python() {
    py_exe="$1"; shift
    cleanup
    cd "$ROOT"
    export MCP_BOOTSTRAP_STARTER="sh"
    if [ -n "${GOOD_UV:-}" ]; then export MCP_BOOTSTRAP_UV="$GOOD_UV"; fi
    exec "$py_exe" "$ROOT/$ENTRYPOINT" "$@"
}

GOOD_UV=""
if [ -n "$PYTHON_OVERRIDE" ]; then
    if probe_python_version_var "$PYTHON_OVERRIDE"; then
        if ver_ge "$PROBED_PY_VER" "$REQUIRED_NORM"; then handoff_python "$PYTHON_OVERRIDE" "$@"; fi
        emit_consent_report "python_too_old" "$PROBED_PY_VER" "true"; exit 3
    fi
    emit_consent_report "python_too_old" "" "true"; exit 3
fi

# 1. Warm .venv fast path (>= REQUIRED).
FOUND_PYTHON_VER=""; VENV_WARM=0; VENV_PY="$ROOT/$VENV_DIR/bin/python"
if probe_python_version_var "$VENV_PY"; then
    if ver_ge "$PROBED_PY_VER" "$REQUIRED_NORM"; then
        [ "$INSTALL_PYTHON" -eq 1 ] || handoff_python "$VENV_PY" "$@"
        VENV_WARM=1
    else
        FOUND_PYTHON_VER="$PROBED_PY_VER"
    fi
fi

# 2. Cold path without consent: emit consent card with zero downloads.
if [ "$VENV_WARM" -eq 0 ] && [ "$INSTALL_PYTHON" -eq 0 ]; then
    if [ -n "$FOUND_PYTHON_VER" ]; then emit_consent_report "python_too_old" "$FOUND_PYTHON_VER" "false"
    else emit_consent_report "python_missing" "" "false"; fi
    exit 3
fi

# 3. Consent given (or warm .venv repair): find uv >= UV_MIN_FOR_PIN or provision pinned uv.
_NL='
'
SEEN_UV_DIRS=":"; SEEN_UVS="$_NL"
check_uv_candidate() {
    cand="$1"; [ -z "$GOOD_UV" ] || return 0
    case "$SEEN_UVS" in *"${_NL}${cand}${_NL}"*) return 0 ;; esac
    SEEN_UVS="${SEEN_UVS}${cand}${_NL}"
    if probe_uv_version_var "$cand" && ver_ge "$PROBED_UV_VER" "$UV_MIN_NORM"; then GOOD_UV="$cand"; fi
}
check_uv_candidate "$ROOT/$UV_BIN_DIR/uv"
if [ -z "$GOOD_UV" ] && [ -n "${PATH:-}" ]; then
    old_ifs="$IFS"; IFS=':'; set -f
    for dir in $PATH; do
        [ -n "$dir" ] || dir="."
        case "$dir" in ?*/) dir="${dir%/}" ;; esac
        case "$SEEN_UV_DIRS" in *":$dir:"*) continue ;; esac
        SEEN_UV_DIRS="${SEEN_UV_DIRS}${dir}:"
        [ -d "$dir" ] || continue
        check_uv_candidate "$dir/uv"; [ -z "$GOOD_UV" ] || break
    done
    set +f; IFS="$old_ifs"
fi
if [ -z "$GOOD_UV" ] && [ -n "${HOME:-}" ]; then
    check_uv_candidate "$HOME/.local/bin/uv"; check_uv_candidate "$HOME/.cargo/bin/uv"
fi

download_file() {
    if command -v curl >/dev/null 2>&1; then curl -fsSL --proto '=https' --tlsv1.2 --retry 2 -o "$2" "$1"; return $?; fi
    if command -v wget >/dev/null 2>&1; then wget -q -O "$2" "$1"; return $?; fi
    return 127
}

compute_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print tolower($1)}'; return 0; fi
    if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | awk '{print tolower($1)}'; return 0; fi
    if command -v openssl >/dev/null 2>&1; then openssl dgst -sha256 "$1" | awk '{print tolower($NF)}'; return 0; fi
    return 1
}

is_linux_glibc() {
    if command -v getconf >/dev/null 2>&1; then
        case "$(getconf GNU_LIBC_VERSION 2>/dev/null || true)" in *glibc*|*GLIBC*) return 0 ;; esac
    fi
    if command -v ldd >/dev/null 2>&1; then
        case "$(ldd --version 2>&1 || true)" in *musl*) return 1 ;; *"GNU libc"*|*GLIBC*|*glibc*) return 0 ;; esac
    fi
    for _m in /lib/ld-musl-*.so.1; do [ -e "$_m" ] && return 1; done
    return 0
}

resolve_uv_archive() {
    case "$UNAME_S:$UNAME_M" in
        Darwin:arm64|Darwin:aarch64) UV_ARCHIVE="$UV_ARCHIVE_DARWIN_ARM64"; UV_EXPECTED_SHA256="$UV_SHA256_DARWIN_ARM64" ;;
        Darwin:x86_64|Darwin:amd64) UV_ARCHIVE="$UV_ARCHIVE_DARWIN_X86_64"; UV_EXPECTED_SHA256="$UV_SHA256_DARWIN_X86_64" ;;
        Linux:x86_64|Linux:amd64) is_linux_glibc || return 1; UV_ARCHIVE="$UV_ARCHIVE_LINUX_X86_64"; UV_EXPECTED_SHA256="$UV_SHA256_LINUX_X86_64" ;;
        Linux:aarch64|Linux:arm64) is_linux_glibc || return 1; UV_ARCHIVE="$UV_ARCHIVE_LINUX_AARCH64"; UV_EXPECTED_SHA256="$UV_SHA256_LINUX_AARCH64" ;;
        *) return 1 ;;
    esac
}

if [ -z "$GOOD_UV" ]; then
    case "${MCP_BOOTSTRAP_NO_UV_DOWNLOAD:-}" in
        1|true|TRUE|yes|YES)
            [ "$VENV_WARM" -eq 1 ] && handoff_python "$VENV_PY" "$@"
            emit_error_report "needs_uv" "uv is not installed and automatic download is disabled" "tip" "$UV_INSTALL_TIP"; exit 4 ;;
    esac
    UNAME_S=$(uname -s 2>/dev/null || printf ''); UNAME_M=$(uname -m 2>/dev/null || printf '')
    if ! resolve_uv_archive; then
        [ "$VENV_WARM" -eq 1 ] && handoff_python "$VENV_PY" "$@"
        case "$UNAME_S:$UNAME_M" in
            Linux:x86_64|Linux:amd64|Linux:aarch64|Linux:arm64)
                emit_error_report "needs_uv" "uv is not installed and automatic download requires glibc on Linux" "tip" "$UV_INSTALL_TIP"; exit 4 ;;
        esac
        emit_error_report "needs_uv" "unsupported OS/architecture for pinned uv download: ${UNAME_S}/${UNAME_M}" "tip" "$UV_INSTALL_TIP"; exit 4
    fi

    TMP_WORKDIR=$(mktemp -d "${TMPDIR:-/tmp}/pmb-uv.XXXXXX")
    ARCHIVE_PATH="$TMP_WORKDIR/$UV_ARCHIVE"; ARCHIVE_URL="$UV_DOWNLOAD_BASE/$UV_VERSION/$UV_ARCHIVE"
    if ! download_file "$ARCHIVE_URL" "$ARCHIVE_PATH"; then
        [ "$VENV_WARM" -eq 1 ] && handoff_python "$VENV_PY" "$@"
        emit_error_report "provision_failed" "failed to download uv archive from $ARCHIVE_URL"; exit 5
    fi

    ACTUAL_SHA256=$(compute_sha256 "$ARCHIVE_PATH" || true)
    [ -n "$ACTUAL_SHA256" ] || { emit_error_report "provision_failed" "no SHA-256 verification tool available (sha256sum, shasum, or openssl)"; exit 5; }
    [ "$ACTUAL_SHA256" = "$UV_EXPECTED_SHA256" ] || { emit_error_report "provision_failed" "SHA-256 mismatch for $UV_ARCHIVE: expected $UV_EXPECTED_SHA256, got $ACTUAL_SHA256"; exit 5; }

    tar -tzf "$ARCHIVE_PATH" > "$TMP_WORKDIR/members.txt" 2>/dev/null || { emit_error_report "provision_failed" "failed to inspect downloaded uv archive"; exit 5; }
    while IFS= read -r member; do
        case "$member" in /*|*../*|*/..|..) emit_error_report "provision_failed" "unsafe path in uv archive: $member"; exit 5 ;; esac
    done < "$TMP_WORKDIR/members.txt"

    tar -tvzf "$ARCHIVE_PATH" > "$TMP_WORKDIR/entries.txt" 2>/dev/null || { emit_error_report "provision_failed" "failed to inspect downloaded uv archive entries"; exit 5; }
    while IFS= read -r entry; do
        [ -n "$entry" ] || continue
        case "$entry" in -*|d*) ;; *) emit_error_report "provision_failed" "unsafe non-regular entry in uv archive: $entry"; exit 5 ;; esac
    done < "$TMP_WORKDIR/entries.txt"

    EXTRACT_DIR="$TMP_WORKDIR/extract"; mkdir -p "$EXTRACT_DIR"
    tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_DIR" || { emit_error_report "provision_failed" "failed to extract uv archive"; exit 5; }
    [ -z "$(find "$EXTRACT_DIR" -type l | head -n 1 || true)" ] || { emit_error_report "provision_failed" "unsafe symlink extracted from uv archive"; exit 5; }

    uv_count=$(find "$EXTRACT_DIR" -type f -name uv | wc -l | tr -d ' ')
    [ "$uv_count" = "1" ] || { emit_error_report "provision_failed" "expected single uv binary in extracted archive, found $uv_count"; exit 5; }
    EXTRACTED_UV=$(find "$EXTRACT_DIR" -type f -name uv | head -n 1 || true)
    [ -n "$EXTRACTED_UV" ] && [ -f "$EXTRACTED_UV" ] && [ ! -L "$EXTRACTED_UV" ] || { emit_error_report "provision_failed" "uv binary missing from extracted archive"; exit 5; }
    if ! probe_uv_version_var "$EXTRACTED_UV"; then
        [ "$VENV_WARM" -eq 1 ] && handoff_python "$VENV_PY" "$@"
        emit_error_report "provision_failed" "extracted uv binary failed version probe"; exit 5
    fi

    mkdir -p "$ROOT/$UV_BIN_DIR"; TMP_UV_BIN="$ROOT/$UV_BIN_DIR/.uv.$$.tmp"
    cp "$EXTRACTED_UV" "$TMP_UV_BIN"; chmod 0755 "$TMP_UV_BIN"; mv -f "$TMP_UV_BIN" "$ROOT/$UV_BIN_DIR/uv"
    GOOD_UV="$ROOT/$UV_BIN_DIR/uv"; cleanup
fi

[ "$VENV_WARM" -eq 0 ] || handoff_python "$VENV_PY" "$@"

export UV_PYTHON_INSTALL_DIR="$ROOT/$PYTHON_DIR" UV_PYTHON_DOWNLOADS="automatic" UV_PYTHON_PREFERENCE="only-managed" UV_NO_PROGRESS="1"
if ! install_err=$("$GOOD_UV" python install "$PIN" 2>&1 >/dev/null); then
    emit_error_report "provision_failed" "uv python install $PIN failed: $install_err"; exit 5
fi

cleanup
cd "$ROOT"
export MCP_BOOTSTRAP_STARTER="sh"
export MCP_BOOTSTRAP_UV="$GOOD_UV"
exec "$GOOD_UV" run --no-project --python "$PIN" "$ROOT/$ENTRYPOINT" "$@"
