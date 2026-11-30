#!/usr/bin/env bash
# Public HTTPS tunnel to the local (password-protected) dashboard on 127.0.0.1:8091.
#  - ngrok, when state/ngrok.env exists (NGROK_AUTHTOKEN=..., chmod 600, gitignored). Works from this box
#    because it runs over TLS on port 443.
#  - otherwise a Cloudflare quick tunnel (needs outbound port 7844, which this box's network blocks).
# The URL changes on every (re)start; a watcher writes the current one to state/dash_url.txt
# (history in state/dash_url_history.txt).
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
LOG=state/tunnel.log
: > "$LOG"; rm -f state/dash_url.txt
MAIN=$$
OUT=logs/sg-tunnel.log; OFF=$(( $(stat -c %s "$OUT" 2>/dev/null || echo 0) + 1 ))
( last=""; while kill -0 $MAIN 2>/dev/null; do
    u=$( { tail -c +$OFF "$OUT" 2>/dev/null; cat "$LOG"; } | grep -oE 'https://[a-z0-9-]+\.(trycloudflare\.com|ngrok-free\.app|ngrok-free\.dev|ngrok\.app|ngrok\.io)' | grep -v api.trycloudflare | tail -1)
    if [ -n "$u" ] && [ "$u" != "$last" ]; then echo "$u" > state/dash_url.txt; echo "$(date -Is) $u" >> state/dash_url_history.txt; last=$u; fi
    sleep 2; done ) &
if [ -f state/ngrok.env ]; then
  set -a; . state/ngrok.env; set +a
  # the box's network proxy breaks ngrok's CRL download, so skip CRL checks (TLS + ngrok CA pinning still apply)
  printf 'version: "2"\ncrl_noverify: true\n' > state/ngrok.yml
  exec "$(command -v ngrok || echo /home/box/.local/bin/ngrok)" http 127.0.0.1:8091 --config state/ngrok.yml --log "$LOG" --log-format logfmt
fi
exec "$(command -v cloudflared || echo /home/box/.local/bin/cloudflared)" tunnel --no-autoupdate --protocol http2 --logfile "$LOG" --url http://127.0.0.1:8091
