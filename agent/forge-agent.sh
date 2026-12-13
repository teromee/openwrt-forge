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
    # Escape every JSON string special and every C0 control (U+0000–U+001F).
    # NUL cannot survive a shell variable; the awk map still covers it if a
    # byte reaches awk. Newlines are records, so they are reinserted and escaped.
    printf '%s' "$1" | awk '
    BEGIN {
        for (i = 0; i < 32; i++) {
            map[sprintf("%c", i)] = sprintf("\\u%04x", i)
        }
        map["\\"] = "\\\\"
        map["\""] = "\\\""
        map["\b"] = "\\b"
        map["\f"] = "\\f"
        map["\n"] = "\\n"
        map["\r"] = "\\r"
        map["\t"] = "\\t"
        ORS = ""
    }
    {
        s = $0
        if (NR > 1) {
            s = "\n" s
        }
        n = length(s)
        for (i = 1; i <= n; i++) {
            c = substr(s, i, 1)
            if (c in map) {
                printf "%s", map[c]
            } else {
                printf "%s", c
            }
        }
    }
    '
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
        uclient-fetch -q -O - --post-data="$payload" "$url"
    fi
}

http_get_auth() {
    url="$1"
    secret="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 15 -H "Authorization: Bearer $secret" "$url"
    else
        uclient-fetch -q -O - "$url"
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

apply_uci_with_rollback() {
    batch_file="$1"
    ctrl_url="$2"
    rm -rf /tmp/forge-backup
    mkdir -p /tmp/forge-backup
    cp -a /etc/config /tmp/forge-backup/config

    if ! uci batch < "$batch_file" || ! uci commit; then
        cp -a /tmp/forge-backup/config/. /etc/config/
        /etc/init.d/network reload 2>/dev/null || true
        return 1
    fi

    /etc/init.d/system reload 2>/dev/null || true
    /etc/init.d/network reload 2>/dev/null || true
    /etc/init.d/wireless reload 2>/dev/null || true

    # 45-second connectivity watchdog back to controller
    elapsed=0
    while [ "$elapsed" -lt 45 ]; do
        if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 5 "${ctrl_url}/api/v1/health" >/dev/null 2>&1; then
            rm -rf /tmp/forge-backup
            return 0
        fi
        sleep 5
        elapsed=$((elapsed + 5))
    done

    log_msg "Controller unreachable after config apply; rolling back /etc/config"
    cp -a /tmp/forge-backup/config/. /etc/config/
    /etc/init.d/network reload 2>/dev/null || true
    return 2
}

pull_and_apply_config() {
    ctrl_url="$1"
    dev_id="$2"
    secret="$3"
    desired="$4"
    command -v jsonfilter >/dev/null 2>&1 || return 0

    cfg_json=$(http_get_auth "${ctrl_url}/api/v1/agent/config/${dev_id}" "$secret") || return 1
    cfg_ver=$(printf '%s' "$cfg_json" | jsonfilter -e '@.config_version' 2>/dev/null)
    cfg_sha=$(printf '%s' "$cfg_json" | jsonfilter -e '@.sha256' 2>/dev/null)
    # jsonfilter appends a newline. Command substitution strips every trailing
    # newline, then printf writes the single newline the compiler hashed.
    batch=$(printf '%s' "$cfg_json" | jsonfilter -e '@.uci_batch') || return 1
    [ -n "$batch" ] || return 1
    printf '%s\n' "$batch" > /tmp/forge.batch || return 1

    ver_num="${cfg_ver:-$desired}"
    case "$ver_num" in ''|*[!0-9]*) ver_num=0 ;; esac
    safe_dev=$(json_esc "$dev_id")

    if [ -z "$cfg_sha" ] || ! command -v sha256sum >/dev/null 2>&1; then
        log_msg "Config digest or sha256sum missing; refusing to apply"
        return 1
    fi
    actual_sha=$(sha256sum /tmp/forge.batch | awk '{print $1}')
    if [ "$actual_sha" != "$cfg_sha" ]; then
        log_msg "Config SHA-256 mismatch; aborting apply"
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"error","error_detail":"SHA-256 mismatch"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
        return 1
    fi

    apply_uci_with_rollback /tmp/forge.batch "$ctrl_url"
    rc=$?
    rm -f /tmp/forge.batch

    if [ "$rc" -eq 0 ]; then
        uci set forge.main.config_version_applied="$ver_num"
        uci commit forge
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"ok"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
        log_msg "Applied config v${ver_num}"
    elif [ "$rc" -eq 2 ]; then
        ack_p=$(printf '{"device_id":"%s","config_version_applied":%s,"status":"rolled_back","error_detail":"Controller unreachable after apply; rolled back /etc/config"}' "$safe_dev" "$ver_num")
        http_post_json "${ctrl_url}/api/v1/agent/ack" "$ack_p" "$secret" >/dev/null 2>&1 || true
    else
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
    [ -z "$applied" ] && applied=0
    [ -z "$ctrl_url" ] && return 1

    mac=$(get_mac)
    ip_addr=$(get_ip)
    host=$(uci -q get system.@system[0].hostname || hostname)
    board=$(cat /tmp/sysinfo/board_name 2>/dev/null || echo "unknown")
    model=$(cat /tmp/sysinfo/model 2>/dev/null || echo "unknown")
    ver=$(. /etc/openwrt_release 2>/dev/null && echo "$DISTRIB_RELEASE" || echo "unknown")
    uptime_s=$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 0)
    mem_kb=$(awk '/MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null || echo 0)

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
            pull_and_apply_config "$ctrl_url" "$dev_id" "$secret" "$desired" || true
        fi
    fi
    return 0
}

# Running the file starts the agent. Sourcing it (tests) only defines functions.
case "$0" in
    *forge-agent.sh)
        if [ "$ONCE" -eq 1 ]; then
            send_inform
            exit $?
        fi
        while true; do
            send_inform || log_msg "Inform failed; retrying in 30s"
            sleep 30
        done
        ;;
esac
