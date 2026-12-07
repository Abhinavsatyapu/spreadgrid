#!/bin/bash
# =====================================================================
#  Grid Desk on an Oracle Cloud "Always Free" VM (Ubuntu 22.04 / 24.04).
#  Paste this whole file into "Show advanced options → Management →
#  Initialization script (cloud-init)" when you create the instance.
#
#  1. Fill in the four values in the SETTINGS block below first.
#  2. It installs Node 22 + Caddy, downloads the desk from GitHub,
#     runs it as a service that restarts itself, serves it over HTTPS at
#     https://<your-ip-with-dashes>.sslip.io, and pulls + redeploys new
#     code from the grid-desk branch every 5 minutes (like Render did).
#  Progress log on the VM:  sudo tail -f /var/log/griddesk-setup.log
# =====================================================================
set -euo pipefail
exec > >(tee -a /var/log/griddesk-setup.log) 2>&1

# ---------------- SETTINGS: fill these in ----------------
DASHBOARD_PASSWORD="change-me-to-a-long-password"   # the password you type to open the desk
ALPACA_KEY_ID=""            # optional: Alpaca paper key (US stocks + US options)
ALPACA_SECRET_KEY=""        # optional
PORTAL_INGEST_SECRET=""     # optional: same value as on Render, for the portal Chrome extension
# ----------------------------------------------------------

REPO="https://github.com/Abhinavsatyapu/spreadgrid.git"
BRANCH="grid-desk"
APP=/opt/griddesk
USER_NAME=griddesk

echo "== $(date -u) Grid Desk setup starting"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y curl git ca-certificates gnupg debian-keyring debian-archive-keyring apt-transport-https iptables-persistent

# Node.js 22
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs

# Caddy (automatic HTTPS)
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
apt-get update -y && apt-get install -y caddy

# Oracle's Ubuntu images block inbound traffic in iptables: open 80 and 443
iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT || true
iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT || true
netfilter-persistent save || true

# App user + code
id -u $USER_NAME >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin $USER_NAME
if [ ! -d $APP/.git ]; then git clone --branch $BRANCH --depth 50 $REPO $APP; fi
cd $APP && npm ci --omit=dev
chown -R $USER_NAME:$USER_NAME $APP

PUBLIC_IP=$(curl -s https://api.ipify.org || curl -s https://ifconfig.me)
HOST="$(echo "$PUBLIC_IP" | tr '.' '-').sslip.io"
echo "== public address: https://$HOST"

# Secrets live only on this VM (not in GitHub)
cat > /etc/griddesk.env <<EOF
NODE_ENV=production
PORT=3000
REQUIRE_PASSWORD=1
DASHBOARD_PASSWORD=$DASHBOARD_PASSWORD
PUBLIC_URL=https://$HOST
KEEP_AWAKE=off
PORTAL_FIXTURE=0
ALPACA_PAPER=true
ALPACA_FEED=iex
ALPACA_KEY_ID=$ALPACA_KEY_ID
ALPACA_SECRET_KEY=$ALPACA_SECRET_KEY
PORTAL_INGEST_SECRET=$PORTAL_INGEST_SECRET
EOF
chmod 600 /etc/griddesk.env

# Service: restarts on crash and at boot
cat > /etc/systemd/system/griddesk.service <<EOF
[Unit]
Description=Grid Desk
After=network-online.target
Wants=network-online.target
[Service]
User=$USER_NAME
WorkingDirectory=$APP
EnvironmentFile=/etc/griddesk.env
ExecStart=/usr/bin/node server.js
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF

# HTTPS in front (Let's Encrypt certificate for the sslip.io name, renewed automatically)
cat > /etc/caddy/Caddyfile <<EOF
$HOST {
  encode gzip
  reverse_proxy 127.0.0.1:3000
}
EOF

# Auto-deploy: every 5 minutes, pull grid-desk; reinstall + restart only if the code changed
cat > /usr/local/bin/griddesk-update <<'EOF'
#!/bin/bash
set -e
cd /opt/griddesk
G="sudo -u griddesk git"            # run git as the owner (avoids git's "dubious ownership" refusal)
OLD=$($G rev-parse HEAD)
$G fetch -q origin grid-desk && $G reset -q --hard origin/grid-desk
NEW=$($G rev-parse HEAD)
if [ "$OLD" != "$NEW" ]; then
  echo "$(date -u) deploying $NEW"
  sudo -u griddesk npm ci --omit=dev --silent
  systemctl restart griddesk
fi
EOF
chmod +x /usr/local/bin/griddesk-update
chown -R $USER_NAME:$USER_NAME $APP
cat > /etc/systemd/system/griddesk-update.service <<EOF
[Unit]
Description=Pull and redeploy Grid Desk
[Service]
Type=oneshot
ExecStart=/usr/local/bin/griddesk-update
EOF
cat > /etc/systemd/system/griddesk-update.timer <<EOF
[Unit]
Description=Check GitHub for a new Grid Desk version every 5 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now griddesk.service griddesk-update.timer
systemctl restart caddy
echo "$HOST" > /etc/griddesk.host
echo "== $(date -u) Grid Desk is up: https://$HOST  (log in with your DASHBOARD_PASSWORD)"
