#!/usr/bin/env bash
# Tests the pure functions of `sd`. It needs no Docker, no Flox and no network.
set -uo pipefail

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT
export SD_CONFIG_DIR="$workdir/config"

# shellcheck source=.agents/skills/running-self-driving-locally/scripts/sd
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sd"

failures=0

check() {
    local name="$1" expected="$2" actual="$3"
    if [ "$expected" != "$actual" ]; then
        echo "FAIL: $name"
        echo "  expected: $expected"
        echo "  actual:   $actual"
        failures=$((failures + 1))
        return
    fi
    echo "ok: $name"
}

# Gateway
check "budget is rendered" 1 "$(render_litellm 30 | grep -c 'budget_limit: 30$')"
check "no placeholder is left" 0 "$(render_litellm 30 | grep -c __BUDGET_USD__)"
for bad in abc '' -5 0 '3 0'; do
    check "budget '$bad' is refused" 1 "$(render_litellm "$bad" >/dev/null 2>&1; echo $?)"
done

ensure_gateway_env
check "gateway.env is private" 600 "$(stat -f %Lp "$SD_CONFIG_DIR/gateway.env")"
check "the new key is empty" "GEMINI_API_KEY=" "$(grep '^GEMINI_API_KEY' "$SD_CONFIG_DIR/gateway.env")"
master="$(grep '^LITELLM_MASTER_KEY' "$SD_CONFIG_DIR/gateway.env")"
check "the master key is random" 1 "$([ ${#master} -ge 50 ] && echo 1)"
out="$(printf '  secret-value \n' | cmd_key 2>&1)"
check "sd key stores a trimmed key" "GEMINI_API_KEY=secret-value" "$(grep '^GEMINI_API_KEY' "$SD_CONFIG_DIR/gateway.env")"
check "sd key does not print the key" 0 "$(printf '%s' "$out" | grep -c secret-value)"
check "sd key keeps the master key" "$master" "$(grep '^LITELLM_MASTER_KEY' "$SD_CONFIG_DIR/gateway.env")"
check "sd key refuses an empty key" 1 "$(printf '\n' | (cmd_key) >/dev/null 2>&1; echo $?)"
check "gateway.env stays private" 600 "$(stat -f %Lp "$SD_CONFIG_DIR/gateway.env")"

# Machine
v4="127.0.0.1 $HOSTS_V4"
v6="::1 $HOSTS_V6"
printf '%s\n' "$v4 # posthog" >"$workdir/hosts"
check "kafka is missing in IPv6 only" "1 0" "$(missing_hosts ::1 "$workdir/hosts" | grep -cw kafka) $(missing_hosts 127.0.0.1 "$workdir/hosts" | grep -cw kafka)"
printf '%s\n' "$v6" >>"$workdir/hosts"
check "both lines are complete" "" "$(missing_hosts ::1 "$workdir/hosts")$(missing_hosts 127.0.0.1 "$workdir/hosts")"
printf '%s\n' "# $v4" >"$workdir/hosts"
check "a commented line does not count" 1 "$(missing_hosts 127.0.0.1 "$workdir/hosts" | grep -cw kafka)"

check "1.20.0 >= 1.19.1" 0 "$(version_ge 1.20.0 1.19.1; echo $?)"
check "1.9.0 < 1.19.1" 1 "$(version_ge 1.9.0 1.19.1; echo $?)"
check "1.19.1 >= 1.19.1" 0 "$(version_ge 1.19.1 1.19.1; echo $?)"
check "below the minimum" KO "$(level 19 20 60)"
check "below the advised value" WARN "$(level 40 20 60)"
check "enough" ok "$(level 60 20 60)"

(
    docker() { [ "$3" = publish=8080 ] && printf 'ph-gateway-stub|\n'; [ "$3" = publish=8010 ] && printf 'other-web|other\n'; [ "$3" = publish=5432 ] && printf 'posthog-db-1|posthog\n'; }
    lsof() { return 1; }
    check "the gateway on 8080 is ours" "" "$(port_owner 8080)"
    check "a shared PostHog service is ours" "" "$(port_owner 5432)"
    check "another container is named" "the container other-web other" "$(port_owner 8010)"
    check "a free port has no owner" "" "$(port_owner 8000)"
    exit "$failures"
) || failures=$((failures + 1))

# Processes
table="10 1 /repo/tools/phrocs --detach
11 10 node dist/index.js
12 11 worker
20 1 /nix/store/x/bin/node /repo/services/mcp/server.js
30 1 /other/tools/phrocs --detach
31 30 node dist/index.js
40 1 /Applications/Editor.app/Editor /repo/
41 40 /repo/.flox/cache/venv/bin/ruff server
50 1 /nix/store/x/flox-activations --path /repo/.flox
55 1 /repo/.flox/cache/venv/bin/python adapter
60 1 /repo-copy/tools/phrocs --detach"
check "only the processes of this checkout" "10 11 12 20 55" "$(printf '%s\n' "$table" | own_pids /repo | tr '\n' ' ' | sed 's/ $//')"

