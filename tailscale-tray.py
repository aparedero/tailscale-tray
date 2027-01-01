#!/usr/bin/python3
"""Tray icon: lists online Tailscale machines and copies their IP."""
import json
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("XApp", "1.0")
from gi.repository import Gdk, GLib, Gtk, XApp

ADMIN_URL = "https://login.tailscale.com/admin/machines"


STATES = {"Running": "connected", "Stopped": "disconnected",
          "NeedsLogin": "logged out (run: tailscale login)", "Starting": "connecting"}

CONFIG = Path(GLib.get_user_config_dir()) / "tailscale-tray" / "settings.json"
OPTIONS = {  # settings key: checkbox label; everything is on by default
    "admin": "Admin console",
    "account": "Tailnet: account name (email)",
    "domain": "Tailnet: MagicDNS domain",
    "status": "Status line",
    "connect": "Connect and Disconnect",
    "exit_node": "Exit node menu",
    "self": "This machine in the list",
    "ip_column": "IP address column",
    "ip": "IP button",
    "dns": "DNS button",
    "ssh": "SSH button",
    "ping": "Ping all and latency",
    "notify": "Online/offline notifications",
}
SETTINGS_WINDOW = None
TOAST = None
TRAY = None  # XApp.StatusIcon, created at startup
SEEN = None  # online machine names at the previous poll


def load_settings(path=CONFIG):
    settings = dict.fromkeys(OPTIONS, True)
    try:
        saved = json.loads(path.read_text())
        settings.update({k: v for k, v in saved.items() if k in OPTIONS and isinstance(v, bool)})
    except (OSError, ValueError, AttributeError):
        pass  # missing or broken file: defaults
    return settings


def save_setting(key, value, path=CONFIG):
    settings = {**load_settings(path), key: value}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2))
    except OSError as error:
        print(f"settings: {error}", file=sys.stderr)


def open_settings(_item):
    """One window with a checkbox per option; each change is saved at once."""
    global SETTINGS_WINDOW
    if SETTINGS_WINDOW:
        SETTINGS_WINDOW.present()
        return
    window = Gtk.Window(title="Tailscale tray settings", resizable=False, border_width=12)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    settings = load_settings()
    for key, label in OPTIONS.items():
        check = Gtk.CheckButton(label=label, active=settings[key])
        check.connect("toggled", lambda c, k=key: save_setting(k, c.get_active()))
        box.pack_start(check, False, False, 0)
    close = Gtk.Button(label="Close", halign=Gtk.Align.END)
    close.connect("clicked", lambda _button: window.destroy())
    box.pack_start(close, False, False, 8)
    window.add(box)

    def closed(_window):
        global SETTINGS_WINDOW
        SETTINGS_WINDOW = None

    window.connect("destroy", closed)
    window.show_all()
    SETTINGS_WINDOW = window


def toast(text):
    """Tooltip next to the pointer for a moment; the menu is already closing by then."""
    global TOAST
    if TOAST:
        TOAST.destroy()
    window = Gtk.Window(type=Gtk.WindowType.POPUP)
    window.get_style_context().add_class("tooltip")
    window.add(Gtk.Label(label=text, margin=3))
    window.get_child().show()
    display = Gdk.Display.get_default()
    _screen, x, y = display.get_default_seat().get_pointer().get_position()
    area = display.get_monitor_at_point(x, y).get_workarea()
    size = window.get_preferred_size()[1]
    window.move(max(area.x, min(x + 8, area.x + area.width - size.width)),
                max(area.y, min(y + 8, area.y + area.height - size.height)))
    window.show()
    TOAST = window

    def hide():
        global TOAST
        if TOAST is window:
            window.destroy()
            TOAST = None

    GLib.timeout_add(1500, hide)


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
        if lines and load_settings()["notify"]:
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


def ping_result(output):
    """"11 ms", "14 ms relay" or "timeout" from `tailscale ping` output."""
    pong = re.search(r"pong from .* via (.+) in (\d+)ms", output)
    if not pong:
        return "timeout"
    relayed = pong[1].startswith(("DERP", "peer-relay"))
    return f"{pong[2]} ms" + (" relay" if relayed else "")


def fit(menu):
    """Resize an open menu to its content (GTK does not), keeping it on screen."""
    if not menu.get_visible():
        return
    top = menu.get_toplevel()
    window = top.get_window()
    size = top.get_preferred_size()[1]  # the window, which adds the menu border
    _ok, x, y = window.get_origin()
    area = window.get_display().get_monitor_at_window(window).get_workarea()
    top.resize(size.width, size.height)
    window.move_resize(max(area.x, min(x, area.x + area.width - size.width)),
                       max(area.y, min(y, area.y + area.height - size.height)),
                       size.width, size.height)


