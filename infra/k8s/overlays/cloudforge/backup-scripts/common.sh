#!/usr/bin/env bash
set -Eeuo pipefail
export PATH="/tools:${PATH}"
WORK_DIR="${WORK_DIR:-/tmp}"

started_at=0
error=job_failed
total_bytes=null
tenant_records=()
current_name=
current_tier=
current_archive=null
current_archive_bytes=null
current_logical_bytes=null
current_source_count=null
current_restored_count=null
current_started=
current_status=failure
current_error=job_failed
alias_ready=0

json_string() {
  local value=$1
  value=${value//\\/\\\\}
  value=${value//\"/\\\"}
  value=${value//$'\n'/\\n}
  value=${value//$'\r'/\\r}
  value=${value//$'\t'/\\t}
  printf '"%s"' "$value"
}

number() {
  [[ $1 =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$((10#$1))"
}

valid_db_name() {
  local LC_ALL=C name=$1
  [[ -n "$name" && ${#name} -lt 64 && ! "$name" =~ [[:cntrl:]] &&
     "$name" != *"/"* && "$name" != *"\\"* && "$name" != *"."* &&
     "$name" != *" "* && "$name" != *'"'* && "$name" != *'$'* ]]
}

uri_encode() {
  local LC_ALL=C value=$1 char hex i
  for ((i=0; i<${#value}; i++)); do
    char=${value:i:1}
    case "$char" in
      [a-zA-Z0-9_~-]) printf '%s' "$char" ;;
      *) printf -v hex '%02X' "'$char"; printf '%%%s' "$hex" ;;
    esac
  done
}

valid_archive_key() {
  local LC_ALL=C key=$1 db=$2
  [[ "$key" == "$db/"*".archive.gz" && ! "$key" =~ [[:cntrl:]] ]]
}

record_tenant() {
  [ -n "$current_name" ] || return 0
  local duration=null
  if [ -n "$current_started" ]; then
    duration=$(( $(date -u +%s) - current_started ))
  fi
  tenant_records+=("{\"name\":$(json_string "$current_name"),\"tier\":$(json_string "$current_tier"),\"archive\":${current_archive},\"archive_bytes\":${current_archive_bytes:-null},\"logical_bytes\":${current_logical_bytes:-null},\"source_count\":${current_source_count:-null},\"restored_count\":${current_restored_count:-null},\"duration_seconds\":${duration},\"status\":$(json_string "$current_status"),\"error\":$(json_string "$current_error")}")
  current_name=
}

finish() {
  local result=$? status=failure report i
  trap - EXIT TERM INT
  set +e
  # Let the scratch MongoDB sidecar exit even if reporting itself hangs or fails.
  if [ "$kind" = restore ]; then touch "$WORK_DIR/verification-complete"; fi
  record_tenant
  if [ "$result" -eq 0 ]; then status=success; error=none; else total_bytes=null; fi
  report="$WORK_DIR/report-${POD_NAME:-unknown}.json"
  if ! {
    printf '{"schema_version":1,"kind":%s,"job_name":%s,"pod_name":%s,"started_at":%s,"completed_at":%s,"status":%s,"error":%s,"total_bytes":%s,"tenants":[' \
      "$(json_string "$kind")" "$(json_string "${JOB_NAME:-}")" "$(json_string "${POD_NAME:-}")" \
      "$started_at" "$(date -u +%s)" "$(json_string "$status")" "$(json_string "$error")" "$total_bytes"
    for ((i=0; i<${#tenant_records[@]}; i++)); do
      [ "$i" -eq 0 ] || printf ','
      printf '%s' "${tenant_records[$i]}"
    done
    printf ']}\n'
  } > "$report"; then
    echo "Could not prepare ${kind} attempt report" >&2
    exit 1
  fi
  if [ "$alias_ready" -ne 1 ]; then
    mc alias set backup-target "${S3_ENDPOINT:-}" "${AWS_ACCESS_KEY_ID:-}" "${AWS_SECRET_ACCESS_KEY:-}" >/dev/null 2>&1 && alias_ready=1
  fi
  if [ "$alias_ready" -ne 1 ] || [ -z "${JOB_NAME:-}" ] || [ -z "${POD_NAME:-}" ] ||
     ! mc cp "$report" "backup-target/${BUCKET_NAME}/monitoring/v1/attempts/${kind}/${JOB_NAME}/${POD_NAME}.json" >/dev/null 2>&1; then
    echo "Could not publish ${kind} attempt report" >&2
    result=1
  fi
  exit "$result"
}
trap finish EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
started_at="$(date -u +%s)"

setup() {
  MONGO_SHELL="$(command -v mongosh || command -v mongo)"
  ADMIN_URI="mongodb://${MONGODB_ROOT_USERNAME}:${MONGODB_ROOT_PASSWORD}@${MONGODB_HOST}/admin?authSource=admin"
  REGISTRY_URI="mongodb://${MONGODB_ROOT_USERNAME}:${MONGODB_ROOT_PASSWORD}@${MONGODB_HOST}/${REGISTRY_DB_NAME}?authSource=admin"
  mc alias set backup-target "$S3_ENDPOINT" "$AWS_ACCESS_KEY_ID" "$AWS_SECRET_ACCESS_KEY" >/dev/null 2>&1
  alias_ready=1
}

discover_tenants() {
  local found
  found="$("$MONGO_SHELL" "$REGISTRY_URI" --quiet --eval '
    db.getCollection("tenants").find({databaseName: {$type: "string"}}, {_id: 0, databaseName: 1})
      .forEach(function(doc) {
        if (doc.databaseName && /^vv_[a-z0-9]/.test(doc.databaseName)) {
          if (/[\x00-\x1f\x7f]/.test(doc.databaseName)) throw new Error("Invalid database name");
          print(doc.databaseName);
        }
      });
  ' 2>/dev/null | awk '/^vv_[a-z0-9]/ {print}' | sort -u)" || return 1
  if [ -z "$found" ]; then
    echo "Registry lookup empty, using admin listDatabases fallback" >&2
    found="$("$MONGO_SHELL" "$ADMIN_URI" --quiet --eval '
      db.adminCommand({listDatabases: 1}).databases.forEach(function(d) {
        if (/^vv_[a-z0-9]/.test(d.name) && /[\x00-\x1f\x7f]/.test(d.name)) throw new Error("Invalid database name");
        print(d.name);
      });
    ' 2>/dev/null | awk '/^vv_[a-z0-9]/ {print}' | sort -u)" || return 1
  fi
  printf '%s\n' "$found"
}
