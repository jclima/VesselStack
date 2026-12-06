# shellcheck shell=bash
# Shared loader for the VesselStack settings file. Source this file; it defines vs_load_env only.
#
# The settings file is data, never shell code. vs_load_env FILE [PARSER] reads it with the strict
# parser (common/env_file.py dump0) and assigns the settings with printf -v, so nothing in the file
# is executed or expanded. The logic is the same as load_env_file in install.sh: dump0 writes
# NUL-separated KEY, VALUE, FLAG records (FLAG is "export" or "-") and a final sentinel record that
# carries the record count. The whole file is parsed and checked before the first assignment, so a
# grammar error leaves nothing half loaded. The parser prints the line number and the error code,
# never the value. Variables are exported only when the file says `export KEY=...`, as with source.
#
# Parser lookup (the root is never taken from the content of the file being parsed):
#   1. the explicit PARSER argument, when given
#   2. ../../common/env_file.py next to this file (source checkout, release package, installed tree)
#   3. <dirname of dirname of FILE>/common/env_file.py (a tree whose settings are in config/)
# Works on bash 3.2 and later. Returns non-zero on any failure; callers under `set -e` stop.
_vs_le_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)

vs_load_env() {
    local _vs_le_file=${1:-} _vs_le_parser=${2:-} _vs_le_dump _vs_le_rc=0 _vs_le_k _vs_le_v _vs_le_f
    local _vs_le_n=0 _vs_le_count='' _vs_le_i _vs_le_cand
    local -a _vs_le_keys=() _vs_le_values=() _vs_le_flags=()
    [ -n "$_vs_le_file" ] || { echo "vs_load_env: a settings file is required" >&2; return 1; }
    if [ -z "$_vs_le_parser" ]; then
        for _vs_le_cand in "$_vs_le_dir/../../common/env_file.py" \
            "$(dirname -- "$(dirname -- "$_vs_le_file")")/common/env_file.py"; do
            if [ -f "$_vs_le_cand" ]; then _vs_le_parser=$_vs_le_cand; break; fi
        done
    fi
    if [ -z "$_vs_le_parser" ] || [ ! -f "$_vs_le_parser" ]; then
        echo "Cannot find the settings parser (common/env_file.py) for $_vs_le_file; nothing was loaded." >&2
        return 1
    fi
    _vs_le_dump=$(mktemp) || { echo "Cannot read $_vs_le_file: no temporary file" >&2; return 1; }
    python3 -I "$_vs_le_parser" dump0 "$_vs_le_file" >"$_vs_le_dump" || _vs_le_rc=$?
    if [ "$_vs_le_rc" -ne 0 ]; then
        rm -f "$_vs_le_dump"
        echo "Cannot read the settings file $_vs_le_file safely (nothing was loaded)." >&2
        return 1
    fi
    # The dump is only read by this loop; the rm calls inside it run just before an error return.
    # shellcheck disable=SC2094
    while IFS= read -r -d '' _vs_le_k; do
        if ! IFS= read -r -d '' _vs_le_v || ! IFS= read -r -d '' _vs_le_f; then
            rm -f "$_vs_le_dump"; echo "The settings file $_vs_le_file was read incompletely (nothing was loaded)." >&2; return 1
        fi
        if [ -n "$_vs_le_count" ]; then
            rm -f "$_vs_le_dump"; echo "The settings file $_vs_le_file has data after its end marker (nothing was loaded)." >&2; return 1
        fi
        if [ "$_vs_le_k" = __VESSELSTACK_ENV_END__ ]; then _vs_le_count=$_vs_le_v; continue; fi
        _vs_le_keys[_vs_le_n]=$_vs_le_k; _vs_le_values[_vs_le_n]=$_vs_le_v; _vs_le_flags[_vs_le_n]=$_vs_le_f
        _vs_le_n=$((_vs_le_n + 1))
    done <"$_vs_le_dump"
    rm -f "$_vs_le_dump"
    if [ -z "$_vs_le_count" ] || [ "$_vs_le_count" != "$_vs_le_n" ]; then
        echo "The settings file $_vs_le_file was read incompletely (nothing was loaded)." >&2
        return 1
    fi
    for ((_vs_le_i = 0; _vs_le_i < _vs_le_n; _vs_le_i++)); do
        _vs_le_k=${_vs_le_keys[_vs_le_i]}
        if ! [[ $_vs_le_k =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || [[ $_vs_le_k == _vs_le_* ]]; then
            echo "Refusing the settings file $_vs_le_file: an unusable setting name (nothing was loaded)." >&2
            return 1
        fi
    done
    for ((_vs_le_i = 0; _vs_le_i < _vs_le_n; _vs_le_i++)); do
        _vs_le_k=${_vs_le_keys[_vs_le_i]}
        printf -v "$_vs_le_k" '%s' "${_vs_le_values[_vs_le_i]}" || return 1
        if [ "${_vs_le_flags[_vs_le_i]}" = export ]; then export "${_vs_le_k?}"; fi
    done
}
