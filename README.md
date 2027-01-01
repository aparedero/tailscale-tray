# tailscale-tray

Tailscale tray icon for Linux.

![Tailscale tray menu](screenshot.png)

## Features

- The icon shows whether Tailscale is connected (checked every 10 seconds).
- Connect, disconnect and choose an exit node.
- List the online machines, with this one marked, plus the tailnet name and MagicDNS domain.
- Get a desktop notification when a machine goes online or offline.
- Ping all online machines and show each latency in milliseconds.
- Open the Tailscale admin console.
- Confirm each copy with a short tooltip.
- Show or hide each menu element from **Settings**.

| Click on | Result |
|----------|--------|
| A machine row or **IP** | Copies its IP address |
| **DNS** | Copies its full MagicDNS name |
| **SSH** | Opens a terminal with `ssh` to it, using your local user name unless `~/.ssh/config` says otherwise |
| The tailnet line | Copies the MagicDNS domain |
| **Ping all** | Shows the latency to each machine; `relay` means the reply came through a relay, not a direct path |
| **Refresh** | Updates the list without closing the menu |
| **Settings** | Chooses what the menu shows and whether to notify; saved in `~/.config/tailscale-tray/settings.json` |

It uses 20 to 26 MB of RAM (PSS), mostly GTK, and under 1% of one core (measured on one machine).

## Requirements

- A desktop with XApp status icon support. Tested only on Linux Mint (Cinnamon), with Python 3.14 and Tailscale 1.106.6.
- Tailscale installed and logged in.
- System Python 3 with PyGObject and XApp. Mint ships them; on other Debian-based systems:

  ```bash
  sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-xapp-1.0 xdg-utils libnotify-bin openssh-client
  ```

- To connect, disconnect and set exit nodes without `sudo`, your user must be a Tailscale operator:

  ```bash
  sudo tailscale set --operator=$USER
  ```

## Install

```bash
git clone https://github.com/aparedero/tailscale-tray.git
cd tailscale-tray
./install.sh
```

The script copies the app to `~/.local/bin`, starts it and sets it to start on login. Run it again to update.

If you run `tailscale systray` as a user service, use this instead to disable it and avoid two icons:

```bash
./install.sh --replace-official
```

## Exit nodes

To offer a machine as an exit node, run this on it and approve it in the admin console:

```bash
sudo tailscale set --advertise-exit-node
```

A Linux exit node also needs [IP forwarding enabled](https://tailscale.com/kb/1103/exit-nodes).

## Uninstall

```bash
pkill -f tailscale-tray.py
rm ~/.local/bin/tailscale-tray.py ~/.config/autostart/tailscale-tray.desktop
rm -rf ~/.config/tailscale-tray
```

To restore the official icon:

```bash
systemctl --user enable --now tailscale-systray.service
```

## Development

GitHub Actions runs these checks on every push and pull request:

```bash
uvx ruff@0.17.8 check .
uvx --from shellcheck-py shellcheck install.sh
/usr/bin/python3 tailscale-tray.py --test
```

## License

[MIT](LICENSE)
