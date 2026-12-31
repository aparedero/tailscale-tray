#!/bin/bash
# Install tailscale-tray for the current user. Use --replace-official to disable `tailscale systray`.
set -euo pipefail
cd "$(dirname "$0")"

[ "$(id -u)" -ne 0 ] || { echo "Run as your user, not with sudo." >&2; exit 1; }
command -v tailscale >/dev/null || { echo "Tailscale is not installed." >&2; exit 1; }
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("XApp", "1.0"); from gi.repository import Gtk, XApp' 2>/dev/null ||
    { echo "Missing libraries: sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-xapp-1.0" >&2; exit 1; }

bin="$HOME/.local/bin/tailscale-tray.py"
install -Dm755 tailscale-tray.py "$bin"
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/tailscale-tray.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Tailscale Machines
Exec="$bin"
Icon=network-vpn
X-GNOME-Autostart-enabled=true
EOF

if [ "${1:-}" = "--replace-official" ]; then
    systemctl --user disable --now tailscale-systray.service
fi

pkill -f "^/usr/bin/python3 $bin" || true
setsid -f "$bin" >/dev/null 2>&1
echo "Installed and running: $bin"
grep -q "\"OperatorUser\": \"$USER\"" < <(tailscale debug prefs 2>/dev/null) ||
    echo "To connect and switch exit nodes without sudo: sudo tailscale set --operator=$USER"
