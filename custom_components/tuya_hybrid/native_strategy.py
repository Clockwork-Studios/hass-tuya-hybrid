"""Conservative adapter for Tuya Device Sharing SDK 0.2.15 local_strategy.

Native handler commands use semantic code/value pairs. Native local_strategy
supplies raw numeric DP identities and conversion metadata. Only identity or
provably invertible enum strategies are used for writes. No SDK/HA/network
operation is imported here.
"""
from __future__ import annotations
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
import json
import re
from .hybrid_transport import LocalBinding

WRITE_MODES={"rw","wr","write","w"}
READ_MODES={"rw","ro","read","r"}
CODE=re.compile(r"^[A-Za-z0-9_]{1,80}$")
INACCESSIBLE=re.compile(r"password|passcode|(?:^|_)pwd(?:$|_)|change_pwd|secret|token|reset|restart|factory|firmware|format|calibrat|(?:^|_)key(?:$|_)",re.I)

def type_name(v:Any)->str:
    return {"boolean":"bool","integer":"value","integer64":"value","int":"value","base64":"raw"}.get(str(v).lower(),str(v).lower())

def get(obj:Any,key:str,default:Any=None)->Any:
    return obj.get(key,default) if isinstance(obj,Mapping) else getattr(obj,key,default)

def bounded_object(value:Any)->dict[str,Any]|None:
    if isinstance(value,str):
        if len(value)>16384:return None
        try:value=json.loads(value)
        except (TypeError,ValueError):return None
    return dict(value) if isinstance(value,Mapping) and len(value)<=256 else None

@dataclass(frozen=True)
class RawSchema:
    dp:int
    type:str
    access:str
    schema:Mapping[str,Any]=field(default_factory=dict)
    def accepts(self,raw:Any)->bool:
        t=type_name(self.type)
        if t=="bool":return type(raw) is bool
        if t=="enum":return type(raw) is str and raw in self.schema.get("range",())
        if t=="hsv_hex":
            if not isinstance(raw,str) or not re.fullmatch(r"[0-9a-fA-F]{12}",raw):return False
            return self.accepts_hsv({k:int(raw[i:i+4],16) for k,i in zip(("h","s","v"),(0,4,8))})
        if t=="value":
            lo,hi,step=(self.schema.get(k) for k in ("min","max","step"))
            return type(raw) is int and type(lo) is int and type(hi) is int and type(step) is int and step>0 and lo<=raw<=hi and (raw-lo)%step==0
        return False
    def accepts_hsv(self,value):
        if not isinstance(value,Mapping) or set(value)!={"h","s","v"}:return False
        for k,v in value.items():
            d=self.schema.get(k,{})
            if not isinstance(d,Mapping) or d.get("scale",0)!=0:return False
            if not RawSchema(0,"value","",d).accepts(v) or not 0<=v<=65535:return False
        return True

@dataclass(frozen=True)
class StrategyEvidence:
    dp:int
    code:str
    strategy:str
    readable:bool
    writable:bool
    reason:str

@dataclass(frozen=True)
class StrategyMap:
    bindings:tuple[LocalBinding,...]
    decoders:Mapping[int,tuple[str,Callable[[Any],Any]]]
    evidence:tuple[StrategyEvidence,...]
    def decode_status(self,values:Mapping[int|str,Any])->dict[str,Any]:
        result={}
        for dp,raw in values.items():
            try:
                item=self.decoders.get(int(dp))
                if item is None:continue
                code,decode=item;result[code]=decode(raw)
            except (ValueError,KeyError,TypeError):continue
        return result

def _semantic_validator(typ:str,desc:Any)->Callable[[Any],bool]:
    return RawSchema(0,typ,"",bounded_object(desc) or {}).accepts

