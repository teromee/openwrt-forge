#!/bin/sh
# OpenWrt Forge lightweight POSIX adoption & config provisioning agent
# Dependencies: /bin/sh, uci, ubus, jsonfilter, curl (or uclient-fetch)

ONCE=0
TEST_MODE=0
for arg in "$@"; do
    case "$arg" in
        --once) ONCE=1 ;;
        --test-mode) TEST_MODE=1 ;;
    esac
done

log_msg() {
    logger -t forge-agent "$1" 2>/dev/null || echo "[forge-agent] $1"
}

json_esc() {
    printf '%sX' "$1" | tr -d '\000' | LC_ALL=C awk '
    BEGIN {
        for (i = 1; i < 32; i++) m[sprintf("%c", i)] = sprintf("\\u%04x", i)
        m["\""] = "\\\""; m["\\"] = "\\\\"
        m[sprintf("%c", 8)] = "\\b"; m[sprintf("%c", 9)] = "\\t"
        m[sprintf("%c", 12)] = "\\f"; m[sprintf("%c", 13)] = "\\r"
    }
    {
        if (NR > 1) out = out "\\n"
        n = length($0)
        for (i = 1; i <= n; i++) {
            c = substr($0, i, 1)
            out = out ((c in m) ? m[c] : c)
        }
    }
    END {
        sub(/X$/, "", out)
        printf "%s", out
    }'
}

http_post_json() {
    url="$1"
    payload="$2"
    secret="$3"
    if command -v curl >/dev/null 2>&1; then
        if [ -n "$secret" ]; then
            curl -fsS --max-time 15 -X POST -H "Content-Type: application/json" -H "Authorization: Bearer $secret" -d "$payload" "$url"
        else
            curl -fsS --max-time 15 -X POST -H "Content-Type: application/json" -d "$payload" "$url"
        fi
    else
        if [ -n "$secret" ]; then
            uclient-fetch -q -O - --header="Content-Type: application/json" --header="Authorization: Bearer $secret" --post-data="$payload" "$url"
        else
            uclient-fetch -q -O - --header="Content-Type: application/json" --post-data="$payload" "$url"
        fi
    fi
}

http_get_auth() {
    url="$1"
    secret="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 15 -H "Authorization: Bearer $secret" "$url"
    else
        if [ -n "$secret" ]; then
            uclient-fetch -q -O - --header="Authorization: Bearer $secret" "$url"
        else
            uclient-fetch -q -O - "$url"
        fi
    fi
}

get_mac() {
    cat /sys/class/net/br-lan/address 2>/dev/null || cat /sys/class/net/eth0/address 2>/dev/null || echo "00:00:00:00:00:00"
}

get_ip() {
    ip -4 addr show dev br-lan 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1 | grep . ||
        ip -4 addr show dev eth1 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1 | grep . ||
        ip -4 addr show dev eth0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1
}

http_health() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 5 "$1" >/dev/null 2>&1
    elif command -v uclient-fetch >/dev/null 2>&1; then
        uclient-fetch -q -T 5 -O /dev/null "$1" >/dev/null 2>&1
    else
        return 1
    fi
}

mono_sec() {
    up_file="${FORGE_PROC_UPTIME:-/proc/uptime}"
    if [ -r "$up_file" ]; then
        awk '{print int($1)}' "$up_file" 2>/dev/null && return 0
    fi
    date +%s
}

