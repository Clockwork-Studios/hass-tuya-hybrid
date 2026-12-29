"""Support for Tuya Smart devices."""

import logging
import re

from tuya_sharing import Manager

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr, entity_registry as er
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
    await runtime.load_verified_targets()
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
        listener.async_register_device(device_registry, device)
        runtime.announced.add(device.id)

    await runtime.start()
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await runtime.close()
        if native_id:raw_manager.remove_device_listener(listener)
        raise
    # Native platform listeners are now installed; newly verified local
    # devices can appear immediately without a reload.
    from homeassistant.helpers.dispatcher import async_dispatcher_send
    from .const import TUYA_DISCOVERY_NEW
    @callback
    def local_verified(device):
        listener.async_register_device(device_registry,device)
        async_dispatcher_send(hass,TUYA_DISCOVERY_NEW,[device.id])
    runtime.on_local_verified=local_verified
    # Discovery could finish while the platforms were being forwarded.
    for device in manager.device_map.values():
        if device.id not in runtime.announced:
            runtime.announced.add(device.id)
            local_verified(device)
    runtime.start_polling()

    @callback
    def prune_old_registry(_now):
        # Upgrade from the old local-capable filter: give discovery a fair
        # window to preserve known local entities, then clean only this entry.
        runtime.cleanup_task=None
        if runtime.stopped:return
        allowed=set(manager.device_map)
        if not allowed:
            # Never clean existing identities during a network-wide outage.
            from homeassistant.helpers.event import async_call_later
            runtime.cleanup_task=async_call_later(hass,45,prune_old_registry)
            return
        prune_stale_registry(hass,entry,manager,runtime)
    from homeassistant.helpers.event import async_call_later
    runtime.cleanup_task=async_call_later(hass,45,prune_old_registry)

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



@callback
def prune_stale_registry(hass,entry,manager,runtime):
    """Remove only automatically registered, no-longer-visible Hybrid records."""
    allowed=set(manager.device_map)
    if not allowed:return
    device_registry=dr.async_get(hass)
    registry=er.async_get(hass)
    for device_entry in list(dr.async_entries_for_config_entry(device_registry,entry.entry_id)):
        ids={parent_tuya_id(did) for domain,did in device_entry.identifiers if domain==DOMAIN}
        if not ids or ids&allowed:continue
        # Remove Hybrid's auto-created stale entity records only. Never
        # touch another account, native Tuya, LocalTuya or ONVIF.
        owned=[entity for entity in er.async_entries_for_device(registry,device_entry.id,include_disabled_entities=True) if entity.config_entry_id==entry.entry_id]
        if device_entry.name_by_user or device_entry.area_id or any(e.name or e.area_id or e.labels or any(isinstance(a,str) and a for a in e.aliases) for e in owned):
            # Preserve explicit user customisation rather than silently
            # deleting it on a change to visibility policy.
            runtime.prune_protected+=1
            continue
        if device_entry.config_entry_id!=entry.entry_id:continue
        for entity in owned:registry.async_remove(entity.entity_id)
        device_registry.async_remove_device(device_entry.id)
        runtime.prune_removed+=1
    runtime.prune_completed=True

def parent_tuya_id(device_id):
    return re.sub(r"_channel_\d+$","",device_id)


async def cleanup_device_registry(
    hass: HomeAssistant, device_manager: Manager, entry: TuyaConfigEntry
) -> None:
    """Unlink device registry entry if there are no remaining entities."""
    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        for item in device_entry.identifiers:
            if item[0] == DOMAIN and parent_tuya_id(item[1]) not in getattr(device_manager,"raw",device_manager).device_map:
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


async def async_remove_config_entry_device(hass,entry,device_entry):
    """Allow removal of a no-longer-visible trial device, never a native one."""
    if device_entry.config_entry_id!=entry.entry_id:return False
    ids={parent_tuya_id(did) for domain,did in device_entry.identifiers if domain==DOMAIN}
    manager=entry.runtime_data.manager
    return bool(ids and ids.isdisjoint(manager.device_map))

async def _async_reload(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: TuyaConfigEntry) -> None:
    """Remove a config entry.

    Experimental removal leaves the original account authorization untouched.
    """
    # Experimental entry removal intentionally does not revoke account permissions.
    return None
