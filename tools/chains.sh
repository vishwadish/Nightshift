#!/bin/bash
# ARCHIVED 30 Oct: stopped to concentrate on Solana and save API credits. Code, logs (logs/chains/) and state folders
# are all kept; `tools/chains.sh start` brings them back, with their sidebar entries and the comparison on Compare.
#
# The same rules on Ethereum, Base and BNB Chain: paper trading on each chain's live market, nothing is ever sent
# and no wallet is used. One bot process per chain, each running config/compare-chains.toml (the router rules real
# money runs on Solana, and the 28 Oct live rules), so the results line up with the Solana dry run of the same ids.
#
#   tools/chains.sh start | stop | restart | status
#
#   in the one console, http://127.0.0.1:8787: ETH, BASE, BNB in its sidebar (their own pages :8791, :8792, :8793)
#   compared:  Compare in the same sidebar, or .venv/bin/python tools/research/chains_report.py
#
# Safety checks come from GoPlus (RugCheck is Solana only), mapped onto the same rug rules. Costs: each pool's own
# fee where GoPlus knows the pool (else 1% a side, 0.3% from $1M of liquidity), the token's buy and sell tax, and the
# chain's network fee per swap, measured 29 Oct: Ethereum ~$0.08 (0.17 gwei), Base ~$0.01, BNB Chain ~$0.01.
# Discovery: GeckoTerminal's free tier first; when it refuses, CoinGecko's paid API (your key), up to 300 calls a day
# per chain, plus 100 a day reading who's buying each flagged token (nightshift/feeds/coingecko.py has the monthly budget). Logs, tapes: logs/chains/<chain>/. A process that
# exits starts again 30 s later.

cd "$(dirname "$0")/.."
D=logs/chains
mkdir -p "$D"
CHAINS="ethereum base bsc"
port() { case "$1" in ethereum) echo 8791 ;; base) echo 8792 ;; bsc) echo 8793 ;; esac; }
gas() { case "$1" in ethereum) echo 0.10 ;; *) echo 0.02 ;; esac; }

loop() {
    local c=$1 stamp
    mkdir -p "$D/$c"
    while [ -f "$D/chains.on" ]; do
        stamp=$(date +%Y%m%d-%H%M%S)
        echo "$(date '+%F %T') start" >> "$D/$c/run.out"
        PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m nightshift run --trade paper --feed live --config config/live.toml \
            --chain "$c" --hours 0 --balance 100 --serve --port "$(port "$c")" \
            --compare config/compare-chains.toml --log-dir "$D/$c" --tape "$D/$c/tape-$stamp.jsonl" \
            --set 'exec.dex_fee_tiers=[[0,1.0],[1000000,0.3]]' --set exec.network_fee_usd="$(gas "$c")" \
            --set live.on_stop=keep --set run.coingecko_per_day=300 --set run.coingecko_trades_per_day=100 >> "$D/$c/run.out" 2>&1 < /dev/null
        echo "$(date '+%F %T') exited ($?)" >> "$D/$c/run.out"
        [ -f "$D/chains.on" ] && sleep 30
    done
}

pids() { pgrep -f "nightshift run --trade paper .*--chain $1 " ; }
loop_pids() { pgrep -f "chains.sh _loop $1" ; }

quit() {    # Ctrl-C each bot: it writes its reports and safety cache, then a second one closes its dashboard
    local c=$1 pid
    for pid in $(pids "$c"); do
        kill -INT "$pid"
        for _ in $(seq 30); do
            tail -1 "$D/$c/run.out" 2>/dev/null | grep -q "dashboard still up" && break
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        kill -INT "$pid" 2>/dev/null
    done
}

case "${1:-status}" in
    _loop) loop "$2" ;;
    start)
        touch "$D/chains.on"
        for c in $CHAINS; do
            if [ -n "$(loop_pids "$c")" ]; then echo "$c already running"; else
                perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' bash "$0" _loop "$c" > /dev/null 2>&1 &
            fi
        done
        sleep 3; "$0" status ;;
    stop)    rm -f "$D/chains.on"; for c in $CHAINS; do quit "$c"; for p in $(loop_pids "$c"); do kill "$p" 2>/dev/null; done; done ;;
    restart) for c in $CHAINS; do quit "$c"; done; echo "restarting: back in 30 s, on the current code" ;;
    status)
        for c in $CHAINS; do
            p=$(pids "$c" | head -1)
            if [ -n "$p" ]; then echo "$c: running (pid $p) · http://127.0.0.1:$(port "$c")"
            elif [ -n "$(loop_pids "$c")" ]; then echo "$c: restarting"; else echo "$c: stopped"; fi
        done ;;
    *) echo "usage: $0 start|stop|restart|status"; exit 2 ;;
esac