def build_strategy_map(*,support_local:bool,local_strategy:Mapping[Any,Any],
                       raw_schemas:Sequence[RawSchema],functions:Mapping[str,Any],
                       status_ranges:Mapping[str,Any])->StrategyMap:
    """Compile native mappings only against independently observed raw schemas.
    Reject ambiguous semantic codes, non-singleton statusFormat, unknown
    transforms and duplicate DP IDs. Never synthesize absent status values.
    """
    if not support_local:return StrategyMap((),{},())
    raws={r.dp:r for r in raw_schemas if 0<r.dp<=65535}
    entries=[]
    for dp,value in local_strategy.items():
        try:n=int(dp)
        except (ValueError,TypeError):continue
        if n not in raws or not isinstance(value,Mapping):continue
        cfg=bounded_object(value.get("config_item"));code=value.get("status_code");strategy=value.get("value_convert")
        fmt=bounded_object(cfg.get("statusFormat")) if cfg else None
        if not isinstance(code,str) or not CODE.fullmatch(code) or INACCESSIBLE.search(code) or not fmt or list(fmt)!=[code]:continue
        entries.append((n,code,strategy,cfg))
    frequencies={}
    for _,code,_,_ in entries:frequencies[code]=frequencies.get(code,0)+1
    bindings=[];decoders={};evidence=[]
    for n,code,strategy,cfg in entries:
        raw=raws[n]
        if frequencies[code]!=1:
            evidence.append(StrategyEvidence(n,code,str(strategy),False,False,"Ambiguous semantic code"));continue
        status=status_ranges.get(code);func=functions.get(code)
        semantic_type=type_name(get(func or status,"type",cfg.get("valueType")))
        if strategy=="dj_v2_color_alg" and semantic_type=="json" and raw.type=="hsv_hex":
            # SDK strategy represents h/s/v as three unsigned 16-bit hex
            # fields. Verify actual device framing and all advertised limits.
            cloud_schema=RawSchema(n,"hsv_hex","",bounded_object(get(func,"values",cfg.get("valueDesc"))) or {})
            read_schema=RawSchema(n,"hsv_hex","",bounded_object(get(status or func,"values",cfg.get("valueDesc"))) or {})
            def decode(v,raw=raw,read_schema=read_schema):
                if not raw.accepts(v):raise ValueError("Invalid local HSV value")
                hsv={k:int(v[i:i+4],16) for k,i in zip(("h","s","v"),(0,4,8))}
                if not read_schema.accepts_hsv(hsv):raise ValueError("Outside semantic HSV range")
                return json.dumps(hsv)
            def encode(v,raw=raw,cloud_schema=cloud_schema):
                hsv=bounded_object(v)
                if not cloud_schema.accepts_hsv(hsv) or not raw.accepts_hsv(hsv):raise ValueError("Invalid semantic HSV value")
                return "".join(f"{hsv[k]:04x}" for k in ("h","s","v"))
            readable=raw.access in READ_MODES and status is not None
            writable=raw.access in WRITE_MODES and func is not None
            if readable:decoders[n]=(code,decode)
            if writable:bindings.append(LocalBinding(n,code,encode,raw.accepts))
            evidence.append(StrategyEvidence(n,code,strategy,readable,writable,"Validated native HSV mapping"))
            continue
        if semantic_type not in ("bool","enum","value"):
            evidence.append(StrategyEvidence(n,code,str(strategy),False,False,"Unsupported scalar/complex transform"));continue
        cloud_ok=_semantic_validator(semantic_type,get(func,"values",cfg.get("valueDesc")))
        read_ok=_semantic_validator(semantic_type,get(status or func,"values",cfg.get("valueDesc")))
        if strategy=="default" and type_name(raw.type)==semantic_type:
            def decode(v,accepts=raw.accepts,sem=read_ok):
                if v is None or not accepts(v) or not sem(v):raise ValueError("Unknown or invalid local value")
                return v
            def encode(v,accepts=cloud_ok):
                if not accepts(v):raise ValueError("Invalid semantic value")
                return v
            invertible=True
        elif strategy=="enum":
            mapping=bounded_object(cfg.get("enumMappingMap"))
            if not mapping:
                evidence.append(StrategyEvidence(n,code,strategy,False,False,"Missing enum mapping"));continue
            m={}
            for key,record in mapping.items():
                if not isinstance(key,str) or not isinstance(record,Mapping) or "value" not in record:continue
                if type_name(raw.type)=="bool":
                    if key.lower() not in ("true","false"):continue
                    k=key.lower()=="true"
                elif type_name(raw.type)=="value":
                    try:k=int(key)
                    except ValueError:continue
                    if str(k)!=key:continue
                else:k=key
                v=record["value"]
                if raw.accepts(k) and read_ok(v):m[k]=v
            if not m:
                evidence.append(StrategyEvidence(n,code,strategy,False,False,"No verified enum values"));continue
            def decode(v,m=m,accepts=raw.accepts):
                if not accepts(v) or v not in m:raise ValueError("Unmapped local value")
                return m[v]
            inverse={v:k for k,v in m.items()}
            rt=type_name(raw.type)
            complete=(set(m)==set(raw.schema.get("range",())) if rt=="enum" else set(m)=={False,True} if rt=="bool" else False)
            invertible=complete and len(inverse)==len(m)
            def encode(v,inv=inverse,accepts=cloud_ok):
                if not accepts(v) or v not in inv:raise ValueError("Unmapped semantic value")
                return inv[v]
        else:
            evidence.append(StrategyEvidence(n,code,str(strategy),False,False,"Native transform requires explicit adapter"));continue
        readable=raw.access in READ_MODES and status is not None
        writable=raw.access in WRITE_MODES and func is not None and invertible
        if readable:decoders[n]=(code,decode)
        if writable:bindings.append(LocalBinding(n,code,encode,raw.accepts))
        evidence.append(StrategyEvidence(n,code,str(strategy),readable,writable,"Validated mapping" if writable else "Read-only or missing invertible/write evidence"))
    return StrategyMap(tuple(bindings),decoders,tuple(evidence))