check "the spend is readable" "spent 23.58 USD of 100 USD (30 days)" "$(spend() { echo 23.5812; }; budget() { echo 100; }; cmd_spend)"

check "one line for each owner of ports" "Port 8000 8010: used by a" "$(port_owner() { [ "$1" -gt 8010 ] || [ "$1" -lt 8000 ] || echo a; }; doctor_ports | sed -n 's/^KO *//p')"

pids="$(for _ in 1 2; do (sleep 60 >/dev/null & echo $!); done)"
stop_pids "$pids" 2>/dev/null
check "the processes that are left are stopped" "" "$(ps -o pid= -p "$(echo "$pids" | xargs | tr ' ' ',')")"

# .env.local
env="$workdir/env.local"
printf 'MY_SETTING=1\nSANDBOX_AI_GATEWAY_PRODUCTS=signals_scout,my_product\nSANDBOX_PROVIDER=modal' >"$env"
merge_env "$env" 2>"$workdir/warnings"
check "a personal line is kept" 1 "$(grep -c '^MY_SETTING=1$' "$env")"
check "a different value is kept and reported" "1 1" "$(grep -c '^SANDBOX_PROVIDER=modal$' "$env") $(grep -c SANDBOX_PROVIDER "$workdir/warnings")"
check "the gateway URL is added" 1 "$(grep -c '^SANDBOX_AI_GATEWAY_URL=http://localhost:8080$' "$env")"
check "the mint key is added" 1 "$(grep -c '^SANDBOX_AI_GATEWAY_MINT_KEY=local$' "$env")"
check "the local gateway key comes from the settings" 1 "$(grep -c '^AI_GATEWAY_API_KEY=phs_local' "$env")"
products="$(sed -n 's/^SANDBOX_AI_GATEWAY_PRODUCTS=//p' "$env")"
check "the product list is completed" 1 "$(printf '%s' "$products" | grep -c '^signals_scout,my_product,.*posthog_ai')"
cp "$env" "$env.once"
merge_env "$env" 2>/dev/null
check "a second pass changes nothing" "" "$(diff "$env.once" "$env")"
merge_env "$workdir/new.local" 2>/dev/null
check "a new file is complete" "" "$(missing_env "$workdir/new.local")"

env="$workdir/env"
printf 'DEBUG=1\nGITHUB_APP_SLUG=old\n' >"$env"
set_env GITHUB_APP_SLUG 'new-slug' "$env"
set_env GITHUB_APP_PRIVATE_KEY '"a\nb"' "$env"
check "set_env replaces one line and adds the other" 'DEBUG=1|GITHUB_APP_SLUG=new-slug|GITHUB_APP_PRIVATE_KEY="a\nb"|' "$(tr '\n' '|' <"$env")"
check "a file with secrets is private" 600 "$(stat -f %Lp "$env")"

# Runs: spend, limit, status, pull request
check "below the limit" continue "$(verdict 4.0 6 in_progress '')"
check "above the limit" spend "$(verdict 6.1 6 in_progress '')"
check "a ready report" finished "$(verdict 1 6 ready '')"
check "a report that waits for input" finished "$(verdict 1 6 pending_input '')"
check "a failed run" failed "$(verdict 1 6 failed '')"
check "a pull request" finished "$(verdict 1 8 in_progress https://github.com/o/r/pull/1)"
check "no run yet" continue "$(verdict 0 6 none '')"

# The whole watch loop, with a spend that grows by 1 USD at each reading
watch_case() (
    echo 10 >"$workdir/spend"
    fixture="$1"
    spend() { cat "$workdir/spend" && echo $(($(cat "$workdir/spend") + 1)) >"$workdir/spend"; }
    cmd_spend() { echo total; }
    python_file() { echo "$fixture"; }
    cmd_cancel() { echo "cancel $1"; }
    sleep() { :; }
    out="$(cmd_watch 2 2>&1)"
    echo "$? $(echo "$out" | grep -c 'this run:') $(echo "$out" | grep '^cancel')"
)
check "above the limit, watch cancels that report only and exits 2" "2 3 cancel report-1" "$(watch_case 'in_progress||report-1|x')"
check "a ready report ends the watch without a cancel" "0 1 " "$(watch_case 'ready||report-1|x')"
check "a failed report exits 1" "1 1 " "$(watch_case 'failed||report-1|x')"

[ "$failures" -eq 0 ] || { echo "$failures failure(s)"; exit 1; }
echo "all tests pass"
