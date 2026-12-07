#!/usr/bin/env bash
# v24.21: runs ON a Linux VPS (uploaded + executed by the app's own "Host on your VPS" page, api/app/services/vpscli.py).
# Does the same three things run_linux.sh/scripts/local_run.py already do for a local PC - installs Python if missing,
# makes a venv, installs this project's requirements - then, because a VPS has no one sitting at it to keep a terminal
# open, adds ONE more step a desktop never needs: a systemd service so the app survives a reboot.
#
# You can also just read this file and run it yourself by hand; it does not have to come from the app's UI.
#
# Expects these already set in the environment (the app sets them before calling this script):
#   APP_DIR    folder to install into, e.g. /opt/aio-autonomous-business-framework
#   ZIP_PATH   the project's api/ folder, zipped
#   ENV_PATH   a ready-made .env file (SECRET_KEY, INTERNAL_API_KEY, ADMIN_USERNAME, ADMIN_PASSWORD, PORT, ...)
#   PORT       which port uvicorn should listen on
set -u
APP_DIR="${APP_DIR:?APP_DIR not set}"
ZIP_PATH="${ZIP_PATH:?ZIP_PATH not set}"
ENV_PATH="${ENV_PATH:?ENV_PATH not set}"
PORT="${PORT:-8000}"
SERVICE_NAME="aio-autonomous-business"

say() { echo ">> $*"; }
die() { echo "FAIL: $*"; exit 1; }

say "Step 1/6: Python check"
PYBIN=""
for cand in python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then PYBIN="$cand"; break; fi
done
if [ -z "$PYBIN" ]; then
  say "Python 3 nahi mila - install karne ki koshish kar rahe hain..."
  if command -v apt-get >/dev/null 2>&1; then
    (sudo -n true 2>/dev/null && SUDO=sudo || SUDO="")
    $SUDO apt-get update -y >/dev/null 2>&1
    $SUDO apt-get install -y python3 python3-venv python3-pip >/dev/null 2>&1
  elif command -v dnf >/dev/null 2>&1; then
    (sudo -n true 2>/dev/null && SUDO=sudo || SUDO="")
    $SUDO dnf install -y python3 python3-pip >/dev/null 2>&1
  elif command -v yum >/dev/null 2>&1; then
    (sudo -n true 2>/dev/null && SUDO=sudo || SUDO="")
    $SUDO yum install -y python3 python3-pip >/dev/null 2>&1
  else
    die "Koi jaana-pehchana package manager (apt/dnf/yum) nahi mila - Python 3.11+ khud install karo, phir dubara try karo."
  fi
  command -v python3 >/dev/null 2>&1 || die "Python install nahi ho paya. Khud 'python3' install karke dubara try karo."
  PYBIN=python3
fi
say "Mila: $($PYBIN --version 2>&1)"

say "Step 2/6: Unpacking code into $APP_DIR"
mkdir -p "$APP_DIR" || die "Nahi bana paye: $APP_DIR (sudo/root se chalao)"
if command -v unzip >/dev/null 2>&1; then
  unzip -o -q "$ZIP_PATH" -d "$APP_DIR" || die "Unzip fail ho gaya"
else
  $PYBIN -m zipfile -e "$ZIP_PATH" "$APP_DIR" || die "Unzip (python) fail ho gaya"
fi
[ -f "$APP_DIR/api/app/main.py" ] || die "Unzip ke baad api/app/main.py nahi mila - zip corrupt ho sakta hai"

say "Step 3/6: Writing .env"
cp "$ENV_PATH" "$APP_DIR/api/.env" || die ".env copy nahi hua"

say "Step 4/6: Virtual environment + packages (pehli baar 1-3 minute lag sakte hain)"
VENV_DIR="$APP_DIR/venv"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  $PYBIN -m venv "$VENV_DIR" 2>/dev/null
  if [ ! -x "$VENV_DIR/bin/python" ]; then
    say "venv module missing lag raha hai, python3-venv install kar rahe hain..."
    if command -v apt-get >/dev/null 2>&1; then
      (sudo -n true 2>/dev/null && SUDO=sudo || SUDO="")
      $SUDO apt-get install -y python3-venv >/dev/null 2>&1
    fi
    $PYBIN -m venv "$VENV_DIR" || die "Virtual environment nahi ban paya"
  fi
fi
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip || true
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check -q -r "$APP_DIR/api/requirements.txt" || die "pip install fail ho gaya - internet check karo"

say "Step 5/6: systemd service set up kar rahe hain"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
if [ "$(id -u)" != "0" ]; then
  die "Yeh step root/sudo maangta hai - VPS user root hona chahiye (ya sudo access ho)."
fi
cat > "$UNIT_PATH" <<EOF
[Unit]
Description=AIO Autonomous Business Framework
After=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}/api
ExecStart=${VENV_DIR}/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips=*
Restart=on-failure
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload || die "systemctl daemon-reload fail ho gaya"
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
systemctl restart "$SERVICE_NAME" || die "Service start nahi hui - 'journalctl -u ${SERVICE_NAME}' se log dekho"

say "Step 6/6: Health check"
OK=0
for i in $(seq 1 20); do
  sleep 1.5
  if systemctl is-active --quiet "$SERVICE_NAME" && curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    OK=1
    break
  fi
done
if [ "$OK" = "1" ]; then
  say "Service chal rahi hai aur /health theek jawab de raha hai."
  echo "AIO_SETUP_OK"
  exit 0
else
  say "Service start hui par 20 second mein healthy nahi hui. 'journalctl -u ${SERVICE_NAME} -n 50' se log dekho."
  exit 1
fi
