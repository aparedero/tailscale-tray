#!/usr/bin/python3
"""Tray icon: lists online Tailscale machines and copies their IP."""
import json
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("XApp", "1.0")
from gi.repository import Gdk, GLib, Gtk, XApp

ADMIN_URL = "https://login.tailscale.com/admin/machines"


STATES = {"Running": "connected", "Stopped": "disconnected",
          "NeedsLogin": "logged out (run: tailscale login)", "Starting": "connecting"}

TRAY = None  # XApp.StatusIcon, created at startup
SEEN = None  # online machine names at the previous poll


def show_state(state):
    if TRAY is None:
        return
    connected = state == "Running"
    TRAY.set_icon_name("network-vpn-symbolic" if connected else "network-vpn-disconnected-symbolic")
    TRAY.set_tooltip_text(f"Tailscale: {STATES.get(state, state or 'unavailable')}")


def poll():
    try:
        state, _tailnet, peers, _exits = fetch()
    except (OSError, subprocess.SubprocessError, ValueError):
        state, peers = None, []
    show_state(state)
    watch(state, peers)
    return True  # keeps the GLib timer running


def short_name(peer):
    return (peer.get("DNSName") or "").split(".")[0] or peer["HostName"]


def online(status):
    """[(name, ip, is_self, dns)]: this machine first, then the online ones."""
    def row(p, mine):
        dns = (p.get("DNSName") or "").rstrip(".")
        return short_name(p), p["TailscaleIPs"][0], mine, dns

    peers = (status.get("Peer") or {}).values()
    return [row(status["Self"], True)] + sorted(
        row(p, False) for p in peers if p.get("Online") and p.get("TailscaleIPs")
    )


def exit_nodes(status):
    """[(name, ip, in_use)] of machines offering to be an exit node."""
    return sorted(
        (short_name(p), p["TailscaleIPs"][0], bool(p.get("ExitNode")))
        for p in (status.get("Peer") or {}).values()
        # keep the one in use even if offline, so it can be seen and turned off
        if p.get("ExitNodeOption") and (p.get("Online") or p.get("ExitNode")) and p.get("TailscaleIPs")
    )


def changes(before, now):
    """Notification lines for machines that appeared or disappeared."""
    return ([f"{name} is online" for name in sorted(now - before)]
            + [f"{name} is offline" for name in sorted(before - now)])


def watch(state, peers):
    """Notify changes between polls; reconnecting starts over, without a flood."""
    global SEEN
    now = {name for name, _ip, mine, _dns in peers if not mine} if state == "Running" else None
    if SEEN is not None and now is not None:
        lines = changes(SEEN, now)
        if lines:
            try:
                subprocess.Popen(["notify-send", "-i", "network-vpn", "Tailscale", "\n".join(lines)])
            except OSError as error:
                print(f"notify-send: {error}", file=sys.stderr)
    SEEN = now


def open_ssh(host):
    # the host is passed as an argument, never interpolated into the shell line
    script = 'ssh -- "$1" || { echo; read -rp "Press Enter to close"; }'
    subprocess.Popen(["x-terminal-emulator", "-e", "bash", "-c", script, "ssh-tray", host])


def fetch():
    """(backend state, tailnet, machines, exit nodes). Lists are empty when not connected."""
    out = subprocess.run(
        ["tailscale", "status", "--json"],
        capture_output=True, text=True, check=True, timeout=5,
    ).stdout
    status = json.loads(out)
    state = status.get("BackendState")
    tailnet = status.get("CurrentTailnet") or {}
    if state != "Running":
        return state, tailnet, [], []
    return state, tailnet, online(status), exit_nodes(status)


def tailscale(_item, *args):
    # shortcut: blocks the menu for up to 15 s; use Gio.Subprocess if that gets annoying.
    try:
        subprocess.run(["tailscale", *args], capture_output=True, text=True, check=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as error:
        dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                                   text=f"Failed: tailscale {' '.join(args)}")
        dialog.format_secondary_text(getattr(error, "stderr", None) or str(error))
        dialog.run()
        dialog.destroy()
    poll()


def copy(_item, text):
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clipboard.set_text(text, -1)
    clipboard.store()


def add_machine(menu, columns, name, ip, mine, dns):
    """Row "name | ip | [SSH] [DNS] [IP]". Clicking outside SSH and DNS copies the IP."""
    box = Gtk.Box(spacing=12)
    label = f"{name}  (this machine)" if mine else name
    cells = [Gtk.Label(label="●" if mine else "", xalign=0),
             Gtk.Label(label=label, xalign=0), Gtk.Label(label=ip, xalign=0)]
    for group, cell in zip(columns, cells):
        group.add_widget(cell)  # same width on every row, so columns line up
        box.pack_start(cell, False, False, 0)

    # A menu swallows clicks on real buttons: draw frames and hit-test them.
    buttons = {}
    ssh = None if mine else (open_ssh, dns or ip)
    for text, action in (("IP", (copy_value, ip)), ("DNS", (copy_value, dns)), ("SSH", ssh)):
        if action and action[1]:
            frame = Gtk.Frame()
            frame.add(Gtk.Label(label=text, width_chars=4))
            box.pack_end(frame, False, False, 0)
            buttons[text] = frame, *action

    item = Gtk.MenuItem()
    item.add(box)
    item.buttons = buttons

    def on_release(_item, event):
        action, value = clicked(item, event.x) or (copy_value, ip)
        action(value)
        menu.popdown()
        return True

    item.connect("button-release-event", on_release)
    item.connect("activate", copy, ip)  # keyboard
    menu.append(item)


