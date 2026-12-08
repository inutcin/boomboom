#!/bin/bash
set -e
cd "$(dirname "$0")"

V1=../../../measurement/VID_20261208_105459_403.mp4
V2=../../../measurement/VID_20261208_110145_592.mp4

for pair in "v1:$V1" "v2:$V2"; do
  TAG="${pair%%:*}"
  VID="${pair#*:}"
  echo "===== $TAG: $VID ====="
  python3 autocalib.py "$VID" --out "calib_${TAG}.json"
  python3 candidates.py "$VID" "calib_${TAG}.json" --tag "$TAG"
  SEL_VAR="SELECT_$(echo "$TAG" | tr '[:lower:]' '[:upper:]')"
  SEL="${!SEL_VAR}"
  if [ -n "$SEL" ]; then
    python3 choose_candidate.py "calib_${TAG}.json" --index "$SEL"
  fi
  python3 track_table.py "$VID" "calib_${TAG}.json" --out "table_${TAG}.csv"
  python3 track_ball.py "$VID" "calib_${TAG}.json" "table_${TAG}.csv" --out "ball_${TAG}.csv"
  python3 build_measurements.py "calib_${TAG}.json" \
      --table "table_${TAG}.csv" --ball "ball_${TAG}.csv" \
      --out "measurements_${TAG}.csv" --tag "$TAG"
  python3 analyze.py "calib_${TAG}.json" \
      --measurements "measurements_${TAG}.csv" \
      --impacts "impacts_${TAG}.csv" --summary "summary_${TAG}.json" \
      --out "analysis_${TAG}.json"
  case "$TAG" in
    v1) FR="0,225,261" ;;
    v2) FR="0,216,163" ;;
    *)  FR="" ;;
  esac
  if [ -n "$FR" ]; then
    python3 figures.py "calib_${TAG}.json" --tag "$TAG" \
        --measurements "measurements_${TAG}.csv" \
        --impacts "impacts_${TAG}.csv" --ball "ball_${TAG}.csv" \
        --frames "$FR" --labels start,mid,impact
  else
    python3 figures.py "calib_${TAG}.json" --tag "$TAG" \
        --measurements "measurements_${TAG}.csv" \
        --impacts "impacts_${TAG}.csv" --ball "ball_${TAG}.csv"
  fi
done

echo "готово"
