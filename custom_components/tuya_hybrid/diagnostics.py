"""Redacted hybrid integration diagnostics."""
async def async_get_config_entry_diagnostics(hass,entry):
    manager=entry.runtime_data.manager
    return {"discovery_active":bool(manager.runtime.discovery),"cloud_account_available":bool(getattr(manager.runtime.manager,"cloud_ready",True)),"cloud_reconnect_error":manager.runtime.cloud_reconnect_error,"registry_prune_completed":manager.runtime.prune_completed,"registry_pruned":manager.runtime.prune_removed,"registry_user_customized":manager.runtime.prune_protected,"local_targets":len(manager.runtime.targets),"verified_local_devices":len(manager.runtime.verified_targets),"reserved_local_devices":len(manager.runtime.reserved_local_ids()),"active_local_sessions":sum(bool(s.mapping) for s in manager.runtime.sessions.values()),"devices":len(manager.device_map),"local_capable":sum(manager.runtime.local_capable(d) for d in manager.device_map.values()),"cloud_fallback":entry.options.get("cloud_fallback",True),"include_cloud_only":entry.options.get("include_cloud_only",False)}
async def async_get_device_diagnostics(hass,entry,device):
    manager=entry.runtime_data.manager
    d=next((manager.device_map.get(k) for domain,k in device.identifiers if domain=="tuya_hybrid"),None)
    if d is None:return {"available":False}
    runtime=manager.runtime
    session=runtime.sessions.get(d.id)
    return {"product_category":d.category,"local_capable":runtime.local_capable(d),"reserved_local":runtime.reserved_local(d),"internal_onvif":bool(runtime.internal_camera(d.id)),"local_target_known":d.id in runtime.targets,"local_error":session.last_error if session else None,"local_connected":bool(session and session.mapping),"semantic_functions":len(d.function),"status_fields":len(d.status_range),"verified_local_bindings":len(session.mapping.bindings) if session and session.mapping else 0}