def show_latency(menu, label, text):
    label.set_text(text)
    fit(menu)


def ping(menu, ip, label):
    """Runs in a thread; only idle_add may touch GTK from here."""
    try:
        output = subprocess.run(
            ["tailscale", "ping", "-c", "1", "--timeout=3s", "--until-direct=false", "--", ip],
            check=False, capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        output = ""
    GLib.idle_add(show_latency, menu, label, ping_result(output))


def ping_all(menu, pings):
    for ip, label in pings:
        label.show()  # hidden until the first ping, so the menu is not wider than needed
        if ip:
            label.set_text("…")
            threading.Thread(target=ping, args=(menu, ip, label), daemon=True).start()
    fit(menu)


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
    toast(f"Copied {text} to clipboard")


def add_machine(menu, columns, pings, settings, name, ip, mine, dns):
    """Row "name | ip | ms | [SSH] [DNS] [IP]". Clicking outside SSH and DNS copies the IP."""
    box = Gtk.Box(spacing=12)
    label = f"{name}  (this machine)" if mine else name
    cells = [Gtk.Label(label="●" if mine else "", xalign=0), Gtk.Label(label=label, xalign=0)]
    if settings["ip_column"]:
        cells.append(Gtk.Label(label=ip, xalign=0))
    if settings["ping"]:
        cells.append(Gtk.Label(xalign=1, no_show_all=True))
        pings.append((None if mine else ip, cells[-1]))
    for group, cell in zip(columns, cells):
        group.add_widget(cell)  # same width on every row, so columns line up
        box.pack_start(cell, False, False, 0)

    # A menu swallows clicks on real buttons: draw frames and hit-test them.
    buttons = {}
    ssh = None if mine else (open_ssh, dns or ip)
    for text, action in (("IP", (copy_value, ip)), ("DNS", (copy_value, dns)), ("SSH", ssh)):
        if settings[text.lower()] and action and action[1]:
            frame = Gtk.Frame()
            if text == "SSH":
                content = Gtk.Box(spacing=3, border_width=1)
                icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic", Gtk.IconSize.MENU)
                content.pack_start(icon, False, False, 2)
                content.pack_start(Gtk.Label(label="SSH"), False, False, 2)
            else:
                content = Gtk.Label(label=text, width_chars=4)
            frame.add(content)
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
    settings = load_settings()

    def separator():
        children = menu.get_children()
        if children and not isinstance(children[-1], Gtk.SeparatorMenuItem):
            menu.append(Gtk.SeparatorMenuItem())

    if settings["admin"]:
        add("Admin console", lambda _item: subprocess.Popen(["xdg-open", ADMIN_URL]))
        separator()
    if tailnet:
        name = tailnet.get("Name") if settings["account"] else None
        suffix = tailnet.get("MagicDNSSuffix") if settings["domain"] else None
        if name or suffix:
            shown = f"{name}  ({suffix})" if name and suffix else name or suffix
            add(f"Tailnet: {shown}", copy, suffix or name)
    if error:
        add(f"Error: {error}")
    elif settings["status"]:
        add(f"Status: {STATES.get(state, state)}")
    if settings["connect"]:
        add("Connect", None if connected else tailscale, "up", "--timeout=10s")
        add("Disconnect", tailscale if connected else None, "down")
    if connected and settings["exit_node"]:
        add_exit_nodes(menu, exits)
    separator()
    columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(4)]
    pings = []
    for peer in peers:
        if settings["self"] or not peer[2]:
            add_machine(menu, columns, pings, settings, *peer)
    if any(ip for ip, _label in pings):
        add("Ping all", lambda _item: None).connect(
            "button-release-event", lambda *_: ping_all(menu, pings) or True)
    # Returning True keeps the menu open, so the list refreshes in place.
    add("Refresh", lambda _item: None).connect(
        "button-release-event", lambda *_: fill(menu) or fit(menu) or True)
    separator()
    add("Settings", open_settings)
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
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "new" / "settings.json"
        assert all(load_settings(path).values())
        save_setting("ssh", False, path)
        assert load_settings(path)["ssh"] is False and load_settings(path)["ping"] is True
        path.write_text("[broken")
        assert all(load_settings(path).values())
    assert ping_result("pong from a (100.0.0.1) via 192.168.0.2:41641 in 11ms\n") == "11 ms"
    assert ping_result("pong from a (100.0.0.1) via DERP(mad) in 14ms\n") == "14 ms relay"
    assert ping_result('ping "100.0.0.1" timed out\nno reply\n') == "timeout"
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
