"""CoreBluetooth peripheral on its own serial callback queue."""

import asyncio
import threading

import CoreBluetooth as cb
import objc
from Foundation import NSObject, NSData
from libdispatch import dispatch_queue_create, DISPATCH_QUEUE_SERIAL

from .host_hid import ATTRS, fingerprint, uuid


def data(raw):
    return NSData.dataWithBytes_length_(raw, len(raw))


def identifier(number):
    return cb.CBUUID.UUIDWithString_(uuid(number))


def build_service():
    service = cb.CBMutableService.alloc().initWithType_primary_(
        identifier(0x1812), True
    )
    chars = []
    for number, initial, report in ATTRS:
        props = cb.CBCharacteristicPropertyRead
        perms = cb.CBAttributePermissionsReadEncryptionRequired
        if report:
            props |= cb.CBCharacteristicPropertyNotifyEncryptionRequired
        if number == 0x2A4C:
            props = cb.CBCharacteristicPropertyWriteWithoutResponse
            perms = cb.CBAttributePermissionsWriteEncryptionRequired
        attr = cb.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
            identifier(number), props, None, perms
        )
        if report:
            ref = cb.CBMutableDescriptor.alloc().initWithType_value_(
                identifier(0x2908), data(bytes([report, 1]))
            )
            attr.setDescriptors_([ref])
        chars.append(attr)
    service.setCharacteristics_(chars)
    return service, chars


class HubPeripheralDelegate(
    NSObject, protocols=[objc.protocolNamed("CBPeripheralManagerDelegate")]
):
    def peripheralManagerDidUpdateState_(self, manager):
        owner = self.owner
        with owner.lock:
            owner.clients.clear()
        if manager.state() == cb.CBManagerStatePoweredOn:
            manager.addService_(owner.service)
        elif manager.state() > 1:
            owner.error = "Bluetooth unavailable or permission denied"
            owner.ready.set()

    def peripheralManager_didAddService_error_(self, manager, service, error):
        if error:
            self.owner.error = str(error)
            self.owner.ready.set()
        else:
            manager.startAdvertising_(
                {
                    cb.CBAdvertisementDataLocalNameKey: "Hub HID",
                    cb.CBAdvertisementDataServiceUUIDsKey: [service.UUID()],
                }
            )

    def peripheralManagerDidStartAdvertising_error_(self, manager, error):
        self.owner.error = str(error) if error else None
        self.owner.ready.set()

    def peripheralManager_central_didSubscribeToCharacteristic_(
        self, manager, central, attr
    ):
        self.owner.subscribe(central, attr, True)

    def peripheralManager_central_didUnsubscribeFromCharacteristic_(
        self, manager, central, attr
    ):
        self.owner.subscribe(central, attr, False)

    def peripheralManager_didReceiveReadRequest_(self, manager, request):
        entry = self.owner.attrs.get(objc.pyobjc_id(request.characteristic()))
        code = 2
        if entry and entry[0] != 0x2A4C:
            offset = request.offset()
            code = 7
            if offset <= len(entry[1]):
                request.setValue_(data(entry[1][offset:]))
                code = 0
        manager.respondToRequest_withResult_(request, code)

    def peripheralManager_didReceiveWriteRequests_(self, manager, requests):
        ok = all(
            r.characteristic().UUID() == identifier(0x2A4C)
            and bytes(r.value()) in (b"\0", b"\1")
            for r in requests
        )
        manager.respondToRequest_withResult_(requests[0], 0 if ok else 3)


class MacRadio:
    manager = None

    async def start(self):
        self.ready = threading.Event()
        self.clients = {}
        self.lock = threading.Lock()
        self.service, chars = build_service()
        self.attrs = {objc.pyobjc_id(c): a for c, a in zip(chars, ATTRS)}
        self.delegate = HubPeripheralDelegate.alloc().init()
        self.delegate.owner = self
        self.queue = dispatch_queue_create(b"hub.hid", DISPATCH_QUEUE_SERIAL)
        self.manager = cb.CBPeripheralManager.alloc().initWithDelegate_queue_(
            self.delegate, self.queue
        )
        if not await asyncio.to_thread(self.ready.wait, 12):
            raise RuntimeError("Bluetooth service registration timed out")
        if self.error:
            raise RuntimeError(self.error)

    def subscribe(self, central, attr, active):
        report = self.attrs[objc.pyobjc_id(attr)][2]
        key = fingerprint(central.identifier().UUIDString()), report
        with self.lock:
            if active:
                self.clients[key] = central, attr
            else:
                self.clients.pop(key, None)

    async def peers(self):
        out = {}
        with self.lock:
            for peer, report in self.clients:
                out.setdefault(peer, set()).add(report)
        return out

    async def notify(self, peer, i, value):
        with self.lock:
            central, attr = self.clients[peer, i]
        if not self.manager.updateValue_forCharacteristic_onSubscribedCentrals_(
            data(value), attr, [central]
        ):
            raise RuntimeError("Bluetooth queue full")

    async def close(self):
        if self.manager:
            self.manager.stopAdvertising()
            self.manager.removeAllServices()
            self.manager.setDelegate_(None)
