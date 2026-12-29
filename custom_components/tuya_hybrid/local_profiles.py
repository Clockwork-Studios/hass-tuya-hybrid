"""Reviewed product-specific exceptions to native SDK support_local flags.

SC013HA camera: numeric datapoints verified against the accepted product
definition, native Tuya semantic schemas, and explicit local configuration.
Only supported scalars are exposed; a local response still has to confirm
type/range before any mapping is usable. Never include credentials, IPs,
firmware/reset/format, arbitrary raw blobs, siren or calibration commands.
"""
from .native_strategy import type_name, get, bounded_object

SC013HA = {
    101: "basic_indicator",
    103: "basic_flip",
    104: "basic_osd",
    105: "basic_private",
    106: "motion_sensitivity",
    108: "basic_nightvision",
    113: "motion_record",
    134: "motion_switch",
    139: "decibel_switch",
    140: "decibel_sensitivity",
    150: "record_switch",
    151: "record_mode",
    161: "motion_tracking",
    167: "cry_detection_switch",
    168: "motion_area_switch",
    170: "humanoid_filter",
    192: "ipc_contrast",
    193: "ipc_bright",
    198: "ipc_object_outline",
}

def explicit_profile(device):
    if getattr(device,"product_id",None)!="4ytpmbeshyoy9rkr" or getattr(device,"category",None)!="sp":
        return {}
    result={}
    for dp,code in SC013HA.items():
        meta=device.function.get(code) or device.status_range.get(code)
        if not meta:continue
        typ=get(meta,"type")
        if type_name(typ) not in ("bool","value","enum"):continue
        values=get(meta,"values")
        if bounded_object(values) is None:continue
        result[dp]={"status_code":code,"value_convert":"default","config_item":{
            "statusFormat":{code:"$"},"valueType":typ,"valueDesc":values,"enumMappingMap":{}}}
    return result
