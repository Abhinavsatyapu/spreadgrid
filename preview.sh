#!/bin/bash
# Local UI preview only: no broker keys, sim paper, port 8794.
cd "$(dirname "$0")"
PREVIEW_SECRET=${PREVIEW_SECRET:-$(cat .preview-secret 2>/dev/null)}
env -i PATH="$PATH" HOME="$HOME" PORT=8794 NODE_ENV=development PORTAL_FIXTURE=${PORTAL_FIXTURE:-1} \
  DESK_AUTO=${DESK_AUTO:-on} PORTAL_INGEST_SECRET="$PREVIEW_SECRET" OMM_PAPER=0 OMM_MOCK=1 KEEP_AWAKE=off ALPACA_PAPER=true \
  DOTENV_CONFIG_PATH=/nonexistent node server.js
