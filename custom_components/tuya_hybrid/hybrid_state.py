"""Independent local/cloud observation cache. Never treats a command as state."""
from dataclasses import dataclass
from typing import Any
@dataclass(frozen=True)
class Observation:
    value:Any
    source:str
    timestamp:float
class HybridState:
    def __init__(self):self._values:dict[str,dict[str,Observation]]={}
    def observe(self,source:str,code:str,value:Any,timestamp:float)->bool:
        if source not in ("local","cloud") or not isinstance(code,str) or value is None:return False
        observations=self._values.setdefault(code,{})
        old=observations.get(source)
        if old and timestamp<=old.timestamp:return False
        observations[source]=Observation(value,source,timestamp);return True
    def invalidate(self,source:str,codes=None):
        affected=[]
        for code,observations in self._values.items():
            if codes is not None and code not in codes:continue
            if source in observations:
                observations.pop(source);affected.append(code)
        return affected
    def get(self,code:str,now:float,*,local_ttl:float=60,cloud_ttl:float=120,cloud_allowed:bool=True)->Observation|None:
        observations=self._values.get(code,{})
        local=observations.get("local");cloud=observations.get("cloud")
        if local and 0<=now-local.timestamp<=local_ttl:return local
        if cloud_allowed and cloud and 0<=now-cloud.timestamp<=cloud_ttl:return cloud
        return None
