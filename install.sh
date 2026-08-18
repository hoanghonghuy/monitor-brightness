#!/usr/bin/env bash
# Cài monitor-brightness: symlink bin + desktop + ddcutilrc
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
DDCUTILRC="$HOME/.ddcutilrc"

mkdir -p "$BIN_DIR" "$APP_DIR"

link_bin() {
  local name="$1"
  ln -sf "$ROOT/bin/$name" "$BIN_DIR/$name"
  chmod +x "$ROOT/bin/$name"
}

for script in \
  ddcutil-run \
  brightness-set \
  brightness-set-both \
  brightness-up \
  brightness-down \
  brightness-list \
  bs1 \
  bs2 \
  bsb \
  monitor-brightness
do
  link_bin "$script"
done

ln -sf "$ROOT/ddcutilrc" "$DDCUTILRC"

rm -f "$APP_DIR/monitor-brightness.desktop"
sed "s|^Exec=.*|Exec=$BIN_DIR/monitor-brightness|" "$ROOT/monitor-brightness.desktop" \
  > "$APP_DIR/monitor-brightness.desktop"

if command -v update-desktop-database >/dev/null; then
  update-desktop-database "$APP_DIR" 2>/dev/null || true
fi

echo "Đã cài monitor-brightness:"
echo "  GUI:  monitor-brightness"
echo "  CLI:  bs1 / bs2 / bsb <0-100>"
echo "  Bin:  $BIN_DIR"
echo ""
echo "Yêu cầu: ddcutil (sudo apt install ddcutil)"
echo "Quyền i2c: sudo ddcutil install-non-root  (nếu chưa có)"
