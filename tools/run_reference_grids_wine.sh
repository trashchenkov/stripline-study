#!/usr/bin/env bash
# Local macOS coordinator; uses dedicated prefixes, never the user's live Wine prefix.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$#" -ne 1 ]; then echo "usage: $0 OUTPUT_DIR" >&2; exit 2; fi
mkdir -p "$1"
out=$(cd "$1" && pwd -P)
wine=${WINE:-/Applications/Wine Stable.app/Contents/Resources/wine/bin/wine}
wineserver="$(dirname "$wine")/wineserver"
seed=${REFERENCE_WINE_SEED:-"$HOME/.wine"}
[[ -x "$wine" && -x "$wineserver" && -f "$seed/drive_c/femm42/bin/femm.exe" ]]
mkdir -p "$out/logs" "$out/prefixes"
if ! mkdir "$out/.running"; then
    echo "another coordinator holds the output directory" >&2
    exit 1
fi
trap 'rmdir "$out/.running"' EXIT
for i in 0 1 2 3; do
    if [[ ! -d "$out/prefixes/w$i" ]]; then
        cp -cPR "$seed" "$out/prefixes/.w$i"
        mv "$out/prefixes/.w$i" "$out/prefixes/w$i"
    fi
done
run_worker() (
    i=$1; task=$2; shift 2
    export WINE="$wine" FEMM_MODE=wine WINEPREFIX="$out/prefixes/w$i"
    export FEMM_EXE="$WINEPREFIX/drive_c/femm42/bin/femm.exe" PYTHONDONTWRITEBYTECODE=1
    trap '"$wineserver" -k >/dev/null 2>&1 || true' EXIT
    nice -n 8 python3 -u tools/reference_grids.py "$task" --out "$out" "$@"
)
pids=()
run_worker 0 T2 >"$out/logs/T2.log" 2>&1 & pids+=("$!")
for i in 0 1 2; do
    run_worker "$((i+1))" T5 --shard "$i" 3 >"$out/logs/T5-$i.log" 2>&1 & pids+=("$!")
done
echo "workers: ${pids[*]}"
status=0
for i in "${!pids[@]}"; do
    if wait "${pids[i]}"; then echo "worker $i finished"
    else status=1; echo "worker $i failed; check logs" >&2; fi
done
exit "$status"
