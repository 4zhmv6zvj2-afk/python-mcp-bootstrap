#!/bin/sh
# Thin, Python-free bootstrap starter for macOS and Linux.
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
    case "$0" in
        */*)
            _script_dir="${0%/*}"
            [ -n "$_script_dir" ] || _script_dir="/"
            ;;
        *)
            _script_dir="."
            ;;
    esac
    ROOT=$(CDPATH='' cd -- "$_script_dir" && pwd)
fi
TMP_WORKDIR=""

cleanup() {
    if [ -n "$TMP_WORKDIR" ] && [ -d "$TMP_WORKDIR" ]; then
        rm -rf -- "$TMP_WORKDIR"
    fi
}
trap cleanup EXIT HUP INT TERM

json_escape() {
    printf '%s' "$1" | awk '
        BEGIN { ORS = "" }
        {
            gsub(/\\/, "\\\\")
            gsub(/"/, "\\\"")
            gsub(/\r/, "\\r")
            gsub(/\t/, "\\t")
            if (NR > 1) printf "\\n"
            printf "%s", $0
        }
    '
}

emit_consent_report() {
    reason="$1"
    found_val="$2"
    override_val="${3:-false}"
    if [ -n "$found_val" ]; then
        found_json="\"$(json_escape "$found_val")\""
    else
        found_json="null"
    fi
    if [ "$override_val" = "true" ]; then
        printf '{\n  "ok": false,\n  "installed": false,\n  "app": "%s",\n  "reason": "%s",\n  "found": %s,\n  "required": ">=%s",\n  "pin": "%s",\n  "override": true\n}\n' \
            "$(json_escape "$APP_NAME")" \
            "$(json_escape "$reason")" \
            "$found_json" \
            "$(json_escape "$REQUIRED")" \
            "$(json_escape "$PIN")"
    else
        printf '{\n  "ok": false,\n  "installed": false,\n  "app": "%s",\n  "reason": "%s",\n  "found": %s,\n  "required": ">=%s",\n  "pin": "%s",\n  "needs_consent": true,\n  "card": "%s",\n  "next": "./bootstrap.sh --install-python"\n}\n' \
            "$(json_escape "$APP_NAME")" \
            "$(json_escape "$reason")" \
            "$found_json" \
            "$(json_escape "$REQUIRED")" \
            "$(json_escape "$PIN")" \
            "$(json_escape "$CARD")"
    fi
}

redact_text() {
    printf '%s' "$1" | awk '
        function has_word_boundary(str, pos, ch) {
            if (pos <= 1) return 1
            ch = substr(str, pos - 1, 1)
            return (ch !~ /[A-Za-z0-9_-]/)
        }
        function mask_with_prefix(line, pat, prefix_pat, check_boundary,    low, out, rest, matched, kept, rem, adv) {
            out = ""
            rest = line
            while (length(rest) > 0) {
                low = tolower(rest)
                if (!match(low, pat)) break
                if (check_boundary && !has_word_boundary(rest, RSTART)) {
                    adv = RSTART
                    out = out substr(rest, 1, adv)
                    rest = substr(rest, adv + 1)
                    continue
                }
                out = out substr(rest, 1, RSTART - 1)
                matched = substr(rest, RSTART, RLENGTH)
                rem = substr(rest, RSTART + RLENGTH)
                low_m = tolower(matched)
                if (match(low_m, prefix_pat)) {
                    kept = substr(matched, 1, RLENGTH)
                } else {
                    kept = ""
                }
                out = out kept "***"
                rest = rem
            }
            return out rest
        }
        function mask_urls(line,    out, rest, matched, scheme_len) {
            out = ""
            rest = line
            while (length(rest) > 0) {
                if (!match(rest, /[A-Za-z][A-Za-z0-9+.-]*:\/\/[^[:space:]]*@/)) break
                out = out substr(rest, 1, RSTART - 1)
                matched = substr(rest, RSTART, RLENGTH)
                rest = substr(rest, RSTART + RLENGTH)
                scheme_len = index(matched, "://") + 2
                out = out substr(matched, 1, scheme_len) "***@"
            }
            return out rest
        }
        BEGIN {
            ORS = ""
            QV = "(\\\\\"(\\\\\\\\\\\\\"|\\\\\\\\|\\\\[^\"\\\\]|[^\"\\\\])*\\\\\"|\"(\\\\.|[^\"\\\\])*\"|'\''(\\\\.|[^'\''\\\\])*'\'')"
            STEM = "(tokens?|api[_-]?keys?|passwords?|passwd|secrets?|private[_-]?keys?|access[_-]?keys?)"
            SV = "(" QV "|\\[[^\\]]*\\]|[^[:space:]]+)"

            P_AUTH_Q = "(\\\\[\"'\'']|[\"'\''])?((proxy-)?authorization|(set-)?cookie)(\\\\[\"'\'']|[\"'\''])?[[:space:]]*[:=][[:space:]]*" QV
            K_AUTH_Q = "(\\\\[\"'\'']|[\"'\''])?((proxy-)?authorization|(set-)?cookie)(\\\\[\"'\'']|[\"'\''])?[[:space:]]*[:=][[:space:]]*"

            P_AUTH_L = "(proxy-)?authorization[[:space:]]*:[[:space:]]*((basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[[:space:]]+)?[^\r\n]+"
            K_AUTH_L = "(proxy-)?authorization[[:space:]]*:[[:space:]]*((basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[[:space:]]+)?"

            P_COOKIE_L = "(set-)?cookie[[:space:]]*:[[:space:]]*[^\r\n]+"
            K_COOKIE_L = "(set-)?cookie[[:space:]]*:[[:space:]]*"

            P_BEARER = "bearer[[:space:]]+(" QV "|[a-z0-9._~+/=-]{8,})"
            K_BEARER = "bearer[[:space:]]+"

            P_FIELD = "(\\\\[\"'\'']|[\"'\''])?[a-z0-9_-]*" STEM "[a-z0-9_-]*(\\\\[\"'\'']|[\"'\''])?[[:space:]]*[=:][[:space:]]*" SV
            K_FIELD = "(\\\\[\"'\'']|[\"'\''])?[a-z0-9_-]*" STEM "[a-z0-9_-]*(\\\\[\"'\'']|[\"'\''])?[[:space:]]*[=:][[:space:]]*"

            P_FLAG = "--[a-z0-9_-]*" STEM "[a-z0-9_-]*[[:space:]]+" SV
            K_FLAG = "--[a-z0-9_-]*" STEM "[a-z0-9_-]*[[:space:]]+"

            P_SPACE = "(password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)[[:space:]]+(" QV "|[^=:[:space:]][^[:space:]]*)"
            K_SPACE = "(password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)[[:space:]]+"
        }
        {
            if (NR > 1) printf "\n"
            line = $0
            line = mask_urls(line)
            line = mask_with_prefix(line, P_AUTH_Q, K_AUTH_Q, 1)
            line = mask_with_prefix(line, P_AUTH_L, K_AUTH_L, 1)
            line = mask_with_prefix(line, P_COOKIE_L, K_COOKIE_L, 1)
            line = mask_with_prefix(line, P_BEARER, K_BEARER, 1)
            line = mask_with_prefix(line, P_FIELD, K_FIELD, 1)
            line = mask_with_prefix(line, P_FLAG, K_FLAG, 1)
            line = mask_with_prefix(line, P_SPACE, K_SPACE, 1)
            printf "%s", line
        }
    '
}

emit_error_report() {
    reason="$1"
    detail=$(redact_text "$2")
    extra_key="${3:-}"
    extra_val="${4:-}"
    if [ -n "$extra_key" ]; then
        printf '{\n  "ok": false,\n  "installed": false,\n  "app": "%s",\n  "reason": "%s",\n  "card": "%s",\n  "%s": "%s",\n  "detail": "%s"\n}\n' \
            "$(json_escape "$APP_NAME")" \
            "$(json_escape "$reason")" \
            "$(json_escape "$CARD")" \
            "$(json_escape "$extra_key")" \
            "$(json_escape "$extra_val")" \
            "$(json_escape "$detail")"
    else
        printf '{\n  "ok": false,\n  "installed": false,\n  "app": "%s",\n  "reason": "%s",\n  "card": "%s",\n  "detail": "%s"\n}\n' \
            "$(json_escape "$APP_NAME")" \
            "$(json_escape "$reason")" \
            "$(json_escape "$CARD")" \
            "$(json_escape "$detail")"
    fi
}

emit_flag_missing() {
    printf '{\n  "ok": false,\n  "installed": false,\n  "app": "%s",\n  "reason": "python_flag_missing"\n}\n' \
        "$(json_escape "$APP_NAME")"
}

validate_project_relpath() {
    label="$1"
    val="$2"
    if [ -z "$val" ]; then
        emit_error_report "provision_failed" "$label must not be empty"
        exit 5
    fi
    case "$val" in
        /*|\\*|[A-Za-z]:*)
            emit_error_report "provision_failed" "$label must stay inside the project: $val"
            exit 5
            ;;
    esac
    old_ifs="$IFS"
    IFS='/'
    # Disable globbing while splitting path segments.
    set -f
    for seg in $val; do
        case "$seg" in
            ..)
                set +f
                IFS="$old_ifs"
                emit_error_report "provision_failed" "$label must stay inside the project: $val"
                exit 5
                ;;
            *\\*)
                case "$seg" in
                    *..*)
                        set +f
                        IFS="$old_ifs"
                        emit_error_report "provision_failed" "$label must stay inside the project: $val"
                        exit 5
                        ;;
                esac
                ;;
        esac
    done
    set +f
    IFS="$old_ifs"
}

validate_project_relpath "ENTRYPOINT" "$ENTRYPOINT"
validate_project_relpath "VENV_DIR" "$VENV_DIR"
validate_project_relpath "PYTHON_DIR" "$PYTHON_DIR"
validate_project_relpath "UV_BIN_DIR" "$UV_BIN_DIR"

# Parse final X[.Y[.Z]] version strings; reject pre-releases (rc/a/b/dev).
parse_final_version_var() {
    PARSED_VER=""
    raw="$1"
    raw="${raw#"${raw%%[![:space:]]*}"}"
    raw="${raw%"${raw##*[![:space:]]}"}"
    case "$raw" in
        [Pp][Yy][Tt][Hh][Oo][Nn]*)
            raw="${raw#??????}"
            raw="${raw#"${raw%%[![:space:]]*}"}"
            ;;
    esac
    [ -n "$raw" ] || return 1

    _rest="$raw"
    _major="${_rest%%[!0-9]*}"
    [ -n "$_major" ] || return 1
    _rest="${_rest#"$_major"}"

    _minor="0"
    _patch="0"
    case "$_rest" in
        .[0-9]*)
            _rest="${_rest#.}"
            _minor="${_rest%%[!0-9]*}"
            _rest="${_rest#"$_minor"}"
            case "$_rest" in
                .[0-9]*)
                    _rest="${_rest#.}"
                    _patch="${_rest%%[!0-9]*}"
                    _rest="${_rest#"$_patch"}"
                    ;;
            esac
            ;;
    esac

    if [ -n "$_rest" ]; then
        case "$_rest" in
            +*|.post*)
                ;;
            *)
                return 1
                ;;
        esac
    fi

    PARSED_VER="$_major.$_minor.$_patch"
    return 0
}

ver_ge() {
    v1="$1"
    v2="$2"
    old_ifs="$IFS"
    IFS='.'
    set -f
    # shellcheck disable=SC2086
    set -- $v1
    a1="${1:-0}"
    a2="${2:-0}"
    a3="${3:-0}"
    # shellcheck disable=SC2086
    set -- $v2
    set +f
    b1="${1:-0}"
    b2="${2:-0}"
    b3="${3:-0}"
    IFS="$old_ifs"
    [ "$a1" -gt "$b1" ] && return 0
    [ "$a1" -lt "$b1" ] && return 1
    [ "$a2" -gt "$b2" ] && return 0
    [ "$a2" -lt "$b2" ] && return 1
    [ "$a3" -ge "$b3" ]
}

if parse_final_version_var "$REQUIRED"; then
    REQUIRED_NORM="$PARSED_VER"
else
    REQUIRED_NORM="3.12.0"
fi

# macOS Xcode-popup guard: never invoke /usr/bin/python3 unless xcode-select -p exits 0.
UNAME_S=""
UNAME_M=""
IS_DARWIN=""
XCODE_CLT_OK=""

ensure_uname_s() {
    if [ -z "$IS_DARWIN" ]; then
        UNAME_S=$(uname -s 2>/dev/null || printf '')
        if [ "$UNAME_S" = "Darwin" ]; then
            IS_DARWIN=1
        else
            IS_DARWIN=0
        fi
    fi
}

check_xcode_clt() {
    if [ -z "$XCODE_CLT_OK" ]; then
        if xcode-select -p >/dev/null 2>&1; then
            XCODE_CLT_OK=1
        else
            XCODE_CLT_OK=0
        fi
    fi
    [ "$XCODE_CLT_OK" -eq 1 ]
}

is_xcode_stub_path() {
    case "$1" in
        /usr/bin/python3|/usr/bin/python|*xcrun*)
            return 0
            ;;
    esac
    return 1
}

blocked_unless_clt() {
    if check_xcode_clt; then
        return 1
    fi
    return 0
}

is_blocked_xcode_stub() {
    cand="$1"
    ensure_uname_s
    [ "$IS_DARWIN" -eq 1 ] || return 1
    if [ "$XCODE_CLT_OK" = "1" ]; then
        return 1
    fi
    if is_xcode_stub_path "$cand"; then
        blocked_unless_clt
        return $?
    fi
    cur="$cand"
    hops=0
    while [ "$hops" -lt 20 ]; do
        case "$cur" in
            */*)
                parent="${cur%/*}"
                [ -n "$parent" ] || parent="/"
                base="${cur##*/}"
                ;;
            *)
                parent="."
                base="$cur"
                ;;
        esac
        if ! canon_dir=$(CDPATH='' cd -- "$parent" 2>/dev/null && pwd -P); then
            blocked_unless_clt
            return $?
        fi
        if [ "$canon_dir" = "/" ]; then
            canon="/$base"
        else
            canon="$canon_dir/$base"
        fi
        if is_xcode_stub_path "$canon"; then
            blocked_unless_clt
            return $?
        fi
        [ -L "$canon" ] || return 1
        if ! command -v readlink >/dev/null 2>&1; then
            blocked_unless_clt
            return $?
        fi
        if ! target=$(readlink "$canon" 2>/dev/null); then
            blocked_unless_clt
            return $?
        fi
        case "$target" in
            /*) cur="$target" ;;
            *) cur="$canon_dir/$target" ;;
        esac
        if is_xcode_stub_path "$cur"; then
            blocked_unless_clt
            return $?
        fi
        hops=$((hops + 1))
    done
    # Treat symlink loops as blocked stubs on Darwin without Xcode CLT.
    blocked_unless_clt
    return $?
}

probe_python_version_var() {
    PROBED_PY_VER=""
    py="$1"
    [ -f "$py" ] && [ -x "$py" ] || return 1
    if is_blocked_xcode_stub "$py"; then
        return 1
    fi
    raw=$("$py" -c 'import sys; print(sys.version.split()[0])' 2>/dev/null || true)
    [ -n "$raw" ] || return 1
    parse_final_version_var "$raw" || return 1
    PROBED_PY_VER="$PARSED_VER"
    return 0
}

probe_uv_version_var() {
    PROBED_UV_VER=""
    uv_exe="$1"
    [ -f "$uv_exe" ] && [ -x "$uv_exe" ] || return 1
    raw=$("$uv_exe" --version 2>/dev/null || true)
    PROBED_UV_VER=$(printf '%s' "$raw" | sed -n 's/.*\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -n 1)
    [ -n "$PROBED_UV_VER" ] || return 1
    return 0
}

# Scan CLI flags without mutating "$@" so all flags forward cleanly.
INSTALL_PYTHON=0
PYTHON_OVERRIDE=""
EXPECT_PYTHON_VAL=0
STOP_FLAGS=0
for arg in "$@"; do
    if [ "$EXPECT_PYTHON_VAL" -eq 1 ]; then
        case "$arg" in
            ""|-*)
                emit_flag_missing
                exit 2
                ;;
        esac
        PYTHON_OVERRIDE="$arg"
        EXPECT_PYTHON_VAL=0
        continue
    fi
    if [ "$STOP_FLAGS" -eq 1 ]; then
        continue
    fi
    case "$arg" in
        --)
            STOP_FLAGS=1
            ;;
        --install-python)
            INSTALL_PYTHON=1
            ;;
        --python)
            EXPECT_PYTHON_VAL=1
            ;;
        --python=*)
            val="${arg#--python=}"
            case "$val" in
                ""|-*)
                    emit_flag_missing
                    exit 2
                    ;;
            esac
            PYTHON_OVERRIDE="$val"
            ;;
    esac
done
if [ "$EXPECT_PYTHON_VAL" -eq 1 ]; then
    emit_flag_missing
    exit 2
fi

handoff_python() {
    py_exe="$1"
    shift
    cd "$ROOT"
    export MCP_BOOTSTRAP_STARTER="sh"
    exec "$py_exe" "$ROOT/$ENTRYPOINT" "$@"
}

# Handle explicit --python override before general detection.
if [ -n "$PYTHON_OVERRIDE" ]; then
    if is_blocked_xcode_stub "$PYTHON_OVERRIDE"; then
        emit_consent_report "python_too_old" "" "true"
        exit 3
    fi
    if probe_python_version_var "$PYTHON_OVERRIDE"; then
        override_ver="$PROBED_PY_VER"
        if ver_ge "$override_ver" "$REQUIRED_NORM"; then
            handoff_python "$PYTHON_OVERRIDE" "$@"
        fi
        emit_consent_report "python_too_old" "$override_ver" "true"
        exit 3
    fi
    emit_consent_report "python_too_old" "" "true"
    exit 3
fi

# 1. Existing project .venv Python (>= REQUIRED).
FOUND_PYTHON_VER=""
VENV_PY="$ROOT/$VENV_DIR/bin/python"
if probe_python_version_var "$VENV_PY"; then
    venv_ver="$PROBED_PY_VER"
    if ver_ge "$venv_ver" "$REQUIRED_NORM"; then
        handoff_python "$VENV_PY" "$@"
    fi
    FOUND_PYTHON_VER="$venv_ver"
fi

# 2. Existing uv in .uv-bin/, PATH, ~/.local/bin, ~/.cargo/bin (>= UV_MIN_FOR_PIN).
_NL='
'
if parse_final_version_var "$UV_MIN_FOR_PIN"; then
    UV_MIN_NORM="$PARSED_VER"
else
    UV_MIN_NORM="0.13.0"
fi
GOOD_UV=""
OLD_UV=""
SEEN_UV_DIRS=":"
SEEN_UVS="$_NL"

check_uv_candidate() {
    cand="$1"
    [ -z "$GOOD_UV" ] || return 0
    case "$SEEN_UVS" in
        *"${_NL}${cand}${_NL}"*) return 0 ;;
    esac
    SEEN_UVS="${SEEN_UVS}${cand}${_NL}"
    [ -f "$cand" ] && [ -x "$cand" ] || return 0
    if probe_uv_version_var "$cand"; then
        if ver_ge "$PROBED_UV_VER" "$UV_MIN_NORM"; then
            GOOD_UV="$cand"
        elif [ -z "$OLD_UV" ]; then
            OLD_UV="$cand"
        fi
    fi
}

check_uv_candidate "$ROOT/$UV_BIN_DIR/uv"
if [ -z "$GOOD_UV" ] && [ -n "${PATH:-}" ]; then
    old_ifs="$IFS"
    IFS=':'
    set -f
    for dir in $PATH; do
        [ -n "$dir" ] || dir="."
        case "$dir" in
            ?*/) dir="${dir%/}" ;;
        esac
        case "$SEEN_UV_DIRS" in
            *":$dir:"*) continue ;;
        esac
        SEEN_UV_DIRS="${SEEN_UV_DIRS}${dir}:"
        [ -d "$dir" ] || continue
        check_uv_candidate "$dir/uv"
        [ -z "$GOOD_UV" ] || break
    done
    set +f
    IFS="$old_ifs"