def clicked(item, x):
    """(action, value) of the button under x (item coordinates), or None."""
    for frame, action, value in item.buttons.values():
        left = frame.translate_coordinates(item, 0, 0)[0]
        if left <= x < left + frame.get_allocated_width():
            return action, value
    return None


def copy_value(text):
    copy(None, text)


def add_exit_nodes(menu, nodes):
    current = next((name for name, _ip, used in nodes if used), "none")
    submenu = Gtk.Menu()

    def add(label, used, ip):
        item = Gtk.CheckMenuItem(label=label, draw_as_radio=True, active=used)
        item.connect("activate", tailscale, "set", f"--exit-node={ip}")
        submenu.append(item)

    if nodes:
        add("None", current == "none", "")
        for name, ip, used in nodes:
            add(name, used, ip)
    else:
        submenu.append(Gtk.MenuItem(label="No machine offers it", sensitive=False))
    item = Gtk.MenuItem(label=f"Exit node: {current}")
    item.set_submenu(submenu)
    menu.append(item)


def fill(menu):
    for child in menu.get_children():
        child.destroy()

    def add(label, callback=None, *args):
        item = Gtk.MenuItem(label=label)
        if callback:
            item.connect("activate", callback, *args)
        else:
            item.set_sensitive(False)
        menu.append(item)
        return item

    try:
        state, tailnet, peers, exits = fetch()
        error = None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        state, tailnet, peers, exits, error = None, None, [], [], exc
    connected = state == "Running"
    show_state(state)

    add("Admin console", lambda _item: subprocess.Popen(["xdg-open", ADMIN_URL]))
    menu.append(Gtk.SeparatorMenuItem())
    if tailnet:
        suffix = tailnet.get("MagicDNSSuffix", "")
        add(f"Tailnet: {tailnet.get('Name')}  ({suffix})", copy, suffix)
    add(f"Error: {error}" if error else f"Status: {STATES.get(state, state)}")
    add("Connect", None if connected else tailscale, "up", "--timeout=10s")
    add("Disconnect", tailscale if connected else None, "down")
    if connected:
        add_exit_nodes(menu, exits)
    menu.append(Gtk.SeparatorMenuItem())
    columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(3)]
    for peer in peers:
        add_machine(menu, columns, *peer)
    # Returning True keeps the menu open, so the list refreshes in place.
    add("Refresh", lambda _item: None).connect(
        "button-release-event", lambda *_: fill(menu) or True)
    menu.append(Gtk.SeparatorMenuItem())
    add("Quit", lambda _item: Gtk.main_quit())
    menu.show_all()


def build_menu():
    menu = Gtk.Menu()
    fill(menu)
    return menu


def on_click(icon, x, y, button, time, panel_position):
    # The list is queried on click; polling only keeps the icon up to date.
    if getattr(icon, "menu", None):
        icon.menu.destroy()  # GTK keeps old menus alive otherwise (~120 kB each)
    icon.menu = build_menu()  # keep a reference so it is not garbage collected
    icon.popup_menu(icon.menu, x, y, button, time, panel_position)


def self_test():
    peer = {"HostName": "x", "DNSName": "server.net.ts.net.", "TailscaleIPs": ["100.0.0.1"], "Online": True}
    me = {"HostName": "me", "TailscaleIPs": ["100.0.0.2"]}
    status = {"Self": me, "Peer": {"a": peer, "b": {**peer, "Online": False}}}
    assert online(status) == [("me", "100.0.0.2", True, ""),
                              ("server", "100.0.0.1", False, "server.net.ts.net")]
    assert online({"Self": me, "Peer": None}) == [("me", "100.0.0.2", True, "")]
    exit_peer = {**peer, "ExitNodeOption": True, "ExitNode": True}
    assert exit_nodes({"Peer": {"a": exit_peer, "b": peer}}) == [("server", "100.0.0.1", True)]
    assert changes({"a", "b"}, {"b", "c"}) == ["c is online", "a is offline"]
    assert changes({"a"}, {"a"}) == []
    print("ok")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
        sys.exit()
    TRAY = XApp.StatusIcon()
    TRAY.connect("button-release-event", on_click)
    poll()
    GLib.timeout_add_seconds(10, poll)
    Gtk.main()
