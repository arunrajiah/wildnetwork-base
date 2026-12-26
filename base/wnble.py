#!/usr/bin/env python3
"""wnble: Bluetooth (BLE) pickup for the Wildlife Network Base (wn-ble.service).

A phone standing next to the Base can collect its detections and read its status over Bluetooth, without joining the
Base's Wi-Fi. This is only a bridge: every request goes to the Base's own local API on 127.0.0.1 (wnbase.py), so
Bluetooth and Wi-Fi pickup share one cursor and nothing is collected twice. The protocol itself is in bleproto.py.

Needs BlueZ and the Debian packages python3-dbus and python3-gi (installed by provision.sh). The unit only starts
when they are there, so a Base that has not got them yet simply has no Bluetooth pickup.

Settings ([ble] in /etc/wnbase/wnbase.ini): enabled, adv_interval_ms, max_batch, auth_fail_limit,
auth_fail_window_seconds, idle_seconds, frame_gap_ms, legacy_auth (yes: also the version 1 sign-in of BirdEcho
before 0.25, which a recorded sign-in can be guessed from; set no once every phone has the new BirdEcho).
"""

import argparse
import configparser
import glob
import json
import os
import sys
import threading

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bleproto  # noqa: E402
import wnbase  # noqa: E402  (hardware id, setup code file, log)

BLUEZ = "org.bluez"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
GATT_MANAGER = "org.bluez.GattManager1"
AD_MANAGER = "org.bluez.LEAdvertisingManager1"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHRC = "org.bluez.GattCharacteristic1"
LE_AD = "org.bluez.LEAdvertisement1"
OM_IFACE = "org.freedesktop.DBus.ObjectManager"
PROP_IFACE = "org.freedesktop.DBus.Properties"
APP_PATH = "/org/wlnw/base"
AD_PATH = "/org/wlnw/base/advertisement0"

log = wnbase.log


class Settings:
    def __init__(self, path: str):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(path)
        b = cp["ble"] if cp.has_section("ble") else {}

        def g(key, default):
            return (b.get(key) or "").strip() or default

        self.enabled = g("enabled", "yes").lower() not in ("0", "no", "false", "off")
        self.adv_interval_ms = int(g("adv_interval_ms", "1000"))
        self.max_batch = int(g("max_batch", "200"))
        self.fail_limit = int(g("auth_fail_limit", "10"))
        self.fail_window = int(g("auth_fail_window_seconds", "600"))
        self.idle = int(g("idle_seconds", "120"))
        self.frame_gap_ms = int(g("frame_gap_ms", "8"))
        self.legacy_auth = g("legacy_auth", "yes").lower() not in ("0", "no", "false", "off")
        self.wnbase = wnbase.Config(path)


# --- BlueZ objects (the shape of BlueZ's own example-gatt-server) ------------------------------------------------