fi
if [ -z "$GOOD_UV" ] && [ -n "${HOME:-}" ]; then
    check_uv_candidate "$HOME/.local/bin/uv"
    check_uv_candidate "$HOME/.cargo/bin/uv"
fi

if [ -n "$GOOD_UV" ]; then
    managed_py=$(
        UV_PYTHON_INSTALL_DIR="$ROOT/$PYTHON_DIR" \
        UV_PYTHON_DOWNLOADS="never" \
        UV_PYTHON_PREFERENCE="only-managed" \
        "$GOOD_UV" python find --no-project --managed-python --no-python-downloads ">=$REQUIRED" 2>/dev/null || true
    )
    if [ -n "$managed_py" ]; then
        if probe_python_version_var "$managed_py"; then
            managed_ver="$PROBED_PY_VER"
            if ver_ge "$managed_ver" "$REQUIRED_NORM"; then
                handoff_python "$managed_py" "$@"
            fi
        fi
    fi
fi

# 3. Existing usable Python >= REQUIRED (/opt/homebrew/bin, /usr/local/bin, PATH).
SEEN_PY_DIRS=":"
SEEN_PYS="$_NL"

check_python_candidate() {
    cand="$1"
    shift
    case "$SEEN_PYS" in
        *"${_NL}${cand}${_NL}"*) return 0 ;;
    esac
    SEEN_PYS="${SEEN_PYS}${cand}${_NL}"
    if probe_python_version_var "$cand"; then
        py_ver="$PROBED_PY_VER"
        if ver_ge "$py_ver" "$REQUIRED_NORM"; then
            handoff_python "$cand" "$@"
        fi
        if [ -z "$FOUND_PYTHON_VER" ]; then
            FOUND_PYTHON_VER="$py_ver"
        fi
    fi
}

