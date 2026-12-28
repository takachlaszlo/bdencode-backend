#!/usr/bin/env bash
set -Eeuo pipefail

umask 027

if [[ "$(id -u)" -eq 0 ]]; then
    echo "Run this installer as the target account (for example accofil), not as root." >&2
    echo "It will use sudo only for packages and system configuration." >&2
    exit 2
fi

task_user="$(id -un)"
task_uid="$(id -u)"
task_group="$(id -gn)"
task_home="$(getent passwd "$task_user" | cut -d: -f6)"
credential_directory="$task_home/.config/bdencode"
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
install_transaction_source="$repo_root/install/install_transaction.py"
installer_apt_lock=/run/lock/bdencode-installer-apt.lock
data_root="${BDENCODE_DATA_ROOT:-$task_home/encode}"
source_root="${BDENCODE_SOURCE_ROOT:-$task_home/storage}"
app_root="$data_root/app"
frontend_dist="$repo_root/frontend/dist"
frontend_root=/var/www/bdencode
release_id="$(date -u +%Y%m%dT%H%M%SZ)-$$"
release_root="$app_root/releases/$release_id"
tool_release="$app_root/tools/releases/$release_id"
frontend_release="$frontend_root/releases/$release_id"
tool_config="$tool_release/config"
logical_cpus="$(getconf _NPROCESSORS_ONLN)"
cpu_percent="${BDENCODE_CPU_PERCENT:-80}"

if [[ ! "$cpu_percent" =~ ^[0-9]+$ ]] || ((cpu_percent < 1 || cpu_percent > 100)); then
    echo "BDENCODE_CPU_PERCENT must be an integer between 1 and 100" >&2
    exit 2
fi
cpu_quota="$((logical_cpus * cpu_percent))%"

if [[ ! -r /etc/os-release ]]; then
    echo "Cannot identify the Linux distribution: /etc/os-release is missing" >&2
    exit 2
fi
# shellcheck disable=SC1091
. /etc/os-release
if [[ "${ID:-}" != "debian" ]]; then
    echo "BDEncode requires Debian (detected: ${ID:-unknown})" >&2
    exit 2
fi
case "${VERSION_CODENAME:-}" in
    bookworm|trixie) media_suite="$VERSION_CODENAME" ;;
    *)
        echo "Unsupported Debian release: ${VERSION_CODENAME:-unknown}; expected bookworm or trixie" >&2
        exit 2
        ;;
esac

