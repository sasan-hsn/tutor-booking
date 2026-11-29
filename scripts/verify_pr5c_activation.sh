#!/usr/bin/env bash
#
# scripts/verify_pr5c_activation.sh - Strictly read-only PR 5C production activation verification wrapper.
#
# Runs:
#   1. python manage.py verify_pr5c_activation --tenant-id=<ID>
#   2. python manage.py reconcile_wallet_balances --tenant-id=<ID>
#
# Compatible with Linux/macOS bash and Windows Git Bash + active venv.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

TARGET_ENV=""
TENANT_ID=""
DOCKER_BIN="${DOCKER_BIN:-docker}"

show_help() {
    cat << 'EOF'
Usage: scripts/verify_pr5c_activation.sh --tenant-id <ID> [OPTIONS]

Strictly read-only verification helper for PR 5C production activation.
Verifies:
  1. docs/legal/terms-of-service.md matches settings.TERMS_CURRENT_VERSION.
  2. The tenant has an ACTIVE PaymentAddress.
  3. Tenant.payments_enabled is True and zero UNPAID bookings remain.
  4. reconcile_wallet_balances reports zero mathematical drift.

Options:
  --tenant-id <ID>          Target Tenant primary key (required)
  -e, --env <prod|local>    Execution environment (default: auto-detected)
  -h, --help                Display this help message and exit

Environment Variables:
  PYTHON_BIN                Explicit Python executable override (local mode)
  DOCKER_BIN                Docker binary override (prod mode, default: docker)
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --tenant-id)
            if [[ -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                echo "[ERROR] Option '$1' requires a numeric tenant ID." >&2
                exit 1
            fi
            TENANT_ID="$2"
            shift 2
            ;;
        --tenant-id=*)
            TENANT_ID="${1#*=}"
            shift 1
            ;;
        -e|--env)
            if [[ -z "${2:-}" || "${2:0:1}" == "-" ]]; then
                echo "[ERROR] Option '$1' requires 'prod' or 'local'." >&2
                exit 1
            fi
            TARGET_ENV="$2"
            shift 2
            ;;
        --env=*)
            TARGET_ENV="${1#*=}"
            shift 1
            ;;
        -h|--help)
            show_help
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown option: $1" >&2
            show_help >&2
            exit 1
            ;;
    esac
done

if [[ -z "$TENANT_ID" || ! "$TENANT_ID" =~ ^[0-9]+$ ]]; then
    echo "[ERROR] --tenant-id must be a positive integer." >&2
    exit 1
fi

if [[ -z "$TARGET_ENV" ]]; then
    if [[ -f "$PROJECT_ROOT/.env.prod" && ! -f "$PROJECT_ROOT/.env" ]]; then
        TARGET_ENV="prod"
    else
        TARGET_ENV="local"
    fi
fi

if [[ "$TARGET_ENV" != "prod" && "$TARGET_ENV" != "local" ]]; then
    echo "[ERROR] Unsupported environment '${TARGET_ENV}'. Use 'prod' or 'local'." >&2
    exit 1
fi

resolve_local_python() {
    if [[ -n "${PYTHON_BIN:-}" ]]; then
        echo "$PYTHON_BIN"
        return 0
    fi
    if [[ -n "${VIRTUAL_ENV:-}" ]]; then
        if [[ -x "${VIRTUAL_ENV}/Scripts/python.exe" ]]; then
            echo "${VIRTUAL_ENV}/Scripts/python.exe"
            return 0
        fi
        if [[ -x "${VIRTUAL_ENV}/bin/python" ]]; then
            echo "${VIRTUAL_ENV}/bin/python"
            return 0
        fi
    fi
    for candidate in \
        "$PROJECT_ROOT/venv/Scripts/python.exe" \
        "$PROJECT_ROOT/venv/bin/python" \
        "$PROJECT_ROOT/.venv/Scripts/python.exe" \
        "$PROJECT_ROOT/.venv/bin/python"
    do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    if command -v python3 &>/dev/null; then
        command -v python3
        return 0
    fi
    if command -v python &>/dev/null; then
        command -v python
        return 0
    fi
    echo "[ERROR] No Python interpreter found. Activate venv or set PYTHON_BIN." >&2
    return 1
}

run_manage() {
    if [[ "$TARGET_ENV" == "prod" ]]; then
        "$DOCKER_BIN" compose -f "$PROJECT_ROOT/docker-compose.prod.yml" run --rm --no-deps web python manage.py "$@"
    else
        local py_bin
        py_bin=$(resolve_local_python)
        "$py_bin" "$PROJECT_ROOT/manage.py" "$@"
    fi
}

echo "=================================================="
echo "PR 5C Read-Only Activation Verification"
echo "  Environment: ${TARGET_ENV}"
echo "  Tenant ID:   ${TENANT_ID}"
echo "=================================================="

echo "[1/2] Running verify_pr5c_activation..."
run_manage verify_pr5c_activation --tenant-id "$TENANT_ID"

echo "[2/2] Running reconcile_wallet_balances..."
run_manage reconcile_wallet_balances --tenant-id "$TENANT_ID"

echo "PR 5C Read-Only Verification Completed Successfully."