FIXED_PYTHONS="${MCP_BOOTSTRAP_FIXED_PYTHONS-/opt/homebrew/bin/python3 /usr/local/bin/python3}"
for fixed_py in $FIXED_PYTHONS; do
    check_python_candidate "$fixed_py" "$@"
done

if [ -n "${PATH:-}" ]; then
    old_ifs="$IFS"
    IFS=':'
    set -f
    for dir in $PATH; do
        [ -n "$dir" ] || dir="."
        case "$dir" in
            ?*/) dir="${dir%/}" ;;
        esac
        case "$SEEN_PY_DIRS" in
            *":$dir:"*) continue ;;
        esac
        SEEN_PY_DIRS="${SEEN_PY_DIRS}${dir}:"
        [ -d "$dir" ] || continue
        check_python_candidate "$dir/python3" "$@"
        check_python_candidate "$dir/python" "$@"
    done
    set +f
    IFS="$old_ifs"
fi

# No usable Python found.
if [ "$INSTALL_PYTHON" -eq 0 ]; then
    if [ -n "$FOUND_PYTHON_VER" ]; then
        emit_consent_report "python_too_old" "$FOUND_PYTHON_VER" "false"
    else
        emit_consent_report "python_missing" "" "false"
    fi
    exit 3
fi

# Consent given: ensure suitable uv exists, downloading + verifying pinned uv if needed.
download_file() {
    src_url="$1"
    dest_file="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --proto '=https' --tlsv1.2 --retry 2 -o "$dest_file" "$src_url"
        return $?
    fi
    if command -v wget >/dev/null 2>&1; then
        wget -q -O "$dest_file" "$src_url"
        return $?
    fi
    return 127
}

