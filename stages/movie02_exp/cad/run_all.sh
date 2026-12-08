#!/usr/bin/env bash
# Воспроизведение этапа movie02_exp.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
STAGE="$(cd "$HERE/.." && pwd)"

python3 "$HERE/select_series.py" \
  --measurements "$STAGE/../movie02/cad/measurements.csv" \
  --outdir "$STAGE" \
  --min-impacts 4 \
  --period-tol 0.10 \
  --phase-tol 20 \
  --near-phase-max 25 \
  --slow-motion 16

echo
echo "Готово: $STAGE"
