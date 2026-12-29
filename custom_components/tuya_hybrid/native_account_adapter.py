"""Boundary for the official sharing Manager; private design prototype."""
from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from .hybrid_transport import Command, Delivery, Receipt

class NativeCloudSender:
    """Uses injected HA executor and Manager callback, never logs tokens.
    SDK 0.2.15 send_commands may filter calls and returns None. None is NOT
    acknowledgement. Actual device state must come from later observations.
    """
    def __init__(self,device_id:str,send:Callable[...,Any],
                 run_sync:Callable[...,Awaitable[Any]],available:Callable[[],bool]):
        self._device_id=device_id;self._send=send;self._run_sync=run_sync;self._available=available
    async def __call__(self,commands:Sequence[Command])->Receipt:
        if not self._available():return Receipt("cloud",Delivery.NOT_SENT,"Cloud session unavailable")
        payload=[{"code":c.code,"value":c.value} for c in commands]
        try:result=await self._run_sync(self._send,self._device_id,payload)
        except Exception:return Receipt("cloud",Delivery.UNKNOWN,"Cloud delivery uncertain")
        if isinstance(result,dict) and result.get("success") is True:return Receipt("cloud",Delivery.CONFIRMED,"Cloud accepted command; state pending")
        if isinstance(result,dict) and result.get("success") is False:return Receipt("cloud",Delivery.REJECTED,"Cloud rejected command")
        return Receipt("cloud",Delivery.UNKNOWN,"SDK did not provide delivery receipt")
