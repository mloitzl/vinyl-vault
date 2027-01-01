#!/usr/bin/env bash
set -Eeuo pipefail
WORK_DIR="${WORK_DIR:-/tmp}"
mongod --bind_ip_all --port 27018 --dbpath /scratchdb &
mongod_pid=$!
cleanup() {
  kill "$mongod_pid" 2>/dev/null || true
  wait "$mongod_pid" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
while kill -0 "$mongod_pid" 2>/dev/null; do
  [ ! -f "$WORK_DIR/verification-complete" ] || exit 0
  sleep 2
done
wait "$mongod_pid"
