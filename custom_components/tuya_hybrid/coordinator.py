"""Support for Tuya Smart devices."""

from copy import deepcopy
from pathlib import Path
from typing import Any

import requests
from tuya_device_handlers import TUYA_QUIRKS_REGISTRY
from tuya_device_handlers.devices import register_tuya_quirks
from tuya_sharing import (
    CustomerDevice,
    Manager,
    SharingDeviceListener,
    SharingTokenListener,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send, dispatcher_send

from .const import (
    CONF_ENDPOINT,
    CONF_TERMINAL_ID,
    CONF_TOKEN_INFO,
    CONF_USER_CODE,
    DOMAIN,
    LOGGER,
    TUYA_CLIENT_ID,
    TUYA_DISCOVERY_NEW,
    TUYA_HA_SIGNAL_UPDATE_ENTITY,
)
from .util import get_device_info
from .local_runtime import BorrowedManager, HybridManager, HybridRuntime, CONF_NATIVE_ENTRY

type TuyaConfigEntry = ConfigEntry[DeviceListener]


class DeviceListener(SharingDeviceListener):
    """Device Update Listener."""

    manager: Manager

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TuyaConfigEntry,
    ) -> None:
        """Init DeviceListener."""
        self.hass = hass
        self._entry = entry

    def initialize(self) -> None:
        """Initialize device listener.

        Needs to be called in executor as these make blocking calls:
        - `register_tuya_quirks`
        - `Manager` initialization
        - `manager.update_device_cache`
        """
        entry = self._entry
        hass = self.hass

        # Makes blocking call to load files from disk
        register_tuya_quirks()

        token_listener = _TokenListener(hass, entry)

        # Makes blocking call to import_module
        # with args ('.system', 'urllib3.contrib.resolver')
        manager = Manager(
            TUYA_CLIENT_ID,
            entry.data[CONF_USER_CODE],
            entry.data[CONF_TERMINAL_ID],
            entry.data[CONF_ENDPOINT],
            entry.data[CONF_TOKEN_INFO],
            token_listener,
        )

        manager.add_device_listener(self)

        # Get all devices from Tuya, makes blocking web calls
        try:
            manager.update_device_cache()
        except requests.RequestException as exc:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from exc
        except Exception as exc:
            # While in general, we should avoid catching broad exceptions,
            # we have no other way of detecting this case.
            if "sign invalid" in str(exc):
                msg = "Authentication failed. Please re-authenticate"
                raise ConfigEntryAuthFailed(msg) from exc
            raise

        self.manager = manager

    def update_device(
        self,
        device: CustomerDevice,
        updated_status_properties: list[str] | None = None,
        dp_timestamps: dict[str, int] | None = None,
    ) -> None:
        """Handle device update event."""
        # The SDK calls this from a worker/MQ thread; copy observed values
        # before handing off to the HA event loop. Never log camera/DP payloads.
        keys=updated_status_properties or list(device.status)
        snapshot={k:device.status[k] for k in keys if k in device.status}
        if hasattr(self.manager,"runtime"):
            owned=self.manager.raw.device_map.get(device.id)
            if owned is None:return
            online=bool(device.online)
            @callback
            def apply():
                if isinstance(self.manager.raw,BorrowedManager) and not self.manager.raw.cloud_ready:return
                owned.online=online
                self.manager.runtime.ingest_cloud(owned,snapshot)
            self.hass.add_job(apply)
        else:
            dispatcher_send(self.hass,f"{TUYA_HA_SIGNAL_UPDATE_ENTITY}_{device.id}",updated_status_properties,dp_timestamps)

    def add_device(self, device: CustomerDevice) -> None:
        """Handle device added event."""
        self.hass.add_job(self.async_add_device, device)

    @callback
    def async_add_device(self, device: CustomerDevice) -> None:
        """Add device to Home Assistant."""
        if hasattr(self.manager,"runtime"):
            if isinstance(self.manager.raw,BorrowedManager):
                device=deepcopy(device)
                self.manager.raw.device_map[device.id]=device
                self.manager.runtime.ingest_cloud(device,dict(device.status),notify=False)
            if not self.manager.runtime.visible(device):return
        # Ensure the (stale) device isn't present in the device registry
        self.async_remove_device(device.id)

        # Register quirk, and add device to the device registry
        device_registry = dr.async_get(self.hass)
        self.async_register_device(device_registry, device)

        # Notify platforms of new device so entities can be created
        async_dispatcher_send(self.hass, TUYA_DISCOVERY_NEW, [device.id])

    @callback
    def async_register_device(
        self, device_registry: dr.DeviceRegistry, device: CustomerDevice
    ) -> None:
        """Register device with Home Assistant."""
        TUYA_QUIRKS_REGISTRY.initialise_device_quirk(device)

        device_registry.async_get_or_create_from_info(
            config_entry_id=self._entry.entry_id,
            device_info=get_device_info(device),
        )

    def remove_device(self, device_id: str) -> None:
        """Handle device removal event."""
        LOGGER.debug("Remove device: %s", device_id)
        self.hass.add_job(self.async_remove_device, device_id)

    @callback
    def async_remove_device(self, device_id: str) -> None:
        """Remove device from Home Assistant."""
        if hasattr(self.manager,"runtime") and isinstance(self.manager.raw,BorrowedManager):
            if self.manager.raw.raw is None:return
            if device_id not in self.manager.raw.raw.device_map:
                self.manager.raw.device_map.pop(device_id,None)
        device_registry = dr.async_get(self.hass)
        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, device_id), self._entry.entry_id
        )
        if device_entry is not None:
            device_registry.async_remove_device(device_entry.id)


class _TokenListener(SharingTokenListener):
    """Token listener for upstream token updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TuyaConfigEntry,
    ) -> None:
        """Init TokenListener."""
        self.hass = hass
        self.entry = entry

    def update_token(self, token_info: dict[str, Any]) -> None:
        """Update token info in config entry."""
        data = {
            **self.entry.data,
            CONF_TOKEN_INFO: {
                "t": token_info["t"],
                "uid": token_info["uid"],
                "expire_time": token_info["expire_time"],
                "access_token": token_info["access_token"],
                "refresh_token": token_info["refresh_token"],
            },
        }

        @callback
        def async_update_entry() -> None:
            """Update config entry."""
            from .account_ownership import CONF_SHARED_NATIVE_ORIGIN,same_account
            if not same_account(self.entry.data,data):return
            current=self.entry.data.get(CONF_TOKEN_INFO,{})
            try:
                if float(data[CONF_TOKEN_INFO]["t"])<float(current.get("t",0)):return
            except (TypeError,ValueError):pass
            self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, CONF_TOKEN_INFO:data[CONF_TOKEN_INFO]})
            # While Hybrid owns the SDK, keep the disabled native entry's grant
            # current for a later explicit ownership hand-back. Never update a
            # running native manager's credentials from a second manager.
            origin=self.entry.data.get(CONF_SHARED_NATIVE_ORIGIN)
            source=self.hass.config_entries.async_get_entry(origin) if origin else None
            if source and source.domain=="tuya" and source.disabled_by is not None and source.state.value!="loaded" and same_account(source.data,self.entry.data):
                self.hass.config_entries.async_update_entry(source,data={**source.data,CONF_TOKEN_INFO:data[CONF_TOKEN_INFO]})

        self.hass.add_job(async_update_entry)
