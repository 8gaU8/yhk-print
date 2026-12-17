#!/bin/sh
# Copy the code to a Raspberry Pi and restart its HTTP server, installing it the first time.
# Usage: ./update-pi.sh [user@host]   (default pi@pi.local). Asks for the Pi's sudo password.
set -eu
host=${1:-pi@pi.local}
cd "$(dirname "$0")"
scp -r src/yhk_print yhk-print.service "$host:yhk-print/"
ssh -t "$host" 'sudo cp ~/yhk-print/yhk-print.service /etc/systemd/system/ &&
  sudo systemctl daemon-reload && sudo systemctl enable yhk-print &&
  sudo systemctl restart yhk-print && sleep 2 && systemctl is-active yhk-print'
