#!/usr/bin/env bash
#
# scripts/verify_backup_restore.sh - Automated backup and isolated restore verification.
#
# Executes scripts/backup.sh, restores the resulting snapshot into an isolated
# scratch database (default: tutor_booking_restore_test) via scripts/restore.sh,
# asserts table and core row-count parity, and optionally runs Django integrity
# and PR 5A migration verification commands.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

TARGET_ENV=""
BACKUP_DIR_EXPLICIT=""
BACKUP_DIR="${BACKUP_DIR:-}"
TARGET_DB=""
DEFAULT_TARGET_DB="tutor_booking_restore_test"
SKIP_MEDIA=false
SKIP_INTEGRITY_CHECK=false
VERIFY_PR5A=false
DOCKER_BIN="${DOCKER_BIN:-docker}"
MAINTENANCE_DB="${MAINTENANCE_DB:-postgres}"

SCRATCH_DB_TOUCHED=false
TEMP_MEDIA_DIR=""

show_help() {
    cat << 'EOF'
Usage: scripts/verify_backup_restore.sh [OPTIONS]

Automated backup & isolated restore verification script.
Dumps the active PostgreSQL database via scripts/backup.sh, restores it into
an isolated scratch database via scripts/restore.sh, asserts table/row counts,
and runs post-restore verification commands.

Options:
  -e, --env <prod|local>       Environment profile (default: auto-detected)
  -b, --backup-dir <path>      Destination directory for backups (default: ./backups or ~/backups)
  -t, --target-db <name>       Scratch database name (default: tutor_booking_restore_test)
      --skip-media             Skip media archiving and media checks
      --skip-integrity-check   Skip Django verify_database_integrity check
      --verify-pr5a            Also run 'python manage.py verify_pr5a_migration' (post-flight mode)
  -h, --help                   Display this help message and exit

Environment Variables (overrides):
  DOCKER_BIN                   Docker binary path or command (default: docker)
  PYTHON_BIN                   Python executable for local Django commands
  CONTAINER_NAME               Docker database container name
  POSTGRES_DB                  Source database name
  POSTGRES_USER                PostgreSQL user
  MAINTENANCE_DB               Maintenance database for DROP/CREATE (default: postgres)
EOF
}

cleanup() {
    local exit_code=$?
    if [[ "$SCRATCH_DB_TOUCHED" == "true" && -n "${TARGET_DB:-}" ]]; then
        echo "==> Cleaning up scratch database '${TARGET_DB}'..."
        "$DOCKER_BIN" exec "$CONTAINER_NAME" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$MAINTENANCE_DB" \
            -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${TARGET_DB}' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
        "$DOCKER_BIN" exec "$CONTAINER_NAME" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$MAINTENANCE_DB" \
            -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" >/dev/null 2>&1 || true
    fi
    if [[ -n "${TEMP_MEDIA_DIR:-}" && -d "${TEMP_MEDIA_DIR}" ]]; then
        rm -rf "$TEMP_MEDIA_DIR"
    fi
    exit "$exit_code"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT

while [[ $# -gt 0 ]]; do
    case "$1" in
        -e|--env)
            if [[ -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                echo "[ERROR] Option '$1' requires an argument ('prod' or 'local')." >&2
                exit 1
            fi
            TARGET_ENV="$2"
            shift 2
            ;;
        --env=*)
            TARGET_ENV="${1#*=}"
            shift 1
            ;;
        -b|--backup-dir)
            if [[ -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                echo "[ERROR] Option '$1' requires a directory path." >&2
                exit 1
            fi
            BACKUP_DIR_EXPLICIT="$2"
            shift 2
            ;;
        --backup-dir=*)
            BACKUP_DIR_EXPLICIT="${1#*=}"
            shift 1
            ;;
        -t|--target-db)
            if [[ -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                echo "[ERROR] Option '$1' requires a database name." >&2
                exit 1
            fi
            TARGET_DB="$2"
            shift 2
            ;;
        --target-db=*)
            TARGET_DB="${1#*=}"
            shift 1
            ;;
        --skip-media)
            SKIP_MEDIA=true
            shift 1
            ;;
        --skip-integrity-check)
            SKIP_INTEGRITY_CHECK=true
            shift 1
            ;;
        --verify-pr5a)
            VERIFY_PR5A=true
            shift 1
            ;;
        -h|--help)
            show_help
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown option: $1" >&2
            echo "Run 'scripts/verify_backup_restore.sh --help' for usage." >&2
            exit 1
            ;;
    esac
