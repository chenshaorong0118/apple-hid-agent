"""WinRT GATT peripheral using targeted notifications."""

import asyncio
from uuid import UUID
from winrt.windows.devices.bluetooth import BluetoothAdapter
from winrt.windows.devices.bluetooth import genericattributeprofile as gatt
from .host_hid import ATTRS, fingerprint, uuid


class WindowsRadio:
    provider = None

    async def start(self):
        adapter = await BluetoothAdapter.get_default_async()
        if not adapter or not adapter.is_peripheral_role_supported:
            raise RuntimeError("No Windows Bluetooth LE peripheral support")
        result = await gatt.GattServiceProvider.create_async(UUID(uuid(0x1812)))
        self.provider = result.service_provider
        if not self.provider:
            raise RuntimeError(f"Windows rejected HID service: {result.error}")
        self.inputs = {}
        flags = gatt.GattCharacteristicProperties
        secure = gatt.GattProtectionLevel.ENCRYPTION_REQUIRED
        for number, initial, report in ATTRS:
            params = gatt.GattLocalCharacteristicParameters()
            if number == 0x2A4C:
                params.characteristic_properties = flags.WRITE_WITHOUT_RESPONSE
                params.write_protection_level = secure
            else:
                params.characteristic_properties = (
                    flags.READ | flags.NOTIFY if report else flags.READ
                )
                params.read_protection_level = secure
                params.static_value = initial
            created = await self.provider.service.create_characteristic_async(
                UUID(uuid(number)), params
            )
            char = created.characteristic
            if not char:
                raise RuntimeError(
                    f"Windows rejected HID characteristic: {created.error}"
                )
            if report:
                desc = gatt.GattLocalDescriptorParameters()
                desc.static_value = bytes([report, 1])
                desc.read_protection_level = secure
                ref = await char.create_descriptor_async(UUID(uuid(0x2908)), desc)
                if not ref.descriptor:
                    raise RuntimeError(f"Windows rejected HID descriptor: {ref.error}")
                self.inputs[report] = char
        params = gatt.GattServiceProviderAdvertisingParameters()
        params.is_connectable = params.is_discoverable = True
        self.provider.start_advertising_with_parameters(params)
        state = gatt.GattServiceProviderAdvertisementStatus
        for _ in range(60):
            if self.provider.advertisement_status == state.STARTED:
                return
            if self.provider.advertisement_status == state.ABORTED:
                break
            await asyncio.sleep(0.1)
        raise RuntimeError("Windows could not advertise HID")

    def clients(self):
        for i, char in self.inputs.items():
            for client in char.subscribed_clients:
                yield fingerprint(client.session.device_id.id), i, client

    async def peers(self):
        out = {}
        for peer, i, _ in self.clients():
            out.setdefault(peer, set()).add(i)
        return out

    async def notify(self, peer, i, value):
        for candidate, report, client in self.clients():
            if candidate == peer and report == i:
                result = await self.inputs[i].notify_value_for_subscribed_client_async(
                    value, client
                )
                if result.status == gatt.GattCommunicationStatus.SUCCESS:
                    return
                break
        raise RuntimeError("Windows notification failed")

    async def close(self):
        if self.provider:
            self.provider.stop_advertising()