compute_sha256() {
    file_path="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$file_path" | awk '{print tolower($1)}'
        return 0
    fi
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$file_path" | awk '{print tolower($1)}'
        return 0
    fi
    if command -v openssl >/dev/null 2>&1; then
        openssl dgst -sha256 "$file_path" | awk '{print tolower($NF)}'
        return 0
    fi
    return 1
}

is_linux_glibc() {
    if command -v getconf >/dev/null 2>&1; then
        _libc_ver=$(getconf GNU_LIBC_VERSION 2>/dev/null || true)
        case "$_libc_ver" in
            *glibc*|*GLIBC*) return 0 ;;
        esac
    fi
    if command -v ldd >/dev/null 2>&1; then
        _ldd_out=$(ldd --version 2>&1 || true)
        case "$_ldd_out" in
            *musl*) return 1 ;;
            *"GNU libc"*|*GLIBC*|*glibc*) return 0 ;;
        esac
    fi
    for _musl_ld in /lib/ld-musl-*.so.1; do
        if [ -e "$_musl_ld" ]; then
            return 1
        fi
    done
    return 0
}

resolve_uv_archive() {
    case "$UNAME_S:$UNAME_M" in
        Darwin:arm64|Darwin:aarch64)
            UV_ARCHIVE="$UV_ARCHIVE_DARWIN_ARM64"
            UV_EXPECTED_SHA256="$UV_SHA256_DARWIN_ARM64"
            ;;
        Darwin:x86_64|Darwin:amd64)
            UV_ARCHIVE="$UV_ARCHIVE_DARWIN_X86_64"
            UV_EXPECTED_SHA256="$UV_SHA256_DARWIN_X86_64"
            ;;
        Linux:x86_64|Linux:amd64)
            is_linux_glibc || return 1
            UV_ARCHIVE="$UV_ARCHIVE_LINUX_X86_64"
            UV_EXPECTED_SHA256="$UV_SHA256_LINUX_X86_64"
            ;;
        Linux:aarch64|Linux:arm64)
            is_linux_glibc || return 1
            UV_ARCHIVE="$UV_ARCHIVE_LINUX_AARCH64"
            UV_EXPECTED_SHA256="$UV_SHA256_LINUX_AARCH64"
            ;;
        *)
            return 1
            ;;
    esac
    return 0
}