class Application(dbus.service.Object):
    def __init__(self, bus):
        self.services = []
        super().__init__(bus, APP_PATH)

    @dbus.service.method(OM_IFACE, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        out = {}
        for s in self.services:
            out[s.path] = s.props()
            for c in s.chrcs:
                out[c.path] = c.props()
        return out


class Service(dbus.service.Object):
    def __init__(self, bus, index: int):
        self.path = f"{APP_PATH}/service{index}"
        self.chrcs = []
        super().__init__(bus, self.path)

    def props(self):
        return {GATT_SERVICE: {"UUID": bleproto.SERVICE_UUID, "Primary": True,
                               "Characteristics": dbus.Array([c.path for c in self.chrcs], signature="o")}}


class Characteristic(dbus.service.Object):
    def __init__(self, bus, service: Service, index: int, uuid: str, flags: list[str]):
        self.path = f"{service.path}/char{index}"
        self.service, self.uuid, self.flags = service, uuid, flags
        super().__init__(bus, self.path)

    def props(self):
        # BlueZ drops a characteristic whose Service is a plain string ("Failed to obtain service path").
        return {GATT_CHRC: {"Service": dbus.ObjectPath(self.service.path), "UUID": self.uuid,
                            "Flags": dbus.Array(self.flags, signature="s")}}

    @dbus.service.method(PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        return self.props()[GATT_CHRC]

    @dbus.service.signal(PROP_IFACE, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass


class TxChrc(Characteristic):
    """Responses, as notifications. Frames go out one at a time with a short gap so BlueZ's queue never overflows."""

    def __init__(self, bus, service, gap_ms: int):
        super().__init__(bus, service, 1, bleproto.TX_UUID, ["notify"])
        self.notifying = False
        self.queue: list[bytes] = []
        self.gap_ms = gap_ms
        self.timer = None

    @dbus.service.method(GATT_CHRC)
    def StartNotify(self):
        self.notifying = True

    @dbus.service.method(GATT_CHRC)
    def StopNotify(self):
        self.notifying = False

    def push(self, frames: list[bytes]) -> None:
        self.queue.extend(frames)
        if self.timer is None:
            self.timer = GLib.timeout_add(self.gap_ms, self._next)

    def _next(self) -> bool:
        if not self.queue:
            self.timer = None
            return False
        frame = self.queue.pop(0)
        if self.notifying:
            self.PropertiesChanged(GATT_CHRC, {"Value": dbus.Array(frame, signature="y")}, [])
        return True


class RxChrc(Characteristic):
    """Requests from the phone. Answered on a worker thread: the local API can take a second for a big batch."""

    def __init__(self, bus, service, proto: bleproto.Protocol, tx: TxChrc):
        super().__init__(bus, service, 0, bleproto.RX_UUID, ["write", "write-without-response"])
        self.proto, self.tx = proto, tx
        self.lock = threading.Lock()
        self.partial: dict[str, bytes] = {}

    @dbus.service.method(GATT_CHRC, in_signature="aya{sv}")
    def WriteValue(self, value, options):
        device = str(options.get("device", "unknown"))
        mtu = int(options.get("mtu", 23))
        offset = int(options.get("offset", 0))
        # A request longer than one packet (a phone still at the smallest MTU) arrives as a long write in pieces.
        part = bytes(value)
        data = part if offset == 0 else self.partial.get(device, b"")[:offset] + part
        self.partial[device] = data[:bleproto.MAX_REQUEST]
        try:
            json.loads(data)
        except ValueError:
            return   # not complete yet
        self.partial.pop(device, None)

        def work():
            with self.lock:
                try:
                    frames = self.proto.handle_write(device, data, mtu)
                except Exception as e:  # never let one bad request stop the service
                    log(f"ble: request failed: {type(e).__name__}: {e}")
                    frames = []
            if frames:
                GLib.idle_add(lambda: (self.tx.push(frames), False)[1])

        threading.Thread(target=work, daemon=True).start()


class Advertisement(dbus.service.Object):
    def __init__(self, bus, name: str, interval_ms: int):
        self.name, self.interval_ms = name, interval_ms
        super().__init__(bus, AD_PATH)

    def props(self):
        p = {"Type": "peripheral", "ServiceUUIDs": dbus.Array([bleproto.SERVICE_UUID], signature="s"),
             "LocalName": dbus.String(self.name), "Discoverable": dbus.Boolean(True)}
        if self.interval_ms > 0:   # BlueZ 5.65 and later; older ones ignore it
            p["MinInterval"] = dbus.UInt32(self.interval_ms)
            p["MaxInterval"] = dbus.UInt32(self.interval_ms + self.interval_ms // 4)
        return p

    @dbus.service.method(PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        return self.props()

    @dbus.service.method(LE_AD, in_signature="", out_signature="")
    def Release(self):
        log("ble: advertisement released by BlueZ")


def unblock_bluetooth() -> None:
    """Lift an rfkill soft block on Bluetooth (Raspberry Pi OS can start with one: PowerState off-blocked)."""
    for d in glob.glob("/sys/class/rfkill/rfkill*"):
        try:
            with open(os.path.join(d, "type")) as f:
                if f.read().strip() != "bluetooth":
                    continue
            with open(os.path.join(d, "soft")) as f:
                if f.read().strip() != "1":
                    continue
            with open(os.path.join(d, "soft"), "w") as f:
                f.write("0")
            log(f"ble: unblocked {os.path.basename(d)} (rfkill)")
        except OSError as e:
            log(f"ble: could not unblock {os.path.basename(d)}: {e}")


def find_adapter(bus) -> str | None:
    objs = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE).GetManagedObjects()
    for path, ifaces in objs.items():
        if GATT_MANAGER in ifaces and AD_MANAGER in ifaces:
            return path
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Wildlife Network Base Bluetooth pickup")
    ap.add_argument("--config", default=os.environ.get("WNBASE_CONFIG", "/etc/wnbase/wnbase.ini"))
    args = ap.parse_args()
    st = Settings(args.config)
    if not st.enabled:
        log("ble: switched off in [ble] enabled; nothing to do")
        return
    hw = wnbase.hardware_id()
    name = bleproto.ble_name(hw)
    api = bleproto.LocalApi(st.wnbase.port, st.wnbase.setup_code_file)
    proto = bleproto.Protocol(api, api.code, hw[-4:].upper(), max_batch=st.max_batch, fail_limit=st.fail_limit,
                              fail_window=st.fail_window, idle_seconds=st.idle, salt=bleproto.kdf_salt(hw),
                              legacy_auth=st.legacy_auth)

    unblock_bluetooth()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    adapter = find_adapter(bus)
    if not adapter:
        log("ble: no Bluetooth adapter with LE advertising found; exiting")
        sys.exit(1)
    props = dbus.Interface(bus.get_object(BLUEZ, adapter), PROP_IFACE)
    props.Set(ADAPTER_IFACE, "Powered", dbus.Boolean(True))
    props.Set(ADAPTER_IFACE, "Alias", dbus.String(name))
    # No pairing: sign-in uses the setup code inside the protocol (see bleproto.py).
    props.Set(ADAPTER_IFACE, "Pairable", dbus.Boolean(False))

    app = Application(bus)
    svc = Service(bus, 0)
    tx = TxChrc(bus, svc, st.frame_gap_ms)
    rx = RxChrc(bus, svc, proto, tx)
    svc.chrcs = [rx, tx]
    app.services = [svc]
    ad = Advertisement(bus, name, st.adv_interval_ms)

    def on_props(interface, changed, invalidated, path=None):
        # A phone that disconnects loses its session at once instead of after idle_seconds.
        if interface == DEVICE_IFACE and changed.get("Connected") is False and path:
            with rx.lock:
                proto.disconnect(str(path))

    bus.add_signal_receiver(on_props, dbus_interface=PROP_IFACE, signal_name="PropertiesChanged", path_keyword="path")
    loop = GLib.MainLoop()

    def failed(what):
        def cb(err):
            log(f"ble: {what} failed: {err}")
            loop.quit()
        return cb

    obj = bus.get_object(BLUEZ, adapter)
    dbus.Interface(obj, GATT_MANAGER).RegisterApplication(
        APP_PATH, {}, reply_handler=lambda: log("ble: GATT service registered"), error_handler=failed("GATT service"))
    dbus.Interface(obj, AD_MANAGER).RegisterAdvertisement(
        AD_PATH, {}, reply_handler=lambda: log(f"ble: advertising as {name}"), error_handler=failed("advertising"))
    loop.run()
    sys.exit(1)   # only reached when registration failed; systemd tries again


if __name__ == "__main__":
    main()
