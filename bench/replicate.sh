#!/usr/bin/env sh
# Replication kit (P4-4): a thin wrapper around bench/replicate.py.
#
#   sh bench/replicate.sh --analysis-only [--replicator NAME --role SA --independence full]
#       regenerate every published bench/results/c1/<root>/report.json from the
#       redacted ledgers and compare sha256 (no network, no cost)
#   sh bench/replicate.sh --live --prereg P --binary CLI --result-root DIR
#       paid re-run with your own keys (needs TOKENME_BENCH_ALLOW_SPEND=1)
#   sh bench/replicate.sh --publish RAW_ROOT...     maintainer: write the redacted copy
#   sh bench/replicate.sh --check-log               check bench/REPLICATIONS.md
#
# Set PYTHON to choose the interpreter (Python 3.10+); otherwise python3, then
# python, from PATH. Exit codes are bench/replicate.py's: 0 match, 1 mismatch
# or leak, 2 usage error or not evaluable.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
py=${PYTHON:-}
if [ -z "$py" ]; then
    for cand in python3 python; do
        if command -v "$cand" >/dev/null 2>&1; then py=$cand; break; fi
    done
fi
if [ -z "$py" ]; then
    echo "replicate.sh: no Python found; set PYTHON to a Python 3.10+ interpreter" >&2
    exit 2
fi
if ! "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "replicate.sh: $py is older than Python 3.10" >&2
    exit 2
fi

case "${1:-}" in
    --analysis-only) mode=analysis-only ;;
    --live) mode=live ;;
    --publish) mode=publish ;;
    --check-log) mode=check-log ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "usage: replicate.sh --analysis-only|--live|--publish|--check-log [ARGS]" >&2
       exit 2 ;;
esac
shift
exec "$py" "$here/replicate.py" "$mode" "$@"
