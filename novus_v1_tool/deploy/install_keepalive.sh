#!/bin/sh
# Install the 07 keep-alive as a systemd service on a Raspberry Pi (or any Linux with Python 3.8+).
#   sh deploy/install_keepalive.sh          dry run: listens, logs, sends nothing
#   sh deploy/install_keepalive.sh --send   answers 07 when nobody else does
# Run from the novus_v1_tool folder. Uninstall: sudo systemctl disable --now novus-keepalive
set -e
DIR=$(cd "$(dirname "$0")/.." && pwd)
SEND=""
[ "$1" = "--send" ] && SEND="--send"
python3 -c 'import sys; assert sys.version_info >= (3, 8), "Python 3.8+ needed"'
[ -f "$DIR/novus_keepalive.py" ] && [ -f "$DIR/novus_join03.py" ] || { echo "novus_keepalive.py / novus_join03.py missing in $DIR"; exit 1; }
mkdir -p "$DIR/captures"
sed -e "s|@USER@|$(id -un)|" -e "s|@DIR@|$DIR|g" -e "s|@SEND@|$SEND|" "$DIR/deploy/novus-keepalive.service" \
  | sudo tee /etc/systemd/system/novus-keepalive.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable novus-keepalive
sudo systemctl restart novus-keepalive
echo "installed (${SEND:-dry run}). Follow it with: journalctl -u novus-keepalive -f"
