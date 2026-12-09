#!/usr/bin/env bash
set -e
kind=backup
source "${SCRIPT_DIR:-/scripts}/common.sh"
setup
timestamp="$(date -u +%Y%m%d-%H%M%S)"
tenant_dbs="$(discover_tenants)"
dbs="$(printf '%s\n%s\n' "$REGISTRY_DB_NAME" "$tenant_dbs" | awk 'NF' | sort -u)"
total=0
while IFS= read -r db; do
  [ -n "$db" ] || continue
  valid_db_name "$db" || exit 1
  archive="${WORK_DIR}/${db}-${timestamp}.archive.gz"
  object_path="${db}/${timestamp}.archive.gz"
  dump_uri="mongodb://${MONGODB_ROOT_USERNAME}:${MONGODB_ROOT_PASSWORD}@${MONGODB_HOST}/$(uri_encode "$db")?authSource=admin"
  echo "Backing up ${db}"
  mongodump --uri="$dump_uri" --archive="$archive" --gzip >/dev/null 2>&1
  bytes="$(number "$(wc -c < "$archive" | tr -d '[:space:]')")"
  mc cp "$archive" "backup-target/${BUCKET_NAME}/${object_path}" >/dev/null 2>&1
  total=$((total + bytes))
  rm -f "$archive"
done <<< "$dbs"
total_bytes=$total
