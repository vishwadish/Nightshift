#!/bin/bash
# The side-by-side dry run, kept going: live market, real Jupiter quotes, nothing is ever sent.
#
#   tools/dryrun.sh start | stop | restart | status
#   tools/dryrun.sh autostart on | off       # come back by itself after a restart or log-in
#
# One bot process runs every rule set in config/compare.toml on one shared market feed, and the one console shows
# it next to every other bot (the real wallet, the ETH / BASE / BNB paper runs of tools/chains.sh):
#   one console  http://127.0.0.1:8787              SOL wallet · SOL · ETH · BASE · BNB · Compare, in a sidebar
#   (this bot's own page is http://127.0.0.1:8788; the one console frames it)
# It also records the market tape (~70 MB/day). If it exits (crash, network trouble, `restart` after a code
# change) it starts again 30 s later. Every morning from 08:00 it writes the hindsight report for the last 24 h
# (logs/dryrun/hindsight-<date>.md, also on the experiments page). `autostart on` adds a launchd login item that
# resumes it at every log-in, unless it was stopped by hand; macOS keeps background jobs out of Desktop, Documents
# and Downloads, so that needs the project somewhere else (it lives in ~/nightshift). Logs, tapes, reports:
# logs/dryrun/. Keep the Mac plugged in with the lid open: a closed lid still sleeps. Open paper positions are kept
# through a restart (live.on_stop=keep) and managed again when it's back, so a code update doesn't count as an exit.
# Each lane's closed balance carries on too, and what its pause rules remember (its last trades, a pause still running),
# read from its own logs.
# The wallet is a never-funded test key
# (~/.config/nightshift/dryrun-wallet.json). Never send money to it.

cd "$(dirname "$0")/.."
D=logs/dryrun
C="$HOME/.config/nightshift"
mkdir -p "$D"

loop() {
    local stamp
    while [ -f "$D/compare.on" ]; do
        stamp=$(date +%Y%m%d-%H%M%S)
        echo "$(date '+%F %T') start" >> "$D/compare.out"
        NIGHTSHIFT_WALLET_PASSPHRASE="$(cat "$C/dryrun-wallet.pass")" PYTHONDONTWRITEBYTECODE=1 \
            .venv/bin/python -m nightshift run --trade dry-run --hours 0 --balance 100 --serve --port 8788 \
            --compare config/compare.toml --log-dir "$D" --tape "$D/tape-$stamp.jsonl" \
            --set live.keystore="$C/dryrun-wallet.json" --set live.on_stop=keep --set run.pumpportal=true --set run.coingecko_per_day=200 --set run.coingecko_trades_per_day=300 \
            >> "$D/compare.out" 2>&1 < /dev/null
        echo "$(date '+%F %T') exited ($?)" >> "$D/compare.out"
        [ -f "$D/compare.on" ] && sleep 30
    done
}

shell() {     # the one console: reads the bots, never controls them; restarts if it ever exits
    while [ -f "$D/compare.on" ]; do
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift shell --port 8787 >> "$D/shell.out" 2>&1 < /dev/null
        [ -f "$D/compare.on" ] && sleep 5
    done
}

REPORT_AT=8    # hour of the morning report
LABEL=com.nightshift.dryrun
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

reports() {
    local day out
    while [ -f "$D/compare.on" ]; do
        day=$(date +%Y%m%d); out="$D/hindsight-$day.md"
        if [ "$(date +%H)" -ge "$REPORT_AT" ] && [ ! -f "$out" ]; then
            echo "$(date '+%F %T') hindsight report" >> "$D/reports.out"
            PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift hindsight "$D" --hours 24 --out "$out" \
                > /dev/null 2>> "$D/reports.out" || rm -f "$out"
        fi
        sleep 300
    done
}

pids() { pgrep -f "nightshift run --trade dry-run .*--compare" ; }
loop_pids() { pgrep -f "dryrun.sh _loop" ; }
report_pids() { pgrep -f "dryrun.sh _reports" ; }
shell_pids() { pgrep -f "dryrun.sh _shell" ; }

