"""BlueZ GATT application. Never change global adapter or pairing settings."""

from dbus_fast import BusType, DBusError, PropertyAccess
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method
from .host_hid import ATTRS, fingerprint, uuid

SERVICE = "/hub/service0"
READ = PropertyAccess.READ


class Service(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.GattService1")

    @dbus_property(access=READ)
    def UUID(self) -> "s":
        return uuid(0x1812)

    @dbus_property(access=READ)
    def Primary(self) -> "b":
        return True


class Attribute(ServiceInterface):
    @dbus_property(access=READ)
    def UUID(self) -> "s":
        return uuid(self.number)

    @dbus_property(access=READ)
    def Flags(self) -> "as":
        if self.number == 0x2A4C:
            return ["write-without-response", "encrypt-write"]
        return ["read", "encrypt-read"] + (["notify"] if self.report else [])

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        offset = options.get("offset")
        return self.initial[offset.value if offset else 0 :]


class Reference(Attribute):
    def __init__(self, path, report):
        super().__init__("org.bluez.GattDescriptor1")
        self.path, self.number, self.report = path, 0x2908, 0
        self.initial = bytes([report, 1])

    @dbus_property(access=READ)
    def Characteristic(self) -> "o":
        return self.path


class Characteristic(Attribute):
    def __init__(self, number, initial, report):
        super().__init__("org.bluez.GattCharacteristic1")
        self.number, self.initial, self.report = number, initial, report
        self.active = False

    @dbus_property(access=READ)
    def Service(self) -> "o":
        return SERVICE

    @dbus_property(access=READ)
    def Notifying(self) -> "b":
        return self.active

    @dbus_property(access=READ)
    def Value(self) -> "ay":
        return self.initial

    @method()
    def StartNotify(self):
        if not self.report:
            raise DBusError("org.bluez.Error.NotSupported", "No input report")
        self.active = True
        self.emit_properties_changed({"Notifying": True})

    @method()
    def StopNotify(self):
        self.active = False
        self.emit_properties_changed({"Notifying": False})

    @method()
    def WriteValue(self, value: "ay", options: "a{sv}"):
        if self.number != 0x2A4C or value not in (b"\0", b"\1"):
            raise DBusError("org.bluez.Error.NotPermitted", "Invalid control point")


class Advertisement(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisement1")

    @dbus_property(access=READ)
    def ServiceUUIDs(self) -> "as":
        return [uuid(0x1812)]

    @dbus_property(access=READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=READ)
    def Appearance(self) -> "q":
        return 0x03C1

    @dbus_property(access=READ)
    def LocalName(self) -> "s":
        return "Hub HID"

    @method()
    def Release(self):
        pass


class LinuxRadio:
    bus = None

    async def proxy(self, path):
        info = await self.bus.introspect("org.bluez", path)
        return self.bus.get_proxy_object("org.bluez", path, info)

    async def start(self):
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.manager = (await self.proxy("/")).get_interface(
            "org.freedesktop.DBus.ObjectManager"
        )
        objects = await self.manager.call_get_managed_objects()
        adapters = [
            p
            for p, d in objects.items()
            if "org.bluez.GattManager1" in d
            and "org.bluez.LEAdvertisingManager1" in d
            and d["org.bluez.Adapter1"]["Powered"].value
        ]
        if len(adapters) != 1:
            raise RuntimeError(
                "Need one powered BlueZ adapter with GATT and LE advertising"
            )
        self.adapter = adapters[0]
        proxy = await self.proxy(self.adapter)
        self.bus.export(SERVICE, Service())
        self.inputs = {}
        for index, args in enumerate(ATTRS):
            path = f"{SERVICE}/char{index}"
            char = Characteristic(*args)
            self.bus.export(path, char)
            if char.report:
                self.inputs[char.report] = char
                self.bus.export(path + "/desc0", Reference(path, char.report))
        await proxy.get_interface("org.bluez.GattManager1").call_register_application(
            "/hub", {}
        )
        self.bus.export("/adv", Advertisement())
        await proxy.get_interface(
            "org.bluez.LEAdvertisingManager1"
        ).call_register_advertisement("/adv", {})

    async def peers(self):
        # BlueZ notifications fan out. Refuse even unrelated concurrent connections.
        objects = await self.manager.call_get_managed_objects()
        devices = [
            d["org.bluez.Device1"]
            for p, d in objects.items()
            if p.startswith(self.adapter + "/")
            and "org.bluez.Device1" in d
            and d["org.bluez.Device1"]["Connected"].value
        ]
        if len(devices) != 1 or not devices[0]["Paired"].value:
            return {}
        return {
            fingerprint(devices[0]["Address"].value): {
                i for i, c in self.inputs.items() if c.active
            }
        }

    async def notify(self, peer, i, value):
        if i not in (await self.peers()).get(peer, ()):
            raise RuntimeError("Ambiguous or disconnected BlueZ peer")
        self.inputs[i].emit_properties_changed({"Value": value})

    async def close(self):
        if self.bus:
            self.bus.disconnect()
