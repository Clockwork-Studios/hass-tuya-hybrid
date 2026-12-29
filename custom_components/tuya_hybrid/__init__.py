"""Support for Tuya Smart devices."""

import logging
import re

from tuya_sharing import Manager

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady,ConfigEntryAuthFailed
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
from .offline_catalogue import CONF_OFFLINE_STARTUP,bound_catalogue,account_binding
from .account_ownership import CONF_SHARED_NATIVE_ORIGIN,CONF_TAKEOVER_ON_SETUP,take_ownership,same_account
from homeassistant.helpers.storage import Store

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
CLOUD_RECONNECT_DELAY=120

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
    origin=entry.data.get(CONF_SHARED_NATIVE_ORIGIN)
    shared_source=hass.config_entries.async_get_entry(origin) if origin else None
    if not native_id and shared_source and shared_source.domain=="tuya" and shared_source.disabled_by is None and same_account(entry.data,shared_source.data):
        native_id=origin

    standalone_offline=False
    auth_blocked=False
    offline_store=Store(hass,1,f"tuya_hybrid.{entry.entry_id}.verified_devices",private=True,atomic_writes=True)
    enabled=entry.options.get(CONF_OFFLINE_STARTUP,True)
    if not enabled:await offline_store.async_remove()
    if native_id:
        source=hass.config_entries.async_get_entry(native_id)
        if source is None or source.domain!="tuya":
            await offline_store.async_remove()
            raise ConfigEntryNotReady("Existing Tuya account was removed")
        raw=getattr(getattr(source,"runtime_data",None),"manager",None) if source.state.value=="loaded" else None
        if raw is None:
            envelope=await offline_store.async_load() if enabled else None
            cached=bound_catalogue(envelope,account_binding(source))
            if envelope and envelope.get("account_binding")!=account_binding(source):await offline_store.async_remove()
            if not cached:raise ConfigEntryNotReady("Existing Tuya account is not loaded; no verified offline catalogue")
            listener.manager=BorrowedManager(None,source,cached)
        else:
            listener.manager=BorrowedManager(raw,source)
            if origin==native_id and CONF_NATIVE_ENTRY not in entry.data:
                hass.config_entries.async_update_entry(entry,data={CONF_NATIVE_ENTRY:native_id})
    else:
        try:
            await hass.async_add_executor_job(listener.initialize)
        except (ConfigEntryNotReady,ConfigEntryAuthFailed) as exc:
            cached=bound_catalogue(await offline_store.async_load(),account_binding(entry)) if enabled else {}
            if not cached:raise
            standalone_offline=True
            auth_blocked=isinstance(exc,ConfigEntryAuthFailed)
            listener.manager=BorrowedManager(None,entry,cached)

    # Invalidate a cache belonging to a previously linked account.
    if enabled:
        before=await offline_store.async_load()
        binding=account_binding(source if native_id else entry)
        if before and before.get("account_binding")!=binding:
            await offline_store.async_remove()

    # Connection is successful, store the listener in runtime_data
    entry.runtime_data = listener
    raw_manager = listener.manager
    runtime = HybridRuntime(hass, entry, raw_manager,offline_store)
    await runtime.load_verified_targets()
    await runtime.load_internal_onvif()
    manager = HybridManager(raw_manager, runtime)
    listener.manager = manager
    if native_id:
        raw_manager.add_device_listener(listener)
        @callback
        def source_changed():
            if source.state.value != "loaded":
                raw_manager.remove_device_listener(listener)
                raw_manager.raw=None
                runtime.cloud_disconnected()
            elif raw_manager.raw is None and not runtime.stopped:
                # Reattach fresh native SDK state when it returns; the
                # authenticated local target catalogue survives the reload.
                hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
        entry.async_on_unload(source.async_on_state_change(source_changed))
    if not native_id and shared_source:
        @callback
        def yield_to_native():
            if shared_source.disabled_by is None and same_account(entry.data,shared_source.data) and not runtime.stopped:
                hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
        entry.async_on_unload(shared_source.async_on_state_change(yield_to_native))
    # Token rotations update entry data; do not drop authenticated LAN
    # sessions just because the SDK refreshed an account token.
    last_options=dict(entry.options)
    async def options_changed(hass,updated):
        nonlocal last_options
        current=dict(updated.options)
        if current!=last_options:
            last_options=current
            await hass.config_entries.async_reload(updated.entry_id)
    entry.async_on_unload(entry.add_update_listener(options_changed))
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
    if native_id and entry.data.get(CONF_TAKEOVER_ON_SETUP):
        async def initial_ownership():
            # Never disable the source before initial Hybrid setup and at least
            # one authenticated LAN device. If verification cannot complete
            # leave native enabled; user can use the ownership menu later.
            for _ in range(30):
                if runtime.stopped:return
                if entry.state.value=="loaded" and any(s.mapping for s in runtime.sessions.values()):
                    break
                await asyncio.sleep(1)
            wanted=entry.data.get(CONF_TAKEOVER_ON_SETUP)
            hass.config_entries.async_update_entry(entry,data={k:v for k,v in entry.data.items() if k!=CONF_TAKEOVER_ON_SETUP})
            if wanted and entry.state.value=="loaded" and any(s.mapping for s in runtime.sessions.values()):
                await take_ownership(hass,entry)
        hass.async_create_background_task(initial_ownership(),"tuya_hybrid_initial_ownership")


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

    if standalone_offline:
        runtime.cloud_reconnect_error="authentication" if auth_blocked else "unreachable"
        if auth_blocked:
            # Local-only operation remains available while the user reauthenticates.
            entry.async_start_reauth(hass)
        else:
            async def recover_account():
                import asyncio
                while not runtime.stopped:
                    await asyncio.sleep(CLOUD_RECONNECT_DELAY)
                    if runtime.stopped:return
                    candidate=DeviceListener(hass,entry)
                    try:
                        await hass.async_add_executor_job(candidate.initialize)
                    except ConfigEntryAuthFailed:
                        runtime.cloud_reconnect_error="authentication"
                        entry.async_start_reauth(hass)
                        return
                    except ConfigEntryNotReady:
                        continue
                    except Exception:
                        runtime.cloud_reconnect_error="unreachable"
                        continue
                    # A successful account cache fetch proves the cloud is
                    # back. No MQ was started by initialize; discard this
                    # probe manager and reload the entry only once to adopt
                    # the actual account and its new device metadata.
                    try:candidate.manager.remove_device_listener(candidate)
                    except KeyError:pass
                    if not runtime.stopped:
                        runtime.reconnect_task=None
                        hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
                    return
            runtime.reconnect_task=hass.async_create_background_task(recover_account(),"tuya_hybrid_cloud_reconnect")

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
    allowed=set(manager.device_map)|runtime.reserved_local_ids()|set(runtime.verified_targets)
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
            if item[0] == DOMAIN and parent_tuya_id(item[1]) not in getattr(device_manager,"raw",device_manager).device_map and parent_tuya_id(item[1]) not in (device_manager.runtime.reserved_local_ids()|set(device_manager.runtime.verified_targets)):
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
    if len(ids)!=1:return False
    did=next(iter(ids))
    # Removing a child channel must not forget its entire physical parent.
    if not any(domain==DOMAIN and ident==did for domain,ident in device_entry.identifiers):return False
    device=manager.device_map.get(did)
    if device and manager.runtime.available(device):return False
    return await manager.runtime.forget_local(did)

async def _async_reload(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: TuyaConfigEntry) -> None:
    """Remove a config entry.

    Experimental removal leaves the original account authorization untouched.
    """
    # Remove our private local-only key/target cache, not the native grant.
    await Store(hass,1,f"tuya_hybrid.{entry.entry_id}.verified_devices",private=True,atomic_writes=True).async_remove()
    await Store(hass,1,f"tuya_hybrid.{entry.entry_id}.local_targets",private=True,atomic_writes=True).async_remove()
    await Store(hass,1,f"tuya_hybrid.{entry.entry_id}.onvif_credentials",private=True,atomic_writes=True).async_remove()
    await Store(hass,1,f"tuya_hybrid.{entry.entry_id}.ignored_devices",private=True,atomic_writes=True).async_remove()
