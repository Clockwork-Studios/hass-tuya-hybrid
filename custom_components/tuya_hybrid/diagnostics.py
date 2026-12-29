"""Redacted hybrid integration diagnostics."""
async def async_get_config_entry_diagnostics(hass,entry):
    manager=entry.runtime_data.manager
    return {"devices":len(manager.device_map),"local_capable":sum(manager.runtime.local_capable(d) for d in manager.device_map.values()),"cloud_fallback":entry.options.get("cloud_fallback",True),"include_cloud_only":entry.options.get("include_cloud_only",False)}
async def async_get_device_diagnostics(hass,entry,device):
    manager=entry.runtime_data.manager
    d=next((manager.device_map.get(k) for domain,k in device.identifiers if domain=="tuya_hybrid"),None)
    if d is None:return {"available":False}
    runtime=manager.runtime
    session=runtime.sessions.get(d.id)
    return {"product_category":d.category,"local_capable":runtime.local_capable(d),"local_connected":bool(session and session.mapping),"semantic_functions":len(d.function),"status_fields":len(d.status_range),"verified_local_bindings":len(session.mapping.bindings) if session and session.mapping else 0}
