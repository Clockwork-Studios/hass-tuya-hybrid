"""Private transport design prototype; not wired into Home Assistant yet.

The native Tuya entity/wrapper layer produces semantic code/value commands.
A verified, invertible on-device mapping provides the raw numeric DP form.
No transport retries after uncertain delivery. No actual cloud or LAN client
is instantiated here.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from collections.abc import Awaitable, Callable, Mapping, Sequence
import asyncio
from typing import Any


class Mode(StrEnum):
    LOCAL_FIRST = "local_first"
    LOCAL_ONLY = "local_only"
    CLOUD_ONLY = "cloud_only"


class Delivery(StrEnum):
    CONFIRMED = "confirmed"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Policy:
    mode: Mode = Mode.LOCAL_FIRST
    cloud_fallback: bool = True
    include_cloud_only: bool = False

    def include(self, *, local_capable: bool, cloud_capable: bool) -> bool:
        if self.mode == Mode.LOCAL_ONLY:
            return local_capable
        if self.mode == Mode.CLOUD_ONLY:
            return cloud_capable
        return local_capable or (self.include_cloud_only and cloud_capable)


@dataclass(frozen=True)
class Command:
    code: str
    value: Any


@dataclass(frozen=True)
class LocalBinding:
    dp: int
    code: str
    encode: Callable[[Any], Any]
    validate: Callable[[Any], bool]

    def raw(self, value: Any) -> Any:
        raw = self.encode(value)
        if not self.validate(raw):
            raise ValueError("Value outside verified local schema")
        return raw


@dataclass(frozen=True)
class Receipt:
    transport: str
    delivery: Delivery
    detail: str = ""
    readback_attempted: bool = False


LocalSender = Callable[[Mapping[int, Any]], Awaitable[Receipt]]
CloudSender = Callable[[Sequence[Command]], Awaitable[Receipt]]


class Router:
    """One router per physical device, shared by all its entities.

    Senders must classify a proven pre-send failure as NOT_SENT. Exceptions,
    cancellation and post-send disconnects are never assumed NOT_SENT.
    """

    def __init__(
        self,
        policy: Policy,
        bindings: Sequence[LocalBinding],
        local_send: LocalSender,
        cloud_send: CloudSender,
        cloud_writable: set[str],
    ) -> None:
        self.policy = policy
        self.bindings: dict[str, LocalBinding] = {}
        for binding in bindings:
            if binding.code in self.bindings:
                raise ValueError("Ambiguous semantic code")
            self.bindings[binding.code] = binding
        if len({binding.dp for binding in bindings}) != len(bindings):
            raise ValueError("Ambiguous numeric DP mapping")
        self.local_send = local_send
        self.cloud_send = cloud_send
        self.cloud_writable = frozenset(cloud_writable)
        self._lock = asyncio.Lock()

    async def _send_local(self, values: Mapping[int, Any]) -> Receipt:
        try:
            result = await self.local_send(values)
        except Exception:
            return Receipt("local", Delivery.UNKNOWN, "Local delivery uncertain")
        if result.transport != "local":
            return Receipt("local", Delivery.UNKNOWN, "Invalid local receipt")
        return result

    async def _send_cloud(self, commands: Sequence[Command]) -> Receipt:
        if any(c.code not in self.cloud_writable for c in commands):
            return Receipt("cloud", Delivery.NOT_SENT, "Cloud command not advertised")
        try:
            result = await self.cloud_send(commands)
        except Exception:
            return Receipt("cloud", Delivery.UNKNOWN, "Cloud delivery uncertain")
        if result.transport != "cloud":
            return Receipt("cloud", Delivery.UNKNOWN, "Invalid cloud receipt")
        return result

    async def send(
        self,
        commands: Sequence[Command],
        *,
        local_capable: bool,
        cloud_capable: bool,
    ) -> Receipt:
        async with self._lock:
            if not commands or len({c.code for c in commands}) != len(commands):
                return Receipt("none", Delivery.REJECTED, "Empty or duplicate commands")
            if not self.policy.include(
                local_capable=local_capable, cloud_capable=cloud_capable
            ):
                return Receipt("none", Delivery.NOT_SENT, "Device excluded by policy")
            if self.policy.mode == Mode.CLOUD_ONLY or (not local_capable and self.policy.include_cloud_only and cloud_capable):
                return await self._send_cloud(commands)
            # Resolve the complete batch before sending; never send some DPs
            # locally and then replay the complete batch through the cloud.
            missing = any(c.code not in self.bindings for c in commands)
            if not local_capable or missing:
                receipt = Receipt("local", Delivery.NOT_SENT, "No verified local route")
            else:
                try:
                    raw = {self.bindings[c.code].dp: self.bindings[c.code].raw(c.value) for c in commands}
                except (ValueError, TypeError, KeyError):
                    return Receipt("local", Delivery.REJECTED, "Invalid local command")
                receipt = await self._send_local(raw)
            if (
                receipt.delivery == Delivery.NOT_SENT
                and self.policy.mode == Mode.LOCAL_FIRST
                and self.policy.cloud_fallback
                and cloud_capable
            ):
                return await self._send_cloud(commands)
            return receipt


def invert_enum(mapping: Mapping[Any, Any]) -> Callable[[Any], Any]:
    """Return an inverse only for an explicitly verified bijective mapping."""
    inverse = {semantic: raw for raw, semantic in mapping.items()}
    if len(inverse) != len(mapping):
        raise ValueError("Non-invertible enum conversion")
    def convert(value: Any) -> Any:
        if value not in inverse:
            raise ValueError("Unknown semantic enum value")
        return inverse[value]
    return convert