restore_uci_backup() {
    backup_cfg="$1"
    cfg_dir="$2"
    [ -d "$backup_cfg" ] || return 1
    mkdir -p "$cfg_dir" || return 1
    for entry in "$cfg_dir"/* "$cfg_dir"/.[!.]* "$cfg_dir"/..?*; do
        [ -L "$entry" ] || [ -e "$entry" ] || continue
        rm -rf "$entry" || return 1
    done
    cp -a "$backup_cfg/." "$cfg_dir/" || return 1
    diff -rq "$backup_cfg" "$cfg_dir" >/dev/null 2>&1
    rc_diff=$?
    if [ "$rc_diff" -eq 0 ]; then
        return 0
    elif [ "$rc_diff" -eq 1 ]; then
        return 1
    fi
    for bfile in "$backup_cfg"/*; do
        [ -L "$bfile" ] || [ -e "$bfile" ] || continue
        bname=$(basename "$bfile")
        [ -L "$cfg_dir/$bname" ] || [ -e "$cfg_dir/$bname" ] || return 1
        if [ -d "$bfile" ]; then
            [ -d "$cfg_dir/$bname" ] || return 1
        elif command -v cmp >/dev/null 2>&1; then
            cmp -s "$bfile" "$cfg_dir/$bname" || return 1
        else
            diff "$bfile" "$cfg_dir/$bname" >/dev/null 2>&1 || return 1
        fi
    done
    for cfile in "$cfg_dir"/*; do
        [ -L "$cfile" ] || [ -e "$cfile" ] || continue
        cname=$(basename "$cfile")
        [ -L "$backup_cfg/$cname" ] || [ -e "$backup_cfg/$cname" ] || return 1
    done
    return 0
}

apply_uci_with_rollback() {
    batch_file="$1"
    ctrl_url="$2"
    cfg_dir="${FORGE_UCI_CONFIG_DIR:-/etc/config}"
    init_dir="${FORGE_INIT_DIR:-/etc/init.d}"
    tmp_dir="${FORGE_TMP_DIR:-/tmp}"
    backup_dir="${tmp_dir}/forge-backup"

    rm -rf "$backup_dir"
    mkdir -p "$backup_dir/config"
    if [ -d "$cfg_dir" ]; then
        cp -a "$cfg_dir/." "$backup_dir/config/"
    fi

    if ! uci batch < "$batch_file" || ! uci commit; then
        if ! restore_uci_backup "$backup_dir/config" "$cfg_dir"; then
            log_msg "UCI batch failed and rollback verification failed"
            return 3
        fi
        "$init_dir/system" reload 2>/dev/null || true
        "$init_dir/network" reload 2>/dev/null || true
        "$init_dir/wireless" reload 2>/dev/null || true
        rm -rf "$backup_dir"
        return 1
    fi

    "$init_dir/system" reload 2>/dev/null || true
    "$init_dir/network" reload 2>/dev/null || true
    "$init_dir/wireless" reload 2>/dev/null || true

    timeout_sec="${FORGE_ROLLBACK_TIMEOUT_SEC:-45}"
    poll_sec="${FORGE_ROLLBACK_POLL_SEC:-3}"
    case "$timeout_sec" in ''|*[!0-9]*) timeout_sec=45 ;; esac
    case "$poll_sec" in ''|*[!0-9]*) poll_sec=3 ;; esac
    [ "$poll_sec" -lt 1 ] && poll_sec=1
    start_sec=$(mono_sec)
    deadline_sec=$((start_sec + timeout_sec))
    while :; do
        if http_health "${ctrl_url}/api/v1/health"; then
            rm -rf "$backup_dir"
            return 0
        fi
        now_sec=$(mono_sec)
        [ "$now_sec" -ge "$deadline_sec" ] && break
        sleep "$poll_sec"
    done

    log_msg "Controller unreachable after config apply; rolling back $cfg_dir"
    if ! restore_uci_backup "$backup_dir/config" "$cfg_dir"; then
        log_msg "Rollback verification failed!"
        return 3
    fi
    "$init_dir/system" reload 2>/dev/null || true
    "$init_dir/network" reload 2>/dev/null || true
    "$init_dir/wireless" reload 2>/dev/null || true
    rm -rf "$backup_dir"
    return 2
}

pull_and_apply_config() {
    ctrl_url="$1"
    dev_id="$2"
    secret="$3"
    desired="$4"
    command -v jsonfilter >/dev/null 2>&1 || return 0

    tmp_dir="${FORGE_TMP_DIR:-/tmp}"
    batch_file="${tmp_dir}/forge.batch"

    cfg_json=$(http_get_auth "${ctrl_url}/api/v1/agent/config/${dev_id}" "$secret") || return 1
    cfg_ver=$(printf '%s' "$cfg_json" | jsonfilter -e '@.config_version' 2>/dev/null)
    cfg_sha=$(printf '%s' "$cfg_json" | jsonfilter -e '@.sha256' 2>/dev/null)
    batch=$(printf '%s' "$cfg_json" | jsonfilter -e '@.uci_batch' 2>/dev/null) || return 1
    [ -n "$batch" ] || return 1

    ver_num="${cfg_ver:-$desired}"
    case "$ver_num" in ''|*[!0-9]*) ver_num=0 ;; esac
    safe_dev=$(json_esc "$dev_id")

    printf '%s\n' "$batch" > "$batch_file" || {
        rm -f "$batch_file"
        return 1
    }

    if [ -z "$cfg_sha" ] || ! command -v sha256sum >/dev/null 2>&1; then
        log_msg "Missing config SHA-256 or sha256sum; aborting apply"
        rm -f "$batch_file"
        uci set forge.main.config_version_failed="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"error","error_detail":"Missing config SHA-256 or sha256sum"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
        return 1
    fi

    actual_sha=$(sha256sum "$batch_file" | awk '{print $1}')
    if [ "$actual_sha" != "$cfg_sha" ]; then
        log_msg "Config SHA-256 mismatch; aborting apply"
        rm -f "$batch_file"
        uci set forge.main.config_version_failed="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"error","error_detail":"SHA-256 mismatch"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
        return 1
    fi

    apply_uci_with_rollback "$batch_file" "$ctrl_url"
    rc=$?
    rm -f "$batch_file"

    if [ "$rc" -eq 0 ]; then
        uci set forge.main.config_version_applied="$ver_num"
        uci -q delete forge.main.config_version_failed || true
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"ok"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
        log_msg "Applied config v${ver_num}"
    elif [ "$rc" -eq 2 ]; then
        uci set forge.main.config_version_failed="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"rolled_back","error_detail":"Controller unreachable after apply; rolled back /etc/config"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
    elif [ "$rc" -eq 3 ]; then
        uci set forge.main.config_version_failed="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"error","error_detail":"Rollback verification failed"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
    else
        uci set forge.main.config_version_failed="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"error","error_detail":"uci batch apply failed"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
    fi
}

send_inform() {
    ctrl_url=$(uci -q get forge.main.controller_url)
    site_id=$(uci -q get forge.main.site_id)
    token=$(uci -q get forge.main.enrollment_token)
    secret=$(uci -q get forge.main.device_secret)
    dev_id=$(uci -q get forge.main.device_id)
    role=$(uci -q get forge.main.role)
    applied=$(uci -q get forge.main.config_version_applied || echo 0)
    failed_ver=$(uci -q get forge.main.config_version_failed 2>/dev/null || echo "")
    [ -z "$applied" ] && applied=0
    [ -z "$ctrl_url" ] && return 1

    sysinfo_dir="${FORGE_SYSINFO_DIR:-/tmp/sysinfo}"
    rel_file="${FORGE_RELEASE_FILE:-/etc/openwrt_release}"
    up_file="${FORGE_PROC_UPTIME:-/proc/uptime}"
    mem_file="${FORGE_PROC_MEMINFO:-/proc/meminfo}"

    mac=$(get_mac)
    ip_addr=$(get_ip)
    host=$(uci -q get system.@system[0].hostname || hostname)
    board=$(cat "$sysinfo_dir/board_name" 2>/dev/null || echo "unknown")
    model=$(cat "$sysinfo_dir/model" 2>/dev/null || echo "unknown")
    ver=$(. "$rel_file" 2>/dev/null && echo "$DISTRIB_RELEASE" || echo "unknown")
    uptime_s=$(cut -d. -f1 "$up_file" 2>/dev/null || echo 0)
    mem_kb=$(awk '/MemAvailable:/{print $2}' "$mem_file" 2>/dev/null || echo 0)

    case "$applied" in ''|*[!0-9]*) applied=0 ;; esac
    case "$uptime_s" in ''|*[!0-9]*) uptime_s=0 ;; esac
    case "$mem_kb" in ''|*[!0-9]*) mem_kb=0 ;; esac

    test_bool="false"
    [ "$TEST_MODE" -eq 1 ] && test_bool="true"

    payload=$(printf '{"mac_address":"%s","hostname":"%s","site_id":"%s","role":"%s","board_name":"%s","model":"%s","openwrt_version":"%s","ip_address":"%s","enrollment_token":"%s","config_version_applied":%s,"test_mode":%s,"telemetry":{"uptime_sec":%s,"mem_available_kb":%s}}' \
        "$(json_esc "$mac")" "$(json_esc "$host")" "$(json_esc "$site_id")" "$(json_esc "$role")" "$(json_esc "$board")" "$(json_esc "$model")" "$(json_esc "$ver")" "$(json_esc "$ip_addr")" "$(json_esc "$token")" "$applied" "$test_bool" "$uptime_s" "$mem_kb")

    resp=$(http_post_json "${ctrl_url}/api/v1/agent/inform" "$payload" "$secret") || return 1

    if [ "$TEST_MODE" -eq 0 ] && command -v jsonfilter >/dev/null 2>&1; then
        new_id=$(printf '%s' "$resp" | jsonfilter -e '@.device_id' 2>/dev/null)
        new_secret=$(printf '%s' "$resp" | jsonfilter -e '@.device_secret' 2>/dev/null)
        desired=$(printf '%s' "$resp" | jsonfilter -e '@.config_version_desired' 2>/dev/null)
        changed=0
        if [ -n "$new_id" ] && [ "$new_id" != "$dev_id" ]; then
            uci set forge.main.device_id="$new_id"
            dev_id="$new_id"
            changed=1
        fi
        if [ -n "$new_secret" ] && [ "$new_secret" != "$secret" ]; then
            uci set forge.main.device_secret="$new_secret"
            secret="$new_secret"
            changed=1
            log_msg "Adopted by controller; stored device secret"
        fi
        [ "$changed" -eq 1 ] && uci commit forge
        if [ -n "$dev_id" ] && [ -n "$secret" ] && [ -n "$desired" ] && [ "$desired" -gt "$applied" ] 2>/dev/null; then
            if [ "$desired" != "$failed_ver" ]; then
                pull_and_apply_config "$ctrl_url" "$dev_id" "$secret" "$desired" || true
            else
                log_msg "Skipping suspended config revision v${desired}"
            fi
        fi
    fi
    return 0
}

if [ "$ONCE" -eq 1 ]; then
    send_inform
    exit $?
fi

while true; do
    send_inform || log_msg "Inform failed; retrying in 30s"
    sleep 30
done