quit() {    # 1st Ctrl-C: sell open dry-run positions + write reports and safety caches; 2nd: quit the dashboard
    for pid in $(pids); do
        kill -INT "$pid"
        for _ in $(seq 60); do                   # give it up to a minute to finish cleanly
            tail -1 "$D/compare.out" 2>/dev/null | grep -q "dashboard still up" && break
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        kill -INT "$pid" 2>/dev/null
    done
}

autostart_on() {
    local root
    root=$(pwd -P)                           # the real folder, not a shortcut to it
    case "$root" in "$HOME"/Desktop*|"$HOME"/Documents*|"$HOME"/Downloads*)
        echo "macOS keeps login items out of $root: move the project (e.g. to ~/nightshift) first"; exit 1 ;; esac
    mkdir -p "$(dirname "$PLIST")"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key><array><string>/bin/bash</string><string>$root/tools/dryrun.sh</string><string>_resume</string></array>
    <key>WorkingDirectory</key><string>$root</string>
    <key>RunAtLoad</key><true/>
    <key>AbandonProcessGroup</key><true/>
    <key>StandardOutPath</key><string>$root/$D/autostart.out</string>
    <key>StandardErrorPath</key><string>$root/$D/autostart.out</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
    launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "autostart on: resumes at every log-in ($PLIST)"
}

case "${1:-status}" in
    _loop)    loop ;;
    _reports) reports ;;
    _shell)   shell ;;
    _resume)                                 # the login item: carry on unless it was stopped by hand
        echo "$(date '+%F %T') login"
        if [ -f "$D/compare.on" ]; then "$0" start; else echo "stopped by hand before; staying stopped"; fi ;;
    autostart)
        case "${2:-}" in
            on)  autostart_on ;;
            off) launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null; rm -f "$PLIST"; echo "autostart off" ;;
            *)   [ -f "$PLIST" ] && echo "autostart: on" || echo "autostart: off" ;;
        esac ;;
    start)
        touch "$D/compare.on"
        # own sessions: they keep running when the editor or terminal that started them closes
        if [ -n "$(loop_pids)" ]; then echo "dry run already running"; else     # the loop, not just the bot:
                                                                                # it may be in its 30 s restart wait
            perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _loop > /dev/null 2>&1 &
            sleep 2
        fi
        if [ -z "$(report_pids)" ]; then
            perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _reports > /dev/null 2>&1 &
        fi
        if [ -z "$(shell_pids)" ]; then
            perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _shell > /dev/null 2>&1 &
        fi
        "$0" status ;;
    stop)    rm -f "$D/compare.on"; quit; for pid in $(report_pids) $(shell_pids); do kill "$pid"; done
             pkill -f "nightshift shell --port 8787" 2>/dev/null
             for pid in $(loop_pids); do kill "$pid" 2>/dev/null; done ;;
    restart) quit; echo "restarting: the loop starts it again in 30 s, on the current code" ;;
    status)
        p=$(pids | head -1)
        if [ -n "$p" ]; then echo "running (pid $p) · one console http://127.0.0.1:8787 (this bot's own page :8788)"
        elif [ -n "$(loop_pids)" ]; then echo "restarting (back within 30 s)"; else echo "stopped"; fi
        if [ -n "$(shell_pids)" ]; then echo "one console: on · http://127.0.0.1:8787"; else echo "one console: off"; fi
        if [ -n "$(report_pids)" ]; then echo "morning report: on, daily from 0$REPORT_AT:00 · last: $(ls -t "$D"/hindsight-*.md 2>/dev/null | head -1)"; else echo "morning report: off"; fi
        [ -f "$PLIST" ] && echo "autostart: on (resumes after a restart)" || echo "autostart: off (tools/dryrun.sh autostart on)" ;;
    *) echo "usage: $0 start|stop|restart|status|autostart on|off"; exit 2 ;;
esac
