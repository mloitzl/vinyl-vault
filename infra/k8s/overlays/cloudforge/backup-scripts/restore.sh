#!/usr/bin/env bash
kind=restore
trap 'touch "${WORK_DIR:-/tmp}/verification-complete"' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
set -e
source "${SCRIPT_DIR:-/scripts}/common.sh"
setup
TEST_URI="mongodb://127.0.0.1:27018/admin"
TEST_RESTORE_URI="mongodb://127.0.0.1:27018"
ready=0
for ((i=0; i<120; i++)); do
  if "$MONGO_SHELL" "$TEST_URI" --quiet --eval "db.adminCommand({ ping: 1 }).ok" 2>/dev/null | grep -qx 1; then
    ready=1
    break
  fi
  sleep 2
done
[ "$ready" -eq 1 ] || exit 1
tenant_dbs="$(discover_tenants)"
[ -n "$tenant_dbs" ] || { echo "No tenant databases found for verification" >&2; exit 1; }
sizes_file="$WORK_DIR/tenant-sizes"
: > "$sizes_file"
while IFS= read -r db; do
  [ -n "$db" ] || continue
  valid_db_name "$db" || exit 1
  size="$("$MONGO_SHELL" "mongodb://${MONGODB_ROOT_USERNAME}:${MONGODB_ROOT_PASSWORD}@${MONGODB_HOST}/$(uri_encode "$db")?authSource=admin" --quiet --eval 'var s = db.stats(); print(s.dataSize);' 2>/dev/null | tail -n1 | tr -d '[:space:]')"
  size="$(number "$size")"
  printf '%s\t%s\n' "$size" "$db" >> "$sizes_file"
done <<< "$tenant_dbs"
sort -n "$sizes_file" -o "$sizes_file"
mapfile -t ordered < "$sizes_file"
total=${#ordered[@]}
[ "$total" -gt 0 ] || exit 1
indices=(0 "$((total / 2))" "$((total - 1))")
tiers=(small medium large)
selected=()
failures=0
for ((i=0; i<3; i++)); do
  entry="${ordered[${indices[$i]}]}"
  db="${entry#*$'\t'}"
  duplicate=0
  for previous in "${selected[@]}"; do [ "$previous" != "$db" ] || duplicate=1; done
  [ "$duplicate" -eq 0 ] || continue
  selected+=("$db")
  current_name="$db"
  current_tier="${tiers[$i]}"
  current_logical_bytes="${entry%%$'\t'*}"
  current_archive=null
  current_archive_bytes=null
  current_source_count=null
  current_restored_count=null
  current_started="$(date -u +%s)"
  current_status=failure
  current_error=job_failed
  latest_object="$(mc find "backup-target/${BUCKET_NAME}/${db}/" --name '*.archive.gz' 2>/dev/null | sort | tail -n1)"
  if [ -z "$latest_object" ]; then
    echo "No backup object found for ${db}" >&2
    current_error=missing_archive
    error=missing_archive
    failures=$((failures + 1))
    record_tenant
    continue
  fi
  case "$latest_object" in
    "backup-target/${BUCKET_NAME}/"*) object_key="${latest_object#backup-target/${BUCKET_NAME}/}" ;;
    *) exit 1 ;;
  esac
  valid_archive_key "$object_key" "$db" || exit 1
  current_archive="$(json_string "$object_key")"
  local_archive="$WORK_DIR/${db}.archive.gz"
  mc cp "$latest_object" "$local_archive" >/dev/null 2>&1
  archive_bytes="$(wc -c < "$local_archive" | tr -d '[:space:]')"
  archive_bytes="$(number "$archive_bytes")"
  current_archive_bytes="$archive_bytes"
  scratch_db="$(json_string "$db")"
  "$MONGO_SHELL" "$TEST_URI" --quiet --eval "db.getSiblingDB(${scratch_db}).dropDatabase();" >/dev/null 2>&1
  mongorestore --uri="$TEST_RESTORE_URI" --archive="$local_archive" --gzip --drop >/dev/null 2>&1
  source_count="$("$MONGO_SHELL" "mongodb://${MONGODB_ROOT_USERNAME}:${MONGODB_ROOT_PASSWORD}@${MONGODB_HOST}/$(uri_encode "$db")?authSource=admin" --quiet --eval '
    var total = 0; db.getCollectionNames().forEach(function(c) { total += db.getCollection(c).countDocuments({}); }); print(total);
  ' 2>/dev/null | tail -n1 | tr -d '[:space:]')"
  source_count="$(number "$source_count")"
  current_source_count="$source_count"
  restored_count="$("$MONGO_SHELL" "$TEST_URI" --quiet --eval "
    var target = db.getSiblingDB(${scratch_db}); var total = 0;
    target.getCollectionNames().forEach(function(c) { total += target.getCollection(c).countDocuments({}); }); print(total);
  " 2>/dev/null | tail -n1 | tr -d '[:space:]')"
  restored_count="$(number "$restored_count")"
  current_restored_count="$restored_count"
  if [ "$current_source_count" != "$current_restored_count" ]; then
    current_error=count_mismatch
    error=count_mismatch
    failures=$((failures + 1))
  else
    current_status=success
    current_error=none
  fi
  "$MONGO_SHELL" "$TEST_URI" --quiet --eval "db.getSiblingDB(${scratch_db}).dropDatabase();" >/dev/null 2>&1
  rm -f "$local_archive"
  record_tenant
done
[ "$failures" -eq 0 ]
