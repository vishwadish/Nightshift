#!/bin/bash
# The CoinGecko top-movers experiment, kept going: paper only, in its own process. No wallet, no passphrase, and nothing is sent.
#
#   tools/movers.sh start | stop | restart | status | report
#
# It polls CoinGecko's Solana list every 15 minutes (about 113 credits a day, capped at 150), follows each mover's price on
# DexScreener for 24 hours, and runs two paper lanes on them. Settings: config/movers.toml. Rules it's judged by:
# logs/research/PREREGISTERED-2026-10-30-top-movers.md. It writes only to state-movers*/ and logs/movers/, and only reads the
# Solana bot's tapes and logs, so starting or stopping it can't affect any other lane. If it exits it starts again 60 s later.
# It doesn't come back by itself after a log-in: run `start` again.

cd "$(dirname "$0")/.."
D=logs/movers
mkdir -p "$D"

loop() {
    while [ -f "$D/movers.on" ]; do
        echo "$(date '+%F %T') start" >> "$D/run.out"
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.movers run >> "$D/run.out" 2>&1 < /dev/null
        echo "$(date '+%F %T') exited ($?)" >> "$D/run.out"
        [ -f "$D/movers.on" ] && sleep 60
    done
}

pids() { pgrep -f "nightshift.movers run" ; }
loop_pids() { pgrep -f "movers.sh _loop" ; }

quit() {
    for pid in $(pids); do
        kill -TERM "$pid"
        for _ in $(seq 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    done
}

case "${1:-status}" in
    _loop) loop ;;
    start)
        [ -n "$(git log -1 --format=%h -- logs/research/PREREGISTERED-2026-10-30-top-movers.md 2>/dev/null)" ] || echo "warning: logs/research/PREREGISTERED-2026-10-30-top-movers.md isn't committed yet, so nothing collected now can count toward its test"
        touch "$D/movers.on"
        if [ -n "$(loop_pids)" ]; then echo "already running"; else
            perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _loop > /dev/null 2>&1 &
            sleep 2
        fi
        "$0" status ;;
    stop)    rm -f "$D/movers.on"; quit; for p in $(loop_pids); do kill "$p" 2>/dev/null; done ;;
    restart) quit; echo "restarting: back in 60 s, on the current code" ;;
    status)
        p=$(pids | head -1)
        if [ -n "$p" ]; then echo "running (pid $p)"; elif [ -n "$(loop_pids)" ]; then echo "restarting"; else echo "stopped"; fi
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.movers status ;;
    report)  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.movers report --out "$D/report-$(date +%Y%m%d-%H%M).md" ;;
    *) echo "usage: $0 start|stop|restart|status|report"; exit 2 ;;
esac