done

extract_env() {
    local key="$1"
    local file="$2"
    if [[ -f "$file" ]]; then
        (grep -E "^[[:space:]]*${key}=" "$file" 2>/dev/null || true) | tail -n 1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'"'"']//' -e 's/["'"'"']$//'
    fi
}

ENV_SOURCE="auto-detected"
if [[ -z "$TARGET_ENV" ]]; then
    if [[ -f "$PROJECT_ROOT/.env.prod" ]]; then
        TARGET_ENV="prod"
    elif command -v "$DOCKER_BIN" &>/dev/null && "$DOCKER_BIN" ps --format '{{.Names}}' 2>/dev/null | grep -Exq "tutor_booking_db_prod"; then
        TARGET_ENV="prod"
    else
        TARGET_ENV="local"
    fi
else
    ENV_SOURCE="explicit"
fi

if [[ "$TARGET_ENV" != "prod" && "$TARGET_ENV" != "local" ]]; then
    echo "[ERROR] Invalid environment '${TARGET_ENV}'. Must be 'prod' or 'local'." >&2
    exit 1
fi

if [[ "$TARGET_ENV" == "prod" ]]; then
    CONTAINER_NAME="${CONTAINER_NAME:-tutor_booking_db_prod}"
    ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/.env.prod}"
    DEFAULT_DB="tutor_booking_prod"
    DEFAULT_USER="tutor_user"
    DEFAULT_BACKUP_DIR="${HOME}/backups"
else
    CONTAINER_NAME="${CONTAINER_NAME:-tutor_booking_db}"
    ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/.env}"
    DEFAULT_DB="tutor_booking_db"
    DEFAULT_USER="postgres"
    DEFAULT_BACKUP_DIR="$PROJECT_ROOT/backups"
fi

if [[ -f "$ENV_FILE" ]]; then
    extracted_db=$(extract_env "POSTGRES_DB" "$ENV_FILE")
    extracted_user=$(extract_env "POSTGRES_USER" "$ENV_FILE")
    if [[ -n "$extracted_db" && -z "${POSTGRES_DB:-}" ]]; then
        POSTGRES_DB="$extracted_db"
    fi
    if [[ -n "$extracted_user" && -z "${POSTGRES_USER:-}" ]]; then
        POSTGRES_USER="$extracted_user"
    fi
fi

POSTGRES_DB="${POSTGRES_DB:-$DEFAULT_DB}"
POSTGRES_USER="${POSTGRES_USER:-$DEFAULT_USER}"

PROD_DB_NAME="tutor_booking_prod"
if [[ -f "$PROJECT_ROOT/.env.prod" ]]; then
    extracted_prod_db=$(extract_env "POSTGRES_DB" "$PROJECT_ROOT/.env.prod")
    if [[ -n "$extracted_prod_db" ]]; then
        PROD_DB_NAME="$extracted_prod_db"
    fi
fi

TARGET_DB="${TARGET_DB:-$DEFAULT_TARGET_DB}"
if [[ "$TARGET_DB" == "$PROD_DB_NAME" || "$TARGET_DB" == "tutor_booking_prod" || "$TARGET_DB" == "$POSTGRES_DB" ]]; then
    echo "[ERROR] Refusing to use live database '${TARGET_DB}' as scratch verification target." >&2
    exit 1
fi

if [[ -n "$BACKUP_DIR_EXPLICIT" ]]; then
    BACKUP_DIR="$BACKUP_DIR_EXPLICIT"
elif [[ -z "$BACKUP_DIR" ]]; then
    BACKUP_DIR="$DEFAULT_BACKUP_DIR"
fi
if [[ "$BACKUP_DIR" == "~"* ]]; then
    BACKUP_DIR="${HOME}${BACKUP_DIR:1}"
fi
mkdir -p "$BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"

psql_scalar() {
    local db_name="$1"
    local sql="$2"
    "$DOCKER_BIN" exec "$CONTAINER_NAME" psql -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$db_name" -c "$sql" | tr -d '[:space:]'
}

