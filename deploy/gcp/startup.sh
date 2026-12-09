#!/usr/bin/env bash
# Runs on the Google Cloud e2-micro VM at every boot (as root). Installs the app once, keeps it running (systemd) and pulls new code from GitHub
# every 30 min (the local run file pushes there). Settings come from the VM's metadata (see deploy/gcp/README.md); nothing secret is in this file.
set -euo pipefail
md() { curl -fs -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1" || true; }
REPO="$(md repo)"            # e.g. Vishal8736/cheaperdeals-api
[ -n "$REPO" ] || { echo "metadata 'repo' missing"; exit 1; }
APP=/opt/aio
if [ ! -f /swapfile ]; then  # 1 GB RAM is tight: 2 GB swap keeps pip and the app from being killed
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi
swapon /swapfile 2>/dev/null || true
if [ ! -d "$APP/.git" ]; then
  apt-get update -y && apt-get install -y git python3-venv python3-pip curl
  TOKEN="$(md repo-token)"
  URL="https://github.com/$REPO.git"; [ -n "$TOKEN" ] && URL="https://x-access-token:$TOKEN@github.com/$REPO.git"
  git clone --depth 1 "$URL" "$APP"
fi
cd "$APP"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r api/requirements.txt
{
  echo "APP_ENV=production"
  echo "INTERNAL_SCHEDULER=true"
  echo "SECRET_KEY=$( [ -f /etc/aio.secret ] && cat /etc/aio.secret || (head -c 32 /dev/urandom | base64 | tr -d '\n=+/' | tee /etc/aio.secret) )"
  for k in ADMIN_USERNAME ADMIN_PASSWORD DATABASE_URL INTERNAL_API_KEY PUBLIC_URL CJ_API_KEY APP_TIMEZONE DRY_RUN; do
    v="$(md "$k")"; [ -n "$v" ] && echo "$k=$v"
  done
} > /etc/aio.env
chmod 600 /etc/aio.env
cat > /etc/systemd/system/aio.service <<UNIT
[Unit]
Description=AIO Autonomous Business Framework
After=network-online.target
[Service]
WorkingDirectory=$APP/api
EnvironmentFile=/etc/aio.env
ExecStart=$APP/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 80 --workers 1 --no-access-log --proxy-headers
AmbientCapabilities=CAP_NET_BIND_SERVICE
Restart=always
RestartSec=5
MemoryMax=800M
[Install]
WantedBy=multi-user.target
UNIT
cat > /usr/local/bin/aio-update <<'UPD'
#!/usr/bin/env bash
cd /opt/aio
git fetch -q --depth 1 origin && [ "$(git rev-parse HEAD)" != "$(git rev-parse FETCH_HEAD)" ] || exit 0
git reset -q --hard FETCH_HEAD && .venv/bin/pip install -q -r api/requirements.txt && systemctl restart aio
UPD
chmod +x /usr/local/bin/aio-update
cat > /etc/systemd/system/aio-update.service <<UNIT
[Service]
Type=oneshot
ExecStart=/usr/local/bin/aio-update
UNIT
cat > /etc/systemd/system/aio-update.timer <<UNIT
[Timer]
OnBootSec=10min
OnUnitActiveSec=30min
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now aio.service aio-update.timer