assert_path_components_without_symlinks() {
    local candidate="$1"
    local component current=/
    local -a components
    if [[ "$candidate" != /* ]]; then
        echo "Credential directory must be absolute: $candidate" >&2
        return 1
    fi
    IFS=/ read -r -a components <<<"${candidate#/}"
    for component in "${components[@]}"; do
        [[ -n "$component" ]] || continue
        current="${current%/}/$component"
        if [[ -L "$current" ]]; then
            echo "Credential path may not contain symlinks: $current" >&2
            return 1
        fi
        [[ -e "$current" ]] || break
    done
}

unit_should_run() {
    local active_state
    active_state="$(sudo systemctl show --property=ActiveState --value "$1")"
    case "$active_state" in
        active|reloading|activating|deactivating) return 0 ;;
        *) return 1 ;;
    esac
}

pause_apt_timers() {
    local unit service_state
    for unit in apt-daily.timer apt-daily-upgrade.timer; do
        if unit_should_run "$unit"; then
            sudo systemctl stop "$unit"
        fi
    done
    for unit in apt-daily.service apt-daily-upgrade.service; do
        for _attempt in {1..120}; do
            service_state="$(sudo systemctl show --property=ActiveState --value "$unit")"
            case "$service_state" in
                inactive|failed) break ;;
                *) sleep 1 ;;
            esac
        done
        service_state="$(sudo systemctl show --property=ActiveState --value "$unit")"
        case "$service_state" in
            inactive|failed) ;;
            *)
                echo "Timed out waiting for $unit; installation deferred" >&2
                return 1
                ;;
        esac
    done
}

recover_stale_update() {
    local runtime_status apt_status emergency_id previous_tools
    local emergency_api=0 emergency_worker=0
    local emergency_apt_daily=0 emergency_apt_upgrade=0
    runtime_status="$(sudo /usr/local/libexec/bdencode-update-runtime status)"
    apt_status="$(sudo /usr/local/libexec/bdencode-apt-transaction status)"
    if [[ "$runtime_status" != *'"active": true'* && \
        "$apt_status" == *'"active": true'* ]]; then
        emergency_id="$(python3 -c \
            'import json,sys; print(json.loads(sys.stdin.read())["transaction_id"])' \
            <<<"$apt_status")"
        unit_should_run bdencode-api.service && emergency_api=1
        unit_should_run bdencode-worker.service && emergency_worker=1
        unit_should_run apt-daily.timer && emergency_apt_daily=1
        unit_should_run apt-daily-upgrade.timer && emergency_apt_upgrade=1
        previous_tools="$(readlink -f "$app_root/tools/current" 2>/dev/null || true)"
        if [[ -z "$previous_tools" ]]; then
            echo "Cannot recover APT without a current tool release" >&2
            return 1
        fi
        sudo /usr/local/libexec/bdencode-update-runtime begin \
            --release-id "$emergency_id" \
            --data-root "$data_root" \
            --task-user "$task_user" \
            --previous-tools "$previous_tools" \
            --api-active "$emergency_api" \
            --worker-active "$emergency_worker" \
            --apt-daily-active "$emergency_apt_daily" \
            --apt-upgrade-active "$emergency_apt_upgrade"
        sudo /usr/local/libexec/bdencode-update-runtime apt-prepared
        runtime_status="$(sudo /usr/local/libexec/bdencode-update-runtime status)"
    fi
    if [[ "$runtime_status" == *'"active": true'* ]]; then
        pause_apt_timers
        sudo /usr/local/libexec/bdencode-update-runtime recover --restore-runtime
    elif [[ "$apt_status" == *'"active": true'* ]]; then
        echo "APT recovery is active without a runtime recovery journal" >&2
        return 1
    fi
}

if [[ -z "$task_home" || "$task_home" == "/" || "$data_root" == "/" ]]; then
    echo "Refusing an unsafe home/data path" >&2
    exit 2
fi
if [[ ! -d "$source_root" ]]; then
    echo "Source root does not exist: $source_root" >&2
    exit 2
fi
if [[ ! -d "$frontend_dist" || ! -s "$frontend_dist/index.html" ]]; then
    echo "Missing prebuilt frontend release: $frontend_dist/index.html" >&2
    echo "Build and commit frontend/dist before running the server installer." >&2
    exit 2
fi
frontend_invalid=""
if ! frontend_invalid="$(
    find "$frontend_dist" -mindepth 1 ! -type d ! -type f -print -quit
)"; then
    echo "Could not validate frontend dist" >&2
    exit 2
fi
if [[ -n "$frontend_invalid" ]]; then
    echo "Frontend dist may contain only regular files and directories" >&2
    exit 2
fi
if ! grep -Fq '/encoder/' "$frontend_dist/index.html"; then
    echo "Frontend dist was not built for the required /encoder/ base path" >&2
    exit 2
fi

install -d -m 0750 \
    "$data_root" "$data_root/state" "$data_root/state/backups" \
    "$data_root/state/overrides" "$data_root/jobs" "$data_root/completed" \
    "$data_root/release-kits" "$data_root/seeding" "$data_root/cache" "$data_root/cache/build" \
    "$data_root/updates" "$app_root/releases" \
    "$app_root/tools/releases"
assert_path_components_without_symlinks "$credential_directory"
install -d -m 0700 "$credential_directory"
if [[ ! -d "$credential_directory" || -L "$credential_directory" || \
    "$(stat -c %u -- "$credential_directory")" != "$task_uid" || \
    "$(stat -c %a -- "$credential_directory")" != 700 ]]; then
    echo "Credential directory must be owned by $task_user with mode 0700" >&2
    exit 2
fi

exec 9>"$data_root/state/deployment.lock"
flock -x 9

# An interrupted earlier installer may have left new pointers and only part of
# its host configuration. Restore its fixed-target snapshot before consulting
# the daily-update journal or recording this run's service state.
stale_install_status="$(sudo python3 "$install_transaction_source" status)"
if [[ "$stale_install_status" == *'"active": true'* ]]; then
    sudo python3 "$install_transaction_source" recover
    sudo systemctl daemon-reload
    if command -v nginx >/dev/null; then
        sudo nginx -t
        if sudo systemctl is-active --quiet nginx.service; then
            sudo systemctl reload nginx.service
        fi
    fi
fi

api_was_active=0
worker_was_active=0
timer_was_active=0
apt_daily_was_active=0
apt_upgrade_was_active=0
api_was_enabled=0
worker_was_enabled=0
timer_was_enabled=0
apt_daily_was_enabled=0
apt_upgrade_was_enabled=0
succeeded=0
install_txn_started=0
api_stopped_for_check=0

finish() {
    local status=$?
    local recovery_failed=0
    trap - EXIT
    set +e
    if [[ "$succeeded" -ne 1 ]]; then
        if [[ "$install_txn_started" -eq 1 ]]; then
            if ! sudo python3 "$install_transaction_source" recover; then
                recovery_failed=1
            fi
        elif [[ "$api_stopped_for_check" -eq 1 && "$api_was_active" -eq 1 ]]; then
            sudo systemctl start bdencode-api.service || recovery_failed=1
        fi
        if [[ "$recovery_failed" -eq 0 ]]; then
            sudo systemctl daemon-reload || recovery_failed=1
            if command -v nginx >/dev/null; then
                sudo nginx -t || recovery_failed=1
                if [[ "$recovery_failed" -eq 0 ]] && \
                    sudo systemctl is-active --quiet nginx.service; then
                    sudo systemctl reload nginx.service || recovery_failed=1
                fi
            fi
        fi
        if [[ "$recovery_failed" -ne 0 ]]; then
            status=1
            echo "Installer rollback requires manual recovery; services remain stopped." >&2
        fi
    fi
    exit "$status"
}

atomic_root_install() {
    local source="$1" destination="$2" mode="$3"
    local temporary="${destination}.new-${release_id}"
    sudo install -m "$mode" "$source" "$temporary"
    sudo sync -f "$temporary"
    sudo mv -Tf "$temporary" "$destination"
    sudo sync -f "$(dirname "$destination")"
}

render_unit_atomic() {
    local source="$1" destination="$2"
    local temporary="${destination}.new-${release_id}"
    sudo sed \
        -e "s|@USER@|$task_user|g" \
        -e "s|@GROUP@|$task_group|g" \
        -e "s|@DATA_ROOT@|$data_root|g" \
        -e "s|@SOURCE_ROOT@|$source_root|g" \
        -e "s|@APP_ROOT@|$app_root|g" \
        -e "s|@CPU_QUOTA@|$cpu_quota|g" \
        -e "s|@CREDENTIAL_DIR@|$credential_directory|g" \
        "$source" | sudo tee "$temporary" >/dev/null
    sudo chmod 0644 "$temporary"
    sudo sync -f "$temporary"
    sudo mv -Tf "$temporary" "$destination"
    sudo sync -f "$(dirname "$destination")"
}

wait_for_api() {
    for _attempt in {1..20}; do
        # A systemd már "active" állapotot jelezhet, miközben az ASGI szerver
        # még nem kezdett figyelni. A köztes connection-refused válaszok ezért
        # várhatóak, és nem szabad őket telepítési hibaként kiírni. A hívó csak
        # a teljes, tíz másodperces várakozás sikertelenségét jelenti hibának.
        if curl --fail --silent --max-time 2 \
            http://127.0.0.1:8796/api/v1/health >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

queue_is_install_safe() {
    local queue_command queue_help queue_output queue_status safe_pause_cli
    local -a queue_args
    queue_command="$app_root/current/venv/bin/bdencode"
    safe_pause_cli=0

    # The first deployment of the install-safe pause flag necessarily invokes
    # a previous release. Detect support without opening the database, then keep
    # the compatibility path fail-closed and restricted to exact durable pause
    # results from the old CLI.
    if ! queue_help="$("$queue_command" queue-idle --help 2>&1)"; then
        echo "Unable to inspect the installed queue-idle command" >&2
        return 1
    fi
    queue_args=(queue-idle)
    if [[ "$queue_help" == *"--allow-install-safe-pause"* ]]; then
        queue_args+=(--allow-install-safe-pause)
        safe_pause_cli=1
    elif [[ "$queue_help" == *"--allow-review"* ]]; then
        queue_args+=(--allow-review)
    fi

    queue_status=0
    queue_output="$(
        env \
            BDENCODE_CONFIG=/etc/bdencode/config.toml \
            PATH="$app_root/tools/current/bin:$app_root/current/venv/bin:/usr/local/bin:/usr/bin:/bin" \
            XDG_CACHE_HOME="$data_root/cache" \
            XDG_CONFIG_HOME="$app_root/tools/current/config" \
            "$queue_command" "${queue_args[@]}" 2>&1
    )" || queue_status=$?
    if [[ -n "$queue_output" ]]; then
        printf '%s\n' "$queue_output" >&2
    fi
    if [[ "$queue_status" -eq 0 ]]; then
        return 0
    fi
    if [[ "$safe_pause_cli" -eq 0 && "$queue_status" -eq 3 && \
        "$queue_output" =~ ^busy:\ [^[:space:]]+\ (AWAITING_SELECTION|UPLOAD_FAILED)$ ]]; then
        echo "Legacy queue gate accepted the persisted install-safe pause" >&2
        return 0
    fi
    return "$queue_status"
}
trap finish EXIT

# Publish a stable, atomically replaced recovery bootstrap before any pointer
# or host-file mutation. These files deliberately remain outside rollback so a
# second outage can always resume the same journal format.
sudo install -d -m 0755 /etc/systemd/system /usr/local/libexec /var/lib/bdencode \
    /etc/systemd/system/bdencode-update.service.d \
    /etc/systemd/system/bdencode-api.service.d \
    /etc/systemd/system/bdencode-worker.service.d
atomic_root_install "$repo_root/install/install_transaction.py" \
    /usr/local/libexec/bdencode-install-transaction 0755
atomic_root_install "$repo_root/install/apt_transaction.py" \
    /usr/local/libexec/bdencode-apt-transaction 0755
atomic_root_install "$repo_root/install/apt_transaction.py" \
    /usr/local/libexec/bdencode-apt-guard 0755
atomic_root_install "$repo_root/install/update_runtime.py" \
    /usr/local/libexec/bdencode-update-runtime 0755
atomic_root_install "$repo_root/install/update-recover.sh" \
    /usr/local/libexec/bdencode-update-recover 0755
atomic_root_install "$repo_root/install/recovery-check.sh" \
    /usr/local/libexec/bdencode-recovery-check 0755
render_unit_atomic "$repo_root/deploy/systemd/bdencode-update-recovery.service.in" \
    /etc/systemd/system/bdencode-update-recovery.service
atomic_root_install "$repo_root/deploy/systemd/bdencode-update-preflight.conf" \
    /etc/systemd/system/bdencode-update.service.d/bdencode-recovery.conf 0644
render_unit_atomic "$repo_root/deploy/systemd/bdencode-runtime-recovery.conf.in" \
    /etc/systemd/system/bdencode-api.service.d/bdencode-recovery.conf
render_unit_atomic "$repo_root/deploy/systemd/bdencode-runtime-recovery.conf.in" \
    /etc/systemd/system/bdencode-worker.service.d/bdencode-recovery.conf
render_unit_atomic "$repo_root/deploy/systemd/bdencode-install-recovery.service.in" \
    /etc/systemd/system/bdencode-install-recovery.service
atomic_root_install "$repo_root/deploy/systemd/bdencode-install-recovery.path" \
    /etc/systemd/system/bdencode-install-recovery.path 0644
# The web UI's CPU policy (day share, night window) reaches the worker through
# a root helper started by a path unit on every save and a five-minute timer.
# Like the recovery units it stays outside the rollback snapshot: an older
# release simply never writes the policy file.
atomic_root_install "$repo_root/install/cpu_policy.py" \
    /usr/local/libexec/bdencode-cpu-policy 0755
render_unit_atomic "$repo_root/deploy/systemd/bdencode-cpu-policy.service.in" \
    /etc/systemd/system/bdencode-cpu-policy.service
render_unit_atomic "$repo_root/deploy/systemd/bdencode-cpu-policy.path.in" \
    /etc/systemd/system/bdencode-cpu-policy.path
atomic_root_install "$repo_root/deploy/systemd/bdencode-cpu-policy.timer" \
    /etc/systemd/system/bdencode-cpu-policy.timer 0644
# A worker left stopped by a passing ExecCondition failure (a full disk) is
# started again by a two-minute timer; the condition still guards updates.
atomic_root_install "$repo_root/install/worker_ensure.sh" \
    /usr/local/libexec/bdencode-worker-ensure 0755
atomic_root_install "$repo_root/deploy/systemd/bdencode-worker-ensure.service" \
    /etc/systemd/system/bdencode-worker-ensure.service 0644
atomic_root_install "$repo_root/deploy/systemd/bdencode-worker-ensure.timer" \
    /etc/systemd/system/bdencode-worker-ensure.timer 0644
# API keys typed on the System page reach the encrypted credential store
# through a root helper started by a path unit on the API's runtime directory.
atomic_root_install "$repo_root/install/credentials_helper.py" \
    /usr/local/libexec/bdencode-credentials 0755
render_unit_atomic "$repo_root/deploy/systemd/bdencode-credentials.service.in" \
    /etc/systemd/system/bdencode-credentials.service
render_unit_atomic "$repo_root/deploy/systemd/bdencode-credentials.path.in" \
    /etc/systemd/system/bdencode-credentials.path
sudo systemctl daemon-reload
sudo systemctl enable bdencode-update-recovery.service \
    bdencode-install-recovery.path bdencode-cpu-policy.path bdencode-cpu-policy.timer \
    bdencode-credentials.path bdencode-worker-ensure.timer
sudo systemctl restart bdencode-install-recovery.path
sudo systemctl is-active --quiet bdencode-install-recovery.path
sudo systemctl restart bdencode-cpu-policy.path bdencode-cpu-policy.timer \
    bdencode-credentials.path bdencode-worker-ensure.timer

# Finish an interrupted daily transaction before recording the service state
# this installation must preserve. APT oneshots are always allowed to finish.
recover_stale_update

# Record the live queue database before the transaction starts.  The actual
# SQLite backup is deliberately delayed until the API and worker are stopped;
# install_transaction's PREPARED barrier then guarantees that a v1 -> v2
# migration can be rolled back together with the previous backend pointer.
database_path="$data_root/state/encoder.sqlite3"
if sudo test -f /etc/bdencode/config.toml; then
    configured_database_path="$(sudo python3 -c \
        'import sys,tomllib; d=tomllib.load(open(sys.argv[1],"rb")); s=d.get("bdencode",d); print(s.get("database_path") or "")' \
        /etc/bdencode/config.toml)"
    if [[ -n "$configured_database_path" ]]; then
        if [[ "$configured_database_path" == /* ]]; then
            database_path="$configured_database_path"
        else
            database_path="$data_root/$configured_database_path"
        fi
    fi
fi

unit_should_run bdencode-api.service && api_was_active=1
unit_should_run bdencode-worker.service && worker_was_active=1
unit_should_run bdencode-update.timer && timer_was_active=1
unit_should_run apt-daily.timer && apt_daily_was_active=1
unit_should_run apt-daily-upgrade.timer && apt_upgrade_was_active=1
sudo systemctl is-enabled --quiet bdencode-api.service && api_was_enabled=1
sudo systemctl is-enabled --quiet bdencode-worker.service && worker_was_enabled=1
sudo systemctl is-enabled --quiet bdencode-update.timer && timer_was_enabled=1
sudo systemctl is-enabled --quiet apt-daily.timer && apt_daily_was_enabled=1
sudo systemctl is-enabled --quiet apt-daily-upgrade.timer && apt_upgrade_was_enabled=1

sudo /usr/local/libexec/bdencode-install-transaction begin \
    --transaction-id "$release_id" --app-root "$app_root" \
    --database-path "$database_path" \
    --api-active "$api_was_active" --api-enabled "$api_was_enabled" \
    --worker-active "$worker_was_active" --worker-enabled "$worker_was_enabled" \
    --timer-active "$timer_was_active" --timer-enabled "$timer_was_enabled" \
    --apt-daily-active "$apt_daily_was_active" \
    --apt-daily-enabled "$apt_daily_was_enabled" \
    --apt-upgrade-active "$apt_upgrade_was_active" \
    --apt-upgrade-enabled "$apt_upgrade_was_enabled"
install_txn_started=1
sudo systemctl stop bdencode-update.timer || true
# A timer race may have queued the update preflight on our deployment lock.
# Queue its cancellation without waiting for ExecStopPost, which deliberately
# needs the same lock and would otherwise deadlock the installer. The unattended
# release update runs this very installer from bdencode-update.service, and
# stopping that unit would terminate the installer with it.
if [[ "${BDENCODE_UNATTENDED_UPDATE:-0}" != 1 ]]; then
    sudo systemctl --no-block stop bdencode-update.service || true
fi

# The state-restoration decision is now durable. Close the administrative API
# before checking the queue; the worker cannot claim while fd 9 is exclusive.
if [[ "$api_was_active" -eq 1 ]]; then
    sudo systemctl stop bdencode-api.service
    api_stopped_for_check=1
fi
if [[ -x "$app_root/current/venv/bin/bdencode" ]]; then
    set +e
    queue_is_install_safe
    idle_status=$?
    set -e
    if [[ "$idle_status" -eq 3 ]]; then
        echo "The encode queue is active; installation was deferred without changing it." >&2
        exit 3
    fi
    if [[ "$idle_status" -ne 0 ]]; then
        echo "Unable to verify the existing queue state (exit=$idle_status)." >&2
        exit "$idle_status"
    fi
fi
if [[ "$worker_was_active" -eq 1 ]]; then
    sudo systemctl stop bdencode-worker.service
fi
worker_state="$(sudo systemctl show --property=ActiveState --value bdencode-worker.service)"
case "$worker_state" in
    inactive|failed) ;;
    *)
        echo "Worker did not stop before installation mutation: $worker_state" >&2
        exit 1
        ;;
esac
pause_apt_timers
sudo /usr/local/libexec/bdencode-install-transaction prepare

# The installed CLI above must inspect the queue with the configuration format
# it was shipped with.  Once the worker is stopped and PREPARED has made the
# old configuration rollbackable, upgrade that configuration before the new
# release is built or tested.  The later call remains the idempotent first-
# install/finalization path.
if sudo test -f /etc/bdencode/config.toml; then
    sudo python3 "$repo_root/install/config_upgrade.py" \
        /etc/bdencode/config.toml \
        --release-profiles-path /etc/bdencode/release-profiles.json
fi

# Publish the media pin and APT recovery gates before invoking apt-get. They
# are mutable installer targets, so a later failure restores their snapshot.
sudo install -d -m 0755 /etc/bdencode /etc/apt/preferences.d \
    /etc/systemd/system/apt-daily.service.d \
    /etc/systemd/system/apt-daily-upgrade.service.d
sudo install -d -m 0711 /var/lib/bdencode/apt-transactions
rendered_media_sources="$(mktemp)"
sed "s|@SUITE@|$media_suite|g" \
    "$repo_root/install/media-apt.sources.list" >"$rendered_media_sources"
if grep -Fq '@SUITE@' "$rendered_media_sources"; then
    echo "Media APT source template was not fully rendered" >&2
    rm -f -- "$rendered_media_sources"
    exit 1
fi
atomic_root_install "$rendered_media_sources" \
    /etc/bdencode/media-apt.sources.list 0644
rm -f -- "$rendered_media_sources"
atomic_root_install "$repo_root/install/bdencode-media.pref" \
    /etc/apt/preferences.d/bdencode-media 0644
for apt_unit in apt-daily.service apt-daily-upgrade.service; do
    atomic_root_install "$repo_root/deploy/systemd/bdencode-apt-recovery.conf" \
        "/etc/systemd/system/$apt_unit.d/bdencode-recovery.conf" 0644
done
sudo systemctl daemon-reload

sudo flock -x "$installer_apt_lock" apt-get update
sudo flock -x "$installer_apt_lock" apt-get \
    -o Dir::Etc::preferences=/dev/null \
    -o Dir::Etc::preferencesparts=/dev/null \
    install -y --no-install-recommends --no-upgrade \
    build-essential ca-certificates curl ffmpeg fonts-dejavu-core git libbluray-bin libbluray-dev \
    dpkg-repack man-db mediainfo lsdvd meson mkvtoolnix mesa-vulkan-drivers nasm ninja-build openssh-client p7zip-full pkg-config \
    python3-pip python3-venv sqlite3 tesseract-ocr tesseract-ocr-eng tesseract-ocr-hun \
    util-linux x264 x265 xxd

python3 -m venv "$release_root/venv"
"$release_root/venv/bin/python" -m pip install --disable-pip-version-check --upgrade pip wheel
"$release_root/venv/bin/python" -m pip install --disable-pip-version-check "$repo_root[test,language]"
# The installer itself accepts BDENCODE_DATA_ROOT and related runtime
# overrides.  The test suite creates isolated temporary configurations, so
# allowing those values to leak into pytest would make CLI tests open the live
# deployment database instead of their temporary database.
env \
    -u BDENCODE_CONFIG \
    -u BDENCODE_CONFIG_PATH \
    -u BDENCODE_DATA_ROOT \
    -u BDENCODE_DATABASE_PATH \
    -u BDENCODE_DB_PATH \
    -u BDENCODE_SOURCE_ROOT \
    -u BDENCODE_SOURCE_ROOTS \
    -u BDENCODE_CPU_PERCENT \
    -u BDENCODE_CPU_LIMIT_PERCENT \
    -u BDENCODE_BIND_HOST \
    -u BDENCODE_BIND_PORT \
    -u BDENCODE_API_ROOT_PATH \
    -u BDENCODE_RELEASE_PROFILES_PATH \
    -u BDENCODE_WORKER_POLL_SECONDS \
    -u BDENCODE_COMPARISON_PAIR_COUNT \
    -u BDENCODE_COMPARISON_FRAMES_PER_TYPE \
    -u BDENCODE_AI_MODEL \
    -u BDENCODE_AI_TIMEOUT_SECONDS \
    -u BDENCODE_BACKUP_INTERVAL_HOURS \
    -u BDENCODE_BACKUP_KEEP_SCHEDULED \
    -u BDENCODE_SOURCE_STAGING \
    -u BDENCODE_CROP_HWACCEL \
    -u BDENCODE_SOURCE_FILTER \
    -u BDENCODE_LOG_LEVEL \
    "$release_root/venv/bin/python" -m pytest -q "$repo_root/tests"

# Current VapourSynth and BestSource require Python >=3.12. uv installs a
# dedicated managed interpreter without replacing Debian's system Python.
"$release_root/venv/bin/python" -m pip install --disable-pip-version-check "uv>=0.8,<1"
export UV_PYTHON_INSTALL_DIR="$tool_release/.python"
export UV_CACHE_DIR="$data_root/cache/uv"
"$release_root/venv/bin/uv" python install --no-bin --upgrade 3.12
"$release_root/venv/bin/uv" venv --allow-existing --managed-python \
    --no-python-downloads --python 3.12 "$tool_release"
"$release_root/venv/bin/uv" pip install --python "$tool_release/bin/python" \
    --requirement "$repo_root/tools/requirements-vapoursynth.lock"
install -d -m 0750 "$tool_config"
XDG_CONFIG_HOME="$tool_config" "$tool_release/bin/vapoursynth" config
XDG_CONFIG_HOME="$tool_config" "$tool_release/bin/vspipe" --version
XDG_CONFIG_HOME="$tool_config" "$tool_release/bin/python" -c \
    'from vapoursynth import core; assert all(hasattr(core,n) for n in ("bs","lsmas","bwdif","vivtc","placebo","resize"))'

# Keep the native scanner inside the immutable tool release.  It still uses
# Debian's libbluray, whose complete package transaction is now rollbackable.
make -C "$repo_root/native" \
    REPRO_CFLAGS="-g0 -ffile-prefix-map=$repo_root/native=." clean all
make -C "$repo_root/native" install PREFIX="$tool_release"
install -d -m 0750 "$release_root/native"
install -m 0644 "$repo_root/native/Makefile" "$repo_root/native/libbluray_scan.c" \
    "$release_root/native/"
test -f "$release_root/native/Makefile"
test -f "$release_root/native/libbluray_scan.c"

# Official standalone VMAF avoids replacing Debian FFmpeg. The exact upstream
# commit is pinned; the installed CLI is statically linked and reads aligned
# Y4M named pipes without materializing raw video.
vmaf_commit="6375a4be62fd2673bba2c356b26867d8af01a685"
vmaf_source="$data_root/cache/build/vmaf-$release_id"
git clone --filter=blob:none --no-checkout https://github.com/Netflix/vmaf.git "$vmaf_source"
git -C "$vmaf_source" checkout --detach "$vmaf_commit"
test "$(git -C "$vmaf_source" rev-parse HEAD)" = "$vmaf_commit"
meson setup --buildtype release --default-library=static --prefix "$tool_release/vmaf" \
    "$vmaf_source/libvmaf/build" "$vmaf_source/libvmaf"
ninja -C "$vmaf_source/libvmaf/build"
ninja -C "$vmaf_source/libvmaf/build" test
ninja -C "$vmaf_source/libvmaf/build" install
# The library is installed into the tool release; the source tree is not needed.
rm -rf -- "$vmaf_source"
ln -s "$tool_release/vmaf/bin/vmaf" "$tool_release/bin/vmaf"
"$tool_release/bin/vmaf" --version

# Metadata tools for the opt-in dynamic HDR retention (Dolby Vision and HDR10+). The exact upstream
# releases and their SHA-256 are pinned. The feature is optional, so an offline host, an unsupported
# CPU or a digest mismatch leaves it unavailable (bdencode doctor says so) instead of failing the install.
install_optional_release_tool() {
    local name="$1" version="$2" sha256="$3" archive="$4" url="$5"
    local work="$data_root/cache/build/$name-$release_id"
    if [[ "$(uname -m)" == x86_64 ]] \
        && install -d -m 0700 "$work" \
        && curl -fsSL --retry 3 --max-time 300 -o "$work/$archive" "$url" \
        && echo "$sha256  $work/$archive" | sha256sum --check --quiet - \
        && tar -xzf "$work/$archive" -C "$work" \
        && install -m 0755 "$work/$name" "$tool_release/bin/$name" \
        && "$tool_release/bin/$name" --version; then
        :
    else
        rm -f -- "$tool_release/bin/$name"
        echo "WARNING: $name $version was not installed; the dynamic HDR retention that needs it stays unavailable." >&2
    fi
    rm -rf -- "$work"
}
install_optional_release_tool dovi_tool 2.3.4 \
    1844258e13c26607b32224bf1fa82b595d3b35949f5467405fda560daad32b3f \
    dovi_tool-2.3.4-x86_64-unknown-linux-musl.tar.gz \
    https://github.com/quietvoid/dovi_tool/releases/download/2.3.4/dovi_tool-2.3.4-x86_64-unknown-linux-musl.tar.gz
install_optional_release_tool hdr10plus_tool 1.7.2 \
    06385f37a639d61ba21d4be3150c863846933bc3b58110e094d8fc8f1c2249f2 \
    hdr10plus_tool-1.7.2-x86_64-unknown-linux-musl.tar.gz \
    https://github.com/quietvoid/hdr10plus_tool/releases/download/1.7.2/hdr10plus_tool-1.7.2-x86_64-unknown-linux-musl.tar.gz

# eac3to 3.36, the demuxer of Aither's remux guide (a personal remux must
# carry its log), with the wrapper that runs it under Wine.  Wine itself
# (wine, wine64, wine32:i386) is an operator prerequisite: enabling the i386
# architecture is outside this installer's rollback.  Without either the
# remux mode stays unavailable and bdencode doctor says so.  The pinned
# archive is cached, so an update does not depend on madshi.net.
install_optional_eac3to() {
    local sha256=e7977cf3e87310619986b3d1d30385f66b297b189594ead3d6518b0673c05905
    local cache="$data_root/cache/tools/eac3to-3.36-$sha256.zip"
    local work="$data_root/cache/build/eac3to-$release_id"
    if install -d -m 0700 "$data_root/cache/tools" "$work" \
        && { { [[ -f "$cache" ]] && echo "$sha256  $cache" | sha256sum --check --quiet -; } \
            || { curl -fsSL --retry 3 --max-time 300 -o "$work/eac3to.zip" http://madshi.net/eac3to.zip \
                && echo "$sha256  $work/eac3to.zip" | sha256sum --check --quiet - \
                && mv -f -- "$work/eac3to.zip" "$cache"; }; } \
        && python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' \
            "$cache" "$work" \
        && test -f "$work/eac3to/eac3to.exe" \
        && install -d -m 0755 "$tool_release/lib" \
        && rm -rf -- "$tool_release/lib/eac3to" \
        && cp -R -- "$work/eac3to" "$tool_release/lib/eac3to" \
        && install -m 0755 "$repo_root/install/bdencode-eac3to" "$tool_release/bin/bdencode-eac3to"; then
        :
    else
        rm -rf -- "$tool_release/lib/eac3to" "$tool_release/bin/bdencode-eac3to"
        echo "WARNING: eac3to was not installed; the remux mode stays unavailable." >&2
    fi
    rm -rf -- "$work"
}
install_optional_eac3to

# Publish immutable, root-owned static assets outside the private encode tree.
# The current web pointer is part of the durable installer snapshot, so a crash
# after activation restores the frontend together with backend/tool pointers.
sudo install -d -m 0755 "$frontend_root" "$frontend_root/releases"
if sudo test -e "$frontend_release" || sudo test -L "$frontend_release"; then
    echo "Frontend release already exists: $frontend_release" >&2
    exit 1
fi
sudo install -d -m 0755 "$frontend_release" "$frontend_release/encoder"
sudo cp -a "$frontend_dist/." "$frontend_release/encoder/"
frontend_invalid=""
if ! frontend_invalid="$(
    sudo find "$frontend_release" -mindepth 1 ! -type d ! -type f -print -quit
)"; then
    echo "Could not validate published frontend" >&2
    exit 1
fi
if [[ -n "$frontend_invalid" ]]; then
    echo "Published frontend contains an unsafe filesystem object" >&2
    exit 1
fi
sudo chown -R root:root "$frontend_release"
sudo find "$frontend_release" -type d -exec chmod 0755 {} +
sudo find "$frontend_release" -type f -exec chmod 0644 {} +
sudo test ! -L "$frontend_release/encoder/index.html"
sudo test -s "$frontend_release/encoder/index.html"
sudo diff -qr "$frontend_dist" "$frontend_release/encoder"
sudo sync -f "$frontend_release"

ln -sfn "$release_root" "$app_root/.current-new"
mv -Tf "$app_root/.current-new" "$app_root/current"
ln -sfn "$tool_release" "$app_root/tools/.current-new"
mv -Tf "$app_root/tools/.current-new" "$app_root/tools/current"
frontend_new="$frontend_root/.current-new-$release_id"
sudo ln -s "$frontend_release" "$frontend_new"
sudo mv -Tf "$frontend_new" "$frontend_root/current"
sudo sync -f "$frontend_root"

sudo install -d -m 0755 /etc/bdencode /usr/local/libexec /var/lib/bdencode
sudo install -d -m 0711 /var/lib/bdencode/apt-transactions
if [[ ! -e /etc/bdencode/config.toml ]]; then
    sudo install -m 0640 -o root -g "$task_group" \
        "$repo_root/config/config.example.toml" /etc/bdencode/config.toml
    sudo sed -i \
        -e "s|/home/accofil/encode|$data_root|g" \
        -e "s|/home/accofil/storage|$source_root|g" \
        -e "s|cpu_limit_percent = 80|cpu_limit_percent = $cpu_percent|g" \
        /etc/bdencode/config.toml
else
    configured_values="$(python3 -c 'import sys,tomllib; d=tomllib.load(open(sys.argv[1],"rb"))["bdencode"]; print(d["data_root"]); print(d["source_roots"][0]); print(d["cpu_limit_percent"]); print(d["bind_host"]); print(d["bind_port"]); print(d["api_root_path"])' /etc/bdencode/config.toml)"
    expected_values="$data_root"$'\n'"$source_root"$'\n'"$cpu_percent"$'\n'"127.0.0.1"$'\n'"8796"$'\n'"/encoder"
    if [[ "$configured_values" != "$expected_values" ]]; then
        echo "Existing /etc/bdencode/config.toml conflicts with the rendered data/source/CPU/nginx settings." >&2
        exit 2
    fi
fi
sudo python3 "$repo_root/install/config_upgrade.py" \
    /etc/bdencode/config.toml \
    --release-profiles-path /etc/bdencode/release-profiles.json
sudo chown "root:$task_group" /etc/bdencode/config.toml
sudo chmod 0640 /etc/bdencode/config.toml
if [[ ! -e /etc/bdencode/release-profiles.json ]]; then
    sudo install -m 0640 -o root -g "$task_group" \
        "$repo_root/config/release-profiles.empty.json" \
        /etc/bdencode/release-profiles.json
fi
sudo chown "root:$task_group" /etc/bdencode/release-profiles.json
sudo chmod 0640 /etc/bdencode/release-profiles.json

# The daily timer looks for newer releases of this repository. The file is
# written once and then belongs to the operator; an update never overwrites it.
# Only a plain https URL (no credentials) of the checkout's origin is carried over.
if ! sudo test -e /etc/bdencode/release-update.toml; then
    update_repository="$(git -C "$repo_root" remote get-url origin 2>/dev/null || true)"
    if [[ ! "$update_repository" =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]{1,5})?/[A-Za-z0-9._~/-]+$ ]]; then
        update_repository="https://github.com/takachlaszlo/bdencode-backend.git"
    fi
    sudo tee /etc/bdencode/release-update.toml >/dev/null <<EOF
# Daily release check (bdencode-update.timer). The newest stable vX.Y.Z tag of this
# repository is installed unattended when it is newer than the installed version.
repository = "$update_repository"
# false: only record that a newer release exists and install it manually.
# Optional: an https URL (for example an ntfy.sh topic) that receives a JSON POST when an update was
# installed or failed.
# notify_url = "https://ntfy.sh/your-topic"
# Optional: install only release tags that carry a valid SSH signature of a key listed in
# signers_file (ssh-keygen "allowed_signers" format, namespace "git"). Unsigned or untrusted
# tags are reported as invalid_release and never installed.
# require_signed_tags = true
# signers_file = "/etc/bdencode/release-signers"
automatic_install = true
EOF
    sudo chown root:root /etc/bdencode/release-update.toml
    sudo chmod 0644 /etc/bdencode/release-update.toml
fi

# The GPU is optional: the crop scan decodes on it (NVDEC) when the worker can
# open one, otherwise on the CPU.  The worker runs with PrivateDevices=true, so
# a GPU is reachable only through this drop-in, which binds exactly the device
# nodes present now: the WSL GPU (/dev/dxg) or the NVIDIA driver's nodes.  On a
# host without a GPU the drop-in is removed.  Rerun the installer after adding
# a GPU or installing its driver.  Derived from the hardware on every run, so
# it stays outside the rollback snapshot.
render_gpu_dropin() {
    local target=/etc/systemd/system/bdencode-worker.service.d/gpu.conf
    local temporary="${target}.new-${release_id}"
    local -a devices=()
    local device
    for device in /dev/dxg /dev/nvidiactl /dev/nvidia-uvm /dev/nvidia-uvm-tools \
        /dev/nvidia-modeset /dev/nvidia[0-9]*; do
        if [[ -c "$device" && ! -L "$device" ]]; then
            devices+=("$device")
        fi
    done
    if [[ "${#devices[@]}" -eq 0 ]]; then
        sudo rm -f "$target"
        echo "No GPU device found: the crop scan will decode on the CPU."
        return 0
    fi
    {
        printf '[Service]\n'
        printf '# Written by install.sh from the GPU devices present at install time.\n'
        for device in "${devices[@]}"; do
            printf 'BindPaths=%s\nDeviceAllow=%s rw\n' "$device" "$device"
        done
    } | sudo tee "$temporary" >/dev/null
    sudo chmod 0644 "$temporary"
    sudo sync -f "$temporary"
    sudo mv -Tf "$temporary" "$target"
    sudo sync -f "$(dirname "$target")"
    echo "GPU devices for the crop scan: ${devices[*]}"
}

render_unit_atomic "$repo_root/deploy/systemd/bdencode-api.service.in" \
    /etc/systemd/system/bdencode-api.service
render_unit_atomic "$repo_root/deploy/systemd/bdencode-worker.service.in" \
    /etc/systemd/system/bdencode-worker.service
render_gpu_dropin
render_unit_atomic "$repo_root/deploy/systemd/bdencode-update.service.in" \
    /etc/systemd/system/bdencode-update.service
atomic_root_install "$repo_root/deploy/systemd/bdencode-update.timer" \
    /etc/systemd/system/bdencode-update.timer 0644
atomic_root_install "$repo_root/install/release_update.py" \
    /usr/local/libexec/bdencode-release-update 0755
# No longer scheduled: the daily timer runs bdencode-release-update. The tool
# runtime updater stays available for a manual, transactional refresh.
atomic_root_install "$repo_root/install/daily-update.sh" \
    /usr/local/libexec/bdencode-daily-update 0755

render_credential_dropin() {
    local credential_target="$1"
    shift
    local credential_new="${credential_target}.new-${release_id}"
    local credential_count=0
    local credential_name credential_path
    sudo install -d -m 0755 "$(dirname "$credential_target")"
    printf '[Service]\n' | sudo tee "$credential_new" >/dev/null
    for credential_name in "$@"; do
        credential_path="$credential_directory/${credential_name}.cred"
        if [[ ! -e "$credential_path" && ! -L "$credential_path" ]]; then
            continue
        fi
        if [[ -L "$credential_path" || ! -f "$credential_path" || ! -s "$credential_path" ]]; then
            echo "Invalid encrypted credential file: $credential_path" >&2
            exit 2
        fi
        if [[ "$(stat -c %u -- "$credential_path")" != "$task_uid" || \
            "$(stat -c %a -- "$credential_path")" != 600 ]]; then
            echo "Credential must be owned by $task_user with mode 0600: $credential_path" >&2
            exit 2
        fi
        sudo systemd-creds decrypt \
            --name="$credential_name" "$credential_path" /dev/null
        printf 'LoadCredentialEncrypted=%s:%s\n' \
            "$credential_name" "$credential_path" \
            | sudo tee -a "$credential_new" >/dev/null
        credential_count=$((credential_count + 1))
    done
    if [[ "$credential_count" -gt 0 ]]; then
        sudo chmod 0644 "$credential_new"
        sudo sync -f "$credential_new"
        sudo mv -Tf "$credential_new" "$credential_target"
        sudo sync -f "$(dirname "$credential_target")"
    else
        sudo rm -f "$credential_new" "$credential_target"
        sudo sync -f "$(dirname "$credential_target")"
    fi
}

# Image host keys; the System page can set them too.  Keep in sync with
# WORKER_CREDENTIALS in install/credentials_helper.py.
worker_credential_names=(imgbb-api-key catbox-userhash freeimage-api-key)
# Keep in sync with API_CREDENTIALS in install/credentials_helper.py.
api_credential_names=(
    tracker-aither-api-token
    tracker-ncore-cookies
    qbittorrent-password
    openai-api-key
    anthropic-api-key
)
render_credential_dropin \
    /etc/systemd/system/bdencode-worker.service.d/credential.conf \
    "${worker_credential_names[@]}"
render_credential_dropin \
    /etc/systemd/system/bdencode-api.service.d/credential.conf \
    "${api_credential_names[@]}"

sudo systemd-analyze verify \
    /etc/systemd/system/bdencode-api.service \
    /etc/systemd/system/bdencode-worker.service \
    /etc/systemd/system/bdencode-update.service \
    /etc/systemd/system/bdencode-update-recovery.service \
    /etc/systemd/system/bdencode-install-recovery.service \
    /etc/systemd/system/bdencode-install-recovery.path \
    /etc/systemd/system/bdencode-update.timer \
    /etc/systemd/system/bdencode-cpu-policy.service \
    /etc/systemd/system/bdencode-cpu-policy.path \
    /etc/systemd/system/bdencode-cpu-policy.timer \
    /etc/systemd/system/bdencode-credentials.service \
    /etc/systemd/system/bdencode-credentials.path \
    /etc/systemd/system/bdencode-worker-ensure.service \
    /etc/systemd/system/bdencode-worker-ensure.timer \
    apt-daily.service apt-daily-upgrade.service

if [[ -d /etc/nginx/apps && -f /etc/htpasswd ]]; then
    nginx_target=/etc/nginx/apps/bdencode.conf
    nginx_new=/etc/nginx/apps/.bdencode.conf.new
    nginx_backup=/etc/nginx/apps/.bdencode.conf.rollback
    sudo sed \
        -e 's|@PORT@|8796|g' \
        -e "s|@FRONTEND_ROOT@|$frontend_root/current|g" \
        "$repo_root/deploy/nginx/bdencode.conf.in" \
        | sudo tee "$nginx_new" >/dev/null
    if sudo test -e "$nginx_target"; then
        sudo cp -a "$nginx_target" "$nginx_backup"
    else
        sudo rm -f "$nginx_backup"
    fi
    sudo mv -f "$nginx_new" "$nginx_target"
    if ! sudo nginx -t; then
        if sudo test -e "$nginx_backup"; then
            sudo mv -f "$nginx_backup" "$nginx_target"
        else
            sudo rm -f "$nginx_target"
        fi
        exit 1
    fi
    sudo rm -f "$nginx_backup"
    sudo systemctl reload nginx
elif grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
    # WSL: install/wsl-install.sh publishes the Windows-local page itself.
    :
else
    # A server without Swizzin: the page listens on the loopback address only
    # and is opened through an SSH tunnel, so no port is exposed and no web
    # password is needed.  The port survives updates: an unattended update
    # does not pass BDENCODE_LOCAL_WEB_PORT, so the installed one is reused.
    local_nginx_target=/etc/nginx/conf.d/bdencode-local.conf
    local_web_port="${BDENCODE_LOCAL_WEB_PORT:-}"
    if [[ -z "$local_web_port" ]] && sudo test -f "$local_nginx_target"; then
        local_web_port="$(sudo sed -n 's/^[[:space:]]*listen 127\.0\.0\.1:\([0-9]*\).*/\1/p' "$local_nginx_target" | head -n 1)"
    fi
    local_web_port="${local_web_port:-8787}"
    if [[ ! "$local_web_port" =~ ^[0-9]+$ ]] || \
        ((local_web_port < 1024 || local_web_port > 65535 || local_web_port == 8796)); then
        echo "BDENCODE_LOCAL_WEB_PORT must be an unprivileged port other than 8796." >&2
        exit 2
    fi
    if ! command -v nginx >/dev/null 2>&1 && [[ ! -x /usr/sbin/nginx ]]; then
        sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nginx
        # A fresh nginx serves its welcome page on every address on port 80;
        # BDEncode needs none of that.
        sudo rm -f /etc/nginx/sites-enabled/default
    fi
    local_nginx_new="${local_nginx_target}.new-${release_id}"
    local_nginx_backup="${local_nginx_target}.rollback"
    sudo sed \
        -e "s|@LISTEN_PORT@|$local_web_port|g" \
        -e 's|@BACKEND_PORT@|8796|g' \
        -e "s|@FRONTEND_ROOT@|$frontend_root/current|g" \
        "$repo_root/deploy/nginx/bdencode-standalone.conf.in" \
        | sudo tee "$local_nginx_new" >/dev/null
    sudo chmod 0644 "$local_nginx_new"
    if sudo test -e "$local_nginx_target"; then
        sudo cp -a "$local_nginx_target" "$local_nginx_backup"
    else
        sudo rm -f "$local_nginx_backup"
    fi
    sudo mv -f "$local_nginx_new" "$local_nginx_target"
    if sudo nginx -t && sudo systemctl enable nginx.service && sudo systemctl reload-or-restart nginx.service; then
        sudo rm -f "$local_nginx_backup"
        echo "Web page (loopback only): http://127.0.0.1:${local_web_port}/encoder/"
        echo "From your own computer: ssh -L ${local_web_port}:127.0.0.1:${local_web_port} ${task_user}@<server>, then open http://localhost:${local_web_port}/encoder/"
    else
        # The web page is optional; the encoder itself keeps working.
        if sudo test -e "$local_nginx_backup"; then
            sudo mv -f "$local_nginx_backup" "$local_nginx_target"
        else
            sudo rm -f "$local_nginx_target"
        fi
        sudo nginx -t >/dev/null 2>&1 && sudo systemctl reload-or-restart nginx.service || true
        echo "Warning: the local web page could not be installed (is port ${local_web_port} free?)." >&2
        echo "Set another port with BDENCODE_LOCAL_WEB_PORT and rerun the installer." >&2
    fi
fi

sudo systemctl daemon-reload
runtime_path="$app_root/tools/current/bin:$app_root/current/venv/bin:/usr/local/bin:/usr/bin:/bin"
env \
    BDENCODE_CONFIG=/etc/bdencode/config.toml \
    PATH="$runtime_path" \
    XDG_CACHE_HOME="$data_root/cache" \
    XDG_CONFIG_HOME="$app_root/tools/current/config" \
    "$app_root/current/venv/bin/bdencode" init-db
env \
    BDENCODE_CONFIG=/etc/bdencode/config.toml \
    PATH="$runtime_path" \
    XDG_CACHE_HOME="$data_root/cache" \
    XDG_CONFIG_HOME="$app_root/tools/current/config" \
    "$app_root/current/venv/bin/bdencode" doctor --json
sudo systemctl enable bdencode-update-recovery.service \
    bdencode-api.service bdencode-worker.service bdencode-update.timer
sudo systemctl start bdencode-update-recovery.service
sudo systemctl start bdencode-api.service bdencode-worker.service
sudo systemctl is-active --quiet bdencode-api.service
sudo systemctl is-active --quiet bdencode-worker.service
if ! wait_for_api; then
    echo "BDEncode API did not become healthy after service start" >&2
    exit 1
fi

# Validate the new runtime while the durable marker and exclusive deployment
# lock prevent claims, then stop it again before recording HEALTHY. Recovery of
# HEALTHY finalizes the tested candidate. The new worker also checks every
# maintenance marker before a claim, including while its start job is queued.
sudo systemctl stop bdencode-worker.service bdencode-api.service
sudo /usr/local/libexec/bdencode-install-transaction healthy
sudo /usr/local/libexec/bdencode-install-transaction recover
install_txn_started=0
sudo systemctl start bdencode-update-recovery.service \
    bdencode-api.service bdencode-worker.service bdencode-update.timer
sudo systemctl is-active --quiet bdencode-update-recovery.service
sudo systemctl is-active --quiet bdencode-api.service
sudo systemctl is-active --quiet bdencode-worker.service
sudo systemctl is-active --quiet bdencode-update.timer
if ! wait_for_api; then
    echo "Committed BDEncode API did not remain healthy" >&2
    exit 1
fi
succeeded=1

# Retention is post-commit and best-effort: it must never fail a healthy
# install.  Each kind keeps the current release and the two newest others (the
# rollback targets); every update used to leave about 1 GB behind for good.
prune_releases() {
    local parent="$1" current="$2" use_sudo="$3" release resolved kept=0
    local -A keep=()
    current="$(readlink -f "$current")" || return 0
    [[ "$(dirname "$current")" == "$parent" ]] || return 0
    keep["$current"]=1
    mapfile -t candidates < <(
        find "$parent" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' |
            grep -E '^[0-9]{8}T[0-9]{6}Z' | sort -r
    )
    for release in "${candidates[@]}"; do
        resolved="$parent/$release"
        [[ -n "${keep[$resolved]+x}" ]] && continue
        if ((kept < 2)); then
            keep["$resolved"]=1
            kept=$((kept + 1))
        fi
    done
    # A kept tool release may borrow another release's VMAF build.
    for release in "${!keep[@]}"; do
        if [[ -L "$release/vmaf" ]]; then
            resolved="$(readlink -f "$release/vmaf")"
            [[ "$(dirname "$(dirname "$resolved")")" == "$parent" ]] && keep["$(dirname "$resolved")"]=1
        fi
    done
    for release in "${candidates[@]}"; do
        resolved="$parent/$release"
        [[ -n "${keep[$resolved]+x}" || -L "$resolved" ]] && continue
        if [[ "$use_sudo" == 1 ]]; then
            sudo rm -rf -- "$resolved"
        else
            rm -rf -- "$resolved"
        fi
    done
}
set +e
prune_releases "$app_root/releases" "$app_root/current" 0
prune_releases "$app_root/tools/releases" "$app_root/tools/current" 0
prune_releases "$frontend_root/releases" "$frontend_root/current" 1
find "$data_root/cache/build" -mindepth 1 -maxdepth 1 -type d -name 'vmaf-*' \
    ! -name "vmaf-$release_id" -exec rm -rf -- {} + 2>/dev/null
set -e

echo "BDEncode installed at $app_root/current"
echo "Worker CPUQuota=$cpu_quota (${cpu_percent}% of ${logical_cpus} logical CPUs)"
