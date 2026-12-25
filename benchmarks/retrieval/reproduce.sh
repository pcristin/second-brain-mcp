#!/usr/bin/env bash
# Run after dependency setup. Linux network namespaces or an offline container.
set -euo pipefail
umask 077
offline_container=false
if [[ ${1:-} == --offline-container ]]; then
    offline_container=true
    shift
fi
if [[ $# != 2 && $# != 3 ]]; then
    echo 'Usage: bash benchmarks/retrieval/reproduce.sh [--offline-container] TOOLS NEW_OUTPUT [LONGMEMEVAL_JSON]' >&2
    exit 2
fi

root=$(cd "$(dirname "$0")/../.." && pwd -P)
tools=$(realpath -e -- "$1")
out=$(realpath -m -- "$2")
source_file=
if [[ $# == 3 ]]; then source_file=$(realpath -e -- "$3"); fi
if [[ "$out" == "$root"/* || "$out" == "$root" ]]; then
    echo 'Use a fresh directory outside the checkout for raw observations.' >&2
    exit 2
fi
cd "$root"
python="$root/.venv/bin/python"
# Check the runtime without loading host preloads through NODE_OPTIONS.
if ! node_bin=$(command -v node) || [[ ! -x "$node_bin" ]] ||
        ! node_major=$(env -i "$node_bin" -p "process.versions.node.split('.')[0]") ||
        [[ $node_major != 24 ]]; then
    echo 'Install Node 24 on PATH before comparing engines.' >&2
    exit 2
fi
node_dir=$(dirname "$node_bin")
[[ -x "$python" && -x "$tools/.venv/bin/python" && -d "$tools/node_modules/@tobilu/qmd" ]] || {
    echo 'Install the locked application and benchmark peers first.' >&2
    exit 2
}
UV_PROJECT_ENVIRONMENT="$root/.venv" uv sync --locked --check --offline

isolate=()
if [[ $offline_container == false ]] &&
        [[ $("$python" -I -c 'import socket; print(int(any(n != "lo" for _, n in socket.if_nameindex())))') != 0 ]]; then
    if unshare --net -- true 2>/dev/null; then
        isolate=(unshare --net --)
    elif unshare --user --map-root-user --net -- true 2>/dev/null; then
        isolate=(unshare --user --map-root-user --net --)
    else
        echo 'Enable network namespaces or use --offline-container inside an already isolated container.' >&2
        exit 2
    fi
fi

mkdir -- "$out"
mkdir -- "$out/home"
benchmark_python() {
    env -i HOME="$out/home" LANG=C.UTF-8 TZ=UTC OPENBLAS_NUM_THREADS=1 \
        PATH="$node_dir:/usr/bin:/bin" "${isolate[@]}" nice -n 5 "$python" -Bu "$@"
}

record_suite() {
    local name=$1
    shift
    echo "Running $name"
    benchmark_python -m benchmarks.retrieval.run --engines second basic qmd --tools "$tools" \
        --out "$out/$name" "$@"
    benchmark_python -m benchmarks.retrieval.report "$out/$name" --verify
}

record_suite smoke-a --suite smoke
record_suite smoke-b --suite smoke
benchmark_python -m benchmarks.retrieval.report "$out/smoke-b" --repeat-of "$out/smoke-a"
record_suite held-out --suite held-out
record_suite keywords --suite held-out --style keywords
if [[ -n "$source_file" ]]; then
    record_suite longmemeval --suite longmemeval --source "$source_file"
fi
