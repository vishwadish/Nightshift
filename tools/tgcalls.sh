#!/bin/bash
# The Telegram discovery experiment, kept going: paper only, in its own process. No wallet, no passphrase, no Telegram login, and nothing is sent.
#
#   tools/tgcalls.sh start | stop | restart | status | report
#
# It reads t.me/s/faycalldegen every minute, puts each first-time Solana contract on a watch list, records what it did next (lane A), and runs four
# paper lanes that can only buy on Nightshift's own signal (B to E). A post is never a reason to buy. Settings: config/tgcalls.toml. Rules it's judged
# by: logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md: commit that first, because the count starts at the first poll after it's on GitHub.
# It writes only to state-tgcalls*/ and logs/tgcalls/, and only reads the Solana bot's tapes and logs, so it can't affect any other lane.
# If it exits it starts again 60 s later. It doesn't come back by itself after a log-in: run `start` again.

cd "$(dirname "$0")/.."
D=logs/tgcalls
mkdir -p "$D"

loop() {
    while [ -f "$D/tgcalls.on" ]; do
        echo "$(date '+%F %T') start" >> "$D/run.out"
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.tgcalls run >> "$D/run.out" 2>&1 < /dev/null
        echo "$(date '+%F %T') exited ($?)" >> "$D/run.out"
        [ -f "$D/tgcalls.on" ] && sleep 60
    done
}

pids() { pgrep -f "nightshift.tgcalls run" ; }
loop_pids() { pgrep -f "tgcalls.sh _loop" ; }

quit() {
    for pid in $(pids); do
        kill -TERM "$pid"
        for _ in $(seq 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    done
}

case "${1:-status}" in
    _loop) loop ;;
    start)
        [ -n "$(git log -1 --format=%h -- logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md 2>/dev/null)" ] || echo "warning: logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md isn't committed yet, so nothing collected now can count toward its test"
        touch "$D/tgcalls.on"
        if [ -n "$(loop_pids)" ]; then echo "already running"; else
            perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _loop > /dev/null 2>&1 &
            sleep 2
        fi
        "$0" status ;;
    stop)    rm -f "$D/tgcalls.on"; quit; for p in $(loop_pids); do kill "$p" 2>/dev/null; done ;;
    restart) quit; echo "restarting: back in 60 s, on the current code" ;;
    status)
        p=$(pids | head -1)
        if [ -n "$p" ]; then echo "running (pid $p)"; elif [ -n "$(loop_pids)" ]; then echo "restarting"; else echo "stopped"; fi
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.tgcalls status ;;
    report)  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift.tgcalls report --out "$D/report-$(date +%Y%m%d-%H%M).md" ;;
    *) echo "usage: $0 start|stop|restart|status|report"; exit 2 ;;
esac
