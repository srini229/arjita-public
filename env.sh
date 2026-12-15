# Arjita environment: source this file (bash or zsh) -- `source env.sh`.
# Everything is computed from this file's own location, so the repository can
# live anywhere. Plain exports (no "keep what is set"): a shell that had the
# variables pointing at other copies of the tools gets this copy's.
if [ -n "${BASH_SOURCE:-}" ]; then
    _arjita_env="${BASH_SOURCE[0]}"
elif [ -n "${ZSH_VERSION:-}" ]; then
    _arjita_env="${(%):-%x}"
else
    _arjita_env="$0"
fi
ARJITA_ROOT="$(cd "$(dirname "$_arjita_env")" && pwd -P)"
unset _arjita_env
export ARJITA_ROOT
export SFP_ROOT="$ARJITA_ROOT/placer"
export HANAN_ROUTER_DIR="$ARJITA_ROOT/router"
export HANAN_LAYERS_JSON="$ARJITA_ROOT/placer/bench/primitives/lib/sky130.layers.json"
# KLayout's "Run Magic LVS": the course script, with spiral inductors made
# comparable first (unchanged without any)
export MAGIC_LVS_SCRIPT="$ARJITA_ROOT/placer/bench/circuits/run_magic_lvs_ind.sh"

# arjita / arjita-gui and the router binary first on PATH (prepended, so an
# older hanan_router elsewhere on PATH cannot shadow this one)
_arjita_prepend() {   # _arjita_prepend VAR DIR: DIR first in the :-list VAR, once
    eval "_v=\${$1:-}"
    _v=":$_v:"
    while case "$_v" in *":$2:"*) true ;; *) false ;; esac; do
        _v="${_v%%:$2:*}:${_v#*:$2:}"
    done
    _v="${_v#:}"; _v="${_v%:}"
    if [ -n "$_v" ]; then eval "export $1=\"\$2:\$_v\""; else eval "export $1=\"\$2\""; fi
    unset _v
}
_arjita_prepend PATH "$ARJITA_ROOT/router"
_arjita_prepend PATH "$ARJITA_ROOT/gui/bin"
# python3 -c 'import bench, arjita_bundle' from anywhere (the placer's `bench`
# package and the launcher's `arjita_bundle`)
_arjita_prepend PYTHONPATH "$ARJITA_ROOT/placer"
_arjita_prepend PYTHONPATH "$ARJITA_ROOT/gui"
unset -f _arjita_prepend
