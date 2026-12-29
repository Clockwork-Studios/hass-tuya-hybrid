"""Support for Tuya Smart devices."""

import logging

from tuya_sharing import Manager

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_ENDPOINT,
    CONF_TERMINAL_ID,
    CONF_TOKEN_INFO,
    CONF_USER_CODE,
    DOMAIN,
    LOGGER,
    PLATFORMS,
    TUYA_CLIENT_ID,
)
from .coordinator import DeviceListener, TuyaConfigEntry
from .local_runtime import BorrowedManager, HybridManager, HybridRuntime, CONF_NATIVE_ENTRY

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Suppress logs from the library, it logs unneeded on error
logging.getLogger("tuya_sharing").setLevel(logging.CRITICAL)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Tuya Services."""
    # Native scene/feeder schedule cloud-only services are not enabled in this trial.
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TuyaConfigEntry) -> None:
    """Async setup hass config entry."""
    listener = DeviceListener(hass, entry)
    native_id=entry.data.get(CONF_NATIVE_ENTRY)
    if native_id:
        source=hass.config_entries.async_get_entry(native_id)
        if source is None or source.domain!="tuya" or source.state.value!="loaded":
            raise ConfigEntryNotReady("Existing Tuya account must be loaded")
        raw=getattr(getattr(source,"runtime_data",None),"manager",None)
        if raw is None:raise ConfigEntryNotReady("Existing Tuya manager is unavailable")
        listener.manager=BorrowedManager(raw,source)
    else:
        await hass.async_add_executor_job(listener.initialize)

    # Connection is successful, store the listener in runtime_data
    entry.runtime_data = listener
    raw_manager = listener.manager
    runtime = HybridRuntime(hass, entry, raw_manager)
    manager = HybridManager(raw_manager, runtime)
    listener.manager = manager
    if native_id:
        raw_manager.add_device_listener(listener)
        @callback
        def source_changed():
            if source.state.value != "loaded":
                raw_manager.remove_device_listener(listener)
                if not runtime.stopped:
                    hass.async_create_task(runtime.close())
            elif runtime.stopped:
                hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
        entry.async_on_unload(source.async_on_state_change(source_changed))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    # Cleanup device registry
    await cleanup_device_registry(hass, manager, entry)

    # Register known device IDs
    device_registry = dr.async_get(hass)
    for device in manager.device_map.values():
        # Register quirk, and add device to the device registry
        listener.async_register_device(device_registry, device)

    await runtime.start()
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await runtime.close()
        if native_id:raw_manager.remove_device_listener(listener)
        raise
    # If the device does not register any entities,
    # the device does not need to subscribe
    # So the subscription is here
    await hass.async_add_executor_job(manager.refresh_mq)

    async def _async_stop_mq(event: Event) -> None:
        # Config entries are not unloaded on shutdown, and the MQ thread is
        # not a daemon, so it would keep the process alive
        await runtime.close()
        if manager.mq is not None:
            await hass.async_add_executor_job(manager.mq.stop)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_mq)
    )


async def cleanup_device_registry(
    hass: HomeAssistant, device_manager: Manager, entry: TuyaConfigEntry
) -> None:
    """Unlink device registry entry if there are no remaining entities."""
    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        for item in device_entry.identifiers:
            if item[0] == DOMAIN and item[1] not in getattr(device_manager,"raw",device_manager).device_map:
                device_registry.async_remove_device(device_entry.id)
                break


async def async_unload_entry(hass: HomeAssistant, entry: TuyaConfigEntry) -> None:
    """Unloading the Tuya platforms."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    listener = entry.runtime_data
    manager = listener.manager
    await manager.runtime.close()
    if manager.mq is not None:
        await hass.async_add_executor_job(manager.mq.stop)
    manager.remove_device_listener(listener)


async def _async_reload(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: TuyaConfigEntry) -> None:
    """Remove a config entry.

    Experimental removal leaves the original account authorization untouched.
    """
    # Experimental entry removal intentionally does not revoke account permissions.
    return None