resolve_local_python() {
    if [[ -n "${PYTHON_BIN:-}" ]]; then
        echo "$PYTHON_BIN"
        return 0
    fi
    if [[ -x "$PROJECT_ROOT/venv/bin/python" ]]; then
        echo "$PROJECT_ROOT/venv/bin/python"
        return 0
    fi
    if [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
        echo "$PROJECT_ROOT/.venv/bin/python"
        return 0
    fi
    if command -v python3 &>/dev/null; then
        command -v python3
        return 0
    fi
    if command -v python &>/dev/null; then
        command -v python
        return 0
    fi
    echo "[ERROR] No Python interpreter found for local verification commands." >&2
    return 1
}

run_django_verify_command() {
    local mgmt_cmd="$1"
    shift
    if [[ "$TARGET_ENV" == "prod" ]]; then
        local base_db_url
        base_db_url=$(extract_env "DATABASE_URL" "$ENV_FILE")
        if [[ -z "$base_db_url" ]]; then
            echo "[ERROR] DATABASE_URL not found in '${ENV_FILE}'." >&2
            return 1
        fi
        local drill_db_url
        drill_db_url=$(echo "$base_db_url" | sed -E "s|/[^/?]+(\?.*)?$|/${TARGET_DB}\1|")
        local compose_args=(-f "$PROJECT_ROOT/docker-compose.prod.yml" run --rm -e "DATABASE_URL=${drill_db_url}")
        if [[ -n "${TEMP_MEDIA_DIR:-}" && "$SKIP_MEDIA" != "true" ]]; then
            compose_args+=(-v "${TEMP_MEDIA_DIR}:/app/drill_media:ro" -e "MEDIA_ROOT=/app/drill_media")
        fi
        "$DOCKER_BIN" compose "${compose_args[@]}" web python manage.py "$mgmt_cmd" "$@"
    else
        local py_bin
        py_bin=$(resolve_local_python)
        local base_db_url=""
        if [[ -f "$ENV_FILE" ]]; then
            base_db_url=$(extract_env "DATABASE_URL" "$ENV_FILE")
        fi
        base_db_url="${base_db_url:-postgres://${POSTGRES_USER}:postgrespassword@127.0.0.1:6543/${POSTGRES_DB}}"
        local drill_db_url
        drill_db_url=$(echo "$base_db_url" | sed -E "s|/[^/?]+(\?.*)?$|/${TARGET_DB}\1|")
        if [[ -n "${TEMP_MEDIA_DIR:-}" && "$SKIP_MEDIA" != "true" ]]; then
            DATABASE_URL="$drill_db_url" MEDIA_ROOT="$TEMP_MEDIA_DIR" "$py_bin" "$PROJECT_ROOT/manage.py" "$mgmt_cmd" "$@"
        else
            DATABASE_URL="$drill_db_url" "$py_bin" "$PROJECT_ROOT/manage.py" "$mgmt_cmd" "$@"
        fi
    fi
}

echo "=================================================="
echo "PR 5A Automated Backup & Restore Verification"
echo "  Environment:   ${TARGET_ENV} (${ENV_SOURCE})"
echo "  Container:     ${CONTAINER_NAME}"
echo "  Source DB:     ${POSTGRES_DB}"
echo "  Scratch DB:    ${TARGET_DB}"
echo "  Backup Dir:    ${BACKUP_DIR}"
echo "  Verify PR 5A:  ${VERIFY_PR5A}"
echo "=================================================="

echo "[1/5] Recording source database table & row counts..."
source_tables=$(psql_scalar "$POSTGRES_DB" "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")
echo "      Source public tables: ${source_tables}"

has_users_table=$(psql_scalar "$POSTGRES_DB" "SELECT coalesce(to_regclass('public.accounts_user')::text, '');")
source_users=""
if [[ -n "$has_users_table" ]]; then
    source_users=$(psql_scalar "$POSTGRES_DB" "SELECT count(*) FROM accounts_user;")
    echo "      Source accounts_user rows: ${source_users}"
fi

has_bookings_table=$(psql_scalar "$POSTGRES_DB" "SELECT coalesce(to_regclass('public.booking_booking')::text, '');")
source_bookings=""
if [[ -n "$has_bookings_table" ]]; then
    source_bookings=$(psql_scalar "$POSTGRES_DB" "SELECT count(*) FROM booking_booking;")
    echo "      Source booking_booking rows: ${source_bookings}"
fi

echo "[2/5] Running scripts/backup.sh..."
backup_args=(--env "$TARGET_ENV" --backup-dir "$BACKUP_DIR")
if [[ "$SKIP_MEDIA" == "true" ]]; then
    backup_args+=(--skip-media)
fi
DOCKER_BIN="$DOCKER_BIN" CONTAINER_NAME="$CONTAINER_NAME" POSTGRES_DB="$POSTGRES_DB" POSTGRES_USER="$POSTGRES_USER" \
    "$SCRIPT_DIR/backup.sh" "${backup_args[@]}"

latest_db_dump=$(ls -t "${BACKUP_DIR}"/backup_*_db.sql.gz 2>/dev/null | head -n 1 || true)
if [[ -z "$latest_db_dump" || ! -s "$latest_db_dump" ]]; then
    echo "[ERROR] Could not locate generated database backup archive in '${BACKUP_DIR}'." >&2
    exit 1
fi
echo "      Verified dump artifact: ${latest_db_dump}"

echo "[3/5] Restoring snapshot into isolated scratch DB '${TARGET_DB}'..."
restore_args=(--db-file "$latest_db_dump" --env "$TARGET_ENV" --target-db "$TARGET_DB")
if [[ "$SKIP_MEDIA" == "true" ]]; then
    restore_args+=(--skip-media)
else
    TEMP_MEDIA_DIR="$(mktemp -d)"
    restore_args+=(--target-media-dir "$TEMP_MEDIA_DIR")
fi
SCRATCH_DB_TOUCHED=true
DOCKER_BIN="$DOCKER_BIN" CONTAINER_NAME="$CONTAINER_NAME" POSTGRES_DB="$POSTGRES_DB" POSTGRES_USER="$POSTGRES_USER" MAINTENANCE_DB="$MAINTENANCE_DB" \
    "$SCRIPT_DIR/restore.sh" "${restore_args[@]}"

echo "[4/5] Asserting table and row-count parity on '${TARGET_DB}'..."
restored_tables=$(psql_scalar "$TARGET_DB" "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")
echo "      Restored public tables: ${restored_tables}"
if [[ "${restored_tables:-0}" -le 0 ]]; then
    echo "[ERROR] Restored database '${TARGET_DB}' has 0 tables." >&2
    exit 1
fi
if [[ "$restored_tables" != "$source_tables" ]]; then
    echo "[ERROR] Table count mismatch: source=${source_tables}, restored=${restored_tables}." >&2
    exit 1
fi

if [[ -n "$source_users" ]]; then
    restored_users=$(psql_scalar "$TARGET_DB" "SELECT count(*) FROM accounts_user;")
    if [[ "$restored_users" != "$source_users" ]]; then
        echo "[ERROR] accounts_user count mismatch: source=${source_users}, restored=${restored_users}." >&2
        exit 1
    fi
    echo "      [OK] accounts_user count matches (${restored_users})."
fi

if [[ -n "$source_bookings" ]]; then
    restored_bookings=$(psql_scalar "$TARGET_DB" "SELECT count(*) FROM booking_booking;")
    if [[ "$restored_bookings" != "$source_bookings" ]]; then
        echo "[ERROR] booking_booking count mismatch: source=${source_bookings}, restored=${restored_bookings}." >&2
        exit 1
    fi
    echo "      [OK] booking_booking count matches (${restored_bookings})."
fi

echo "[5/5] Running Django verification checks against '${TARGET_DB}'..."
if [[ "$SKIP_INTEGRITY_CHECK" != "true" ]]; then
    integrity_args=(--database default)
    if [[ "$SKIP_MEDIA" == "true" ]]; then
        integrity_args+=(--no-check-media)
    fi
    run_django_verify_command verify_database_integrity "${integrity_args[@]}"
else
    echo "      Skipped verify_database_integrity (--skip-integrity-check)."
fi

if [[ "$VERIFY_PR5A" == "true" ]]; then
    run_django_verify_command verify_pr5a_migration --database default
else
    echo "      Skipped verify_pr5a_migration (pre-flight mode; pass --verify-pr5a for post-flight)."
fi

echo "=================================================="
echo "Backup & Restore Verification PASSED"
echo "  Snapshot: ${latest_db_dump}"
echo "  Tables:   ${restored_tables}"
echo "=================================================="
exit 0