if [ -z "$GOOD_UV" ]; then
    case "${MCP_BOOTSTRAP_NO_UV_DOWNLOAD:-}" in
        1|true|TRUE|yes|YES)
            emit_error_report "needs_uv" "uv is not installed and automatic download is disabled" "tip" "$UV_INSTALL_TIP"
            exit 4
            ;;
    esac

    ensure_uname_s
    UNAME_M=$(uname -m 2>/dev/null || printf '')
    if ! resolve_uv_archive; then
        case "$UNAME_S:$UNAME_M" in
            Linux:x86_64|Linux:amd64|Linux:aarch64|Linux:arm64)
                emit_error_report "needs_uv" "uv is not installed and automatic download requires glibc on Linux" "tip" "$UV_INSTALL_TIP"
                exit 4
                ;;
        esac
        emit_error_report "provision_failed" "unsupported OS/architecture for pinned uv download: ${UNAME_S}/${UNAME_M}"
        exit 5
    fi

    TMP_WORKDIR=$(mktemp -d "${TMPDIR:-/tmp}/pmb-uv.XXXXXX")
    ARCHIVE_PATH="$TMP_WORKDIR/$UV_ARCHIVE"
    ARCHIVE_URL="$UV_DOWNLOAD_BASE/$UV_VERSION/$UV_ARCHIVE"

    if ! download_file "$ARCHIVE_URL" "$ARCHIVE_PATH"; then
        emit_error_report "provision_failed" "failed to download uv archive from $ARCHIVE_URL"
        exit 5
    fi

    ACTUAL_SHA256=$(compute_sha256 "$ARCHIVE_PATH" || true)
    if [ -z "$ACTUAL_SHA256" ]; then
        emit_error_report "provision_failed" "no SHA-256 verification tool available (sha256sum, shasum, or openssl)"
        exit 5
    fi
    if [ "$ACTUAL_SHA256" != "$UV_EXPECTED_SHA256" ]; then
        emit_error_report "provision_failed" "SHA-256 mismatch for $UV_ARCHIVE: expected $UV_EXPECTED_SHA256, got $ACTUAL_SHA256"
        exit 5
    fi

    if ! tar -tzf "$ARCHIVE_PATH" > "$TMP_WORKDIR/members.txt" 2>/dev/null; then
        emit_error_report "provision_failed" "failed to inspect downloaded uv archive"
        exit 5
    fi
    while IFS= read -r member; do
        case "$member" in
            /*|*../*|*/..|..)
                emit_error_report "provision_failed" "unsafe path in uv archive: $member"
                exit 5
                ;;
        esac
    done < "$TMP_WORKDIR/members.txt"

    if ! tar -tvzf "$ARCHIVE_PATH" > "$TMP_WORKDIR/entries.txt" 2>/dev/null; then
        emit_error_report "provision_failed" "failed to inspect downloaded uv archive entries"
        exit 5
    fi
    while IFS= read -r entry; do
        [ -n "$entry" ] || continue
        case "$entry" in
            -*|d*)
                ;;
            *)
                emit_error_report "provision_failed" "unsafe non-regular entry in uv archive: $entry"
                exit 5
                ;;
        esac
    done < "$TMP_WORKDIR/entries.txt"

    EXTRACT_DIR="$TMP_WORKDIR/extract"
    mkdir -p "$EXTRACT_DIR"
    if ! tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_DIR"; then
        emit_error_report "provision_failed" "failed to extract uv archive"
        exit 5
    fi

    if [ -n "$(find "$EXTRACT_DIR" -type l | head -n 1 || true)" ]; then
        emit_error_report "provision_failed" "unsafe symlink extracted from uv archive"
        exit 5
    fi

    uv_count=$(find "$EXTRACT_DIR" -type f -name uv | wc -l | tr -d ' ')
    if [ "$uv_count" != "1" ]; then
        emit_error_report "provision_failed" "expected single uv binary in extracted archive, found $uv_count"
        exit 5
    fi
    EXTRACTED_UV=$(find "$EXTRACT_DIR" -type f -name uv | head -n 1 || true)
    if [ -z "$EXTRACTED_UV" ] || [ ! -f "$EXTRACTED_UV" ] || [ -L "$EXTRACTED_UV" ]; then
        emit_error_report "provision_failed" "uv binary missing from extracted archive"
        exit 5
    fi

    mkdir -p "$ROOT/$UV_BIN_DIR"
    TMP_UV_BIN="$ROOT/$UV_BIN_DIR/.uv.$$.tmp"
    cp "$EXTRACTED_UV" "$TMP_UV_BIN"
    chmod 0755 "$TMP_UV_BIN"
    mv -f "$TMP_UV_BIN" "$ROOT/$UV_BIN_DIR/uv"
    GOOD_UV="$ROOT/$UV_BIN_DIR/uv"
fi

export UV_PYTHON_INSTALL_DIR="$ROOT/$PYTHON_DIR"
export UV_PYTHON_DOWNLOADS="automatic"
export UV_PYTHON_PREFERENCE="only-managed"
export UV_NO_PROGRESS="1"

if ! install_err=$("$GOOD_UV" python install "$PIN" 2>&1 >/dev/null); then
    emit_error_report "provision_failed" "uv python install $PIN failed: $install_err"
    exit 5
fi

cd "$ROOT"
export MCP_BOOTSTRAP_STARTER="sh"
exec "$GOOD_UV" run --no-project --python "$PIN" "$ROOT/$ENTRYPOINT" "$@"
