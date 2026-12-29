"""Reviewed product-specific exceptions to native SDK support_local flags.

SC013HA camera: numeric datapoints verified against the accepted product
definition, native Tuya semantic schemas, and explicit local configuration.
Only supported scalars are exposed; a local response still has to confirm
type/range before any mapping is usable. Never include credentials, IPs,
firmware/reset/format, arbitrary raw blobs, siren or calibration commands.
"""
from .native_strategy import RawSchema, type_name, get, bounded_object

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

# PF006HA manual feed is an action, not a persistent setpoint. The native
# authenticated device specification identifies DP3 exactly, but the idle
# event is omitted or can report zero (outside the portion write range).
# Do not generalize this exception to unrelated unobserved datapoints.
FEEDER_PRODUCT = "u4tv6qzw8mvkmxrc"
FEED_SCHEMA = {"min":1,"max":12,"step":1,"scale":0}

def feeder_action_schema(device, strategy, observations):
    if getattr(device,"product_id",None)!=FEEDER_PRODUCT or getattr(device,"category",None)!="cwwsq":
        return None
    spec=strategy.get(3,strategy.get("3"))
    if not isinstance(spec,dict) or spec.get("status_code")!="manual_feed" or spec.get("value_convert")!="default":
        return None
    cfg=bounded_object(spec.get("config_item")) or {}
    meta=device.function.get("manual_feed")
    if not meta or type_name(get(meta,"type"))!="value" or type_name(cfg.get("valueType"))!="value":
        return None
    if bounded_object(cfg.get("statusFormat"))!={"manual_feed":"$"}:
        return None
    if bounded_object(get(meta,"values"))!=FEED_SCHEMA or bounded_object(cfg.get("valueDesc"))!=FEED_SCHEMA:
        return None
    if sum(isinstance(v,dict) and v.get("status_code")=="manual_feed" for v in strategy.values())!=1:
        return None
    if not observations:
        return None
    # Require an actual authenticated ordinary state on this same session,
    # not a cloud-only inventory entry or synthesized state.
    values={str(k):v for k,v in observations.items()}
    if not (type(values.get("17")) is bool or type(values.get("16")) is int and 0<=values["16"]<=3 or
            type(values.get("10")) is int and 0<=values["10"]<=100 or values.get("4") in ("standby","feeding","done")):
        return None
    sample=values.get("3")
    raw=RawSchema(3,"value","wr",FEED_SCHEMA)
    if sample is not None and not (type(sample) is int and sample==0 or raw.accepts(sample)):
        return None
    return raw
