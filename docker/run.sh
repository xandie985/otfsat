#!/usr/bin/env bash
# Run the engine comparison and the open-cost experiment in Docker, one container per engine, under resource limits,
# with the kernel's cgroup accounting recorded alongside the in-process numbers.
#
#   docker/run.sh                     # 4 CPUs, 4 GB, 3 repeats
#   CPUS=1 MEM=1g docker/run.sh       # a tighter, flight-computer-like budget
#
# Env: CPUS (4), MEM (4g, swap disabled), REPEAT (3), ENGINES ("relate kuzu"), SERIES ("STARLINK ONEWEB"),
#      TAG (default cpus<CPUS>-mem<MEM>). Output: results/docker/<TAG>/ (compare, opencost, cgroup JSON + summary.txt)
set -euo pipefail
cd "$(dirname "$0")/.."
CPUS=${CPUS:-4}; MEM=${MEM:-4g}; REPEAT=${REPEAT:-3}
ENGINES=${ENGINES:-"relate kuzu"}; SERIES=${SERIES:-"STARLINK ONEWEB"}
TAG=${TAG:-cpus${CPUS}-mem${MEM}}
OUT="results/docker/$TAG"
for f in data/raw/satcat/satcat.csv data/raw/socrates/sort-minRange.csv; do
  [ -f "$f" ] || { echo "missing $f (otfsat fetch / import first)"; exit 1; }
done
mkdir -p "$OUT"
# The container can't see the host's power state; a laptop on battery can run ~2x slower.
HOST_POWER=$(pmset -g batt 2>/dev/null | grep -q "AC Power" && echo AC || (pmset -g batt 2>/dev/null | grep -q "Battery Power" && echo battery || echo unknown))
docker build -q -t otfsat:bench -f docker/Dockerfile . >/dev/null
docker run --rm otfsat:bench python -c "import platform; print('container:', platform.platform())" | tee "$OUT/env.txt"
echo "limits: cpus=$CPUS memory=$MEM (no swap) repeat=$REPEAT · host power: $HOST_POWER" | tee -a "$OUT/env.txt"

for e in $ENGINES; do
  echo "== $e"
  rc=0
  docker run --rm --cpus "$CPUS" --memory "$MEM" --memory-swap "$MEM" \
    -e OTFSAT_HOST_POWER="$HOST_POWER" -v "$PWD/data/raw:/app/data/raw:ro" -v "$PWD/$OUT:/app/results" otfsat:bench \
    python -m otfsat.cgmon --out "/app/results/cgroup-$e.json" -- \
    sh -c "otfsat --backend $e build && otfsat compare --backends $e --repeat $REPEAT && otfsat --backend $e opencost --series $SERIES" \
    || rc=$?
  [ "$rc" = 0 ] || echo "container for $e exited with $rc (137 = killed for exceeding the memory limit)" | tee -a "$OUT/env.txt"
done

PY=.venv/bin/python
{
  cat "$OUT/env.txt"; echo
  $PY -m otfsat.cli report "$OUT"/compare-*.json || true
  for e in $ENGINES; do
    echo; echo "== kernel (cgroup) view: $e"
    $PY -m otfsat.cgmon slice "$OUT/cgroup-$e.json" "$OUT"/compare-*"$e"*.json "$OUT"/opencost-"$e"*.json 2>/dev/null || true
  done
} | tee "$OUT/summary.txt"
