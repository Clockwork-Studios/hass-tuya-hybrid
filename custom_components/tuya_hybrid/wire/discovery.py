"""Discovery module for Tuya devices.

based on tuya-convert.py from tuya-convert:
    https://github.com/ct-Open-Source/tuya-convert/blob/master/scripts/tuya-discovery.py

Maintained by @xZetsubou
"""

import os
import asyncio
import json
import logging
from ipaddress import ip_interface
from hashlib import md5
from socket import inet_aton

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .pytuya import parser
from .pytuya.const import TuyaMessage, Affix

_LOGGER = logging.getLogger(__name__)

UDP_KEY = md5(b"yGAdlopoPVldABfn").digest()

PREFIX_55AA_BIN = b"\x00\x00U\xaa"
PREFIX_6699_BIN = b"\x00\x00\x66\x99"
UDP_COMMAND = b"\x00\x00\x00\x00"

DEFAULT_TIMEOUT = 6.0


def decrypt(msg, key):
    def _unpad(data):
        return data[: -ord(data[len(data) - 1 :])]

    cipher = Cipher(algorithms.AES(key), modes.ECB(), default_backend())
    decryptor = cipher.decryptor()
    return _unpad(decryptor.update(msg) + decryptor.finalize()).decode()


def decrypt_udp(message):
    """Decrypt encrypted UDP broadcasts."""
    if message[:4] == PREFIX_55AA_BIN:
        payload = message[20:-8]
        if message[8:12] == UDP_COMMAND:
            return payload
        return decrypt(payload, UDP_KEY)
    if message[:4] == PREFIX_6699_BIN:
        unpacked = parser.unpack_message(message, hmac_key=UDP_KEY, no_retcode=None)
        payload = unpacked.payload.decode()
        # app sometimes has extra bytes at the end
        while payload[-1] == chr(0):
            payload = payload[:-1]
        return payload
    return decrypt(message, UDP_KEY)


class TuyaDiscovery(asyncio.DatagramProtocol):
    """Datagram handler listening for Tuya broadcast messages."""

    def __init__(self, callback=None):
        """Initialize a new BaseDiscovery."""
        self.devices = {}
        self._listeners = []
        self._senders = {}
        self._callback = callback

    async def start(self):
        """Start discovery by listening to broadcasts."""
        loop = asyncio.get_running_loop()
        op_reuse_port = {"reuse_port": True} if os.name != "nt" else {}
        listener = loop.create_datagram_endpoint(
            lambda: self, local_addr=("0.0.0.0", 6666), **op_reuse_port
        )
        encrypted_listener = loop.create_datagram_endpoint(
            lambda: self, local_addr=("0.0.0.0", 6667), **op_reuse_port
        )
        # 7000 is used by encrypted v3.5 discovery. If another local
        # integration owns this port, keep the two existing listeners.
        app_listener = loop.create_datagram_endpoint(
            lambda: self, local_addr=("0.0.0.0", 7000), **op_reuse_port
        )
        results = await asyncio.gather(listener, encrypted_listener, app_listener, return_exceptions=True)
        self._listeners = [result for result in results if not isinstance(result, BaseException)]
        errors = [result for result in results[:2] if isinstance(result, BaseException)]
        if errors:
            self.close()
            raise errors[0]
        _LOGGER.debug("Listening to broadcasts on UDP port 6666, 6667")

    def close(self):
        """Stop discovery."""
        self._callback = None
        for transport, _ in self._listeners:
            transport.close()
        for transport in self._senders.values():transport.close()
        self._senders.clear()

    async def request_info(self,adapters):
        """Send discovery requests and keep sockets to receive unicast replies."""
        loop=asyncio.get_running_loop()
        endpoints=discovery_endpoints(adapters)
        for key in set(self._senders)-set(endpoints):
            self._senders.pop(key).close()
        count=0
        for address,broadcast in endpoints:
            try:
                key=(address,broadcast)
                if key not in self._senders:
                    transport,_=await loop.create_datagram_endpoint(lambda:self,local_addr=(address,0),allow_broadcast=True)
                    self._senders[key]=transport
                self._senders[key].sendto(discovery_packet(address),(broadcast,7000))
                count+=1
            except (OSError,ValueError,TypeError):
                _LOGGER.debug("Tuya active discovery unavailable on an interface")
        return count

    def datagram_received(self, data, addr):
        """Handle received broadcast message."""
        try:
            try:
                data = decrypt_udp(data)
            except Exception as ex:  # pylint: disable=broad-except
                data = data.decode()
            decoded = json.loads(data)
            if not isinstance(decoded,dict) or not decoded.get("gwId"):return
            # Prefer the actual sender address, never a packet-provided
            # arbitrary target (the authenticated session verifies the ID/key).
            decoded["ip"]=addr[0]
            self.device_found(decoded)
        except (json.JSONDecodeError, Exception) as ex:
            # _LOGGER.debug("Bordcast from app from ip: %s", addr[0])
            _LOGGER.debug("Ignored malformed Tuya discovery message")

    def device_found(self, device):
        """Discover a new device."""
        gwid, ip = device.get("gwId"), device.get("ip")
        # If device found but the ip changed.
        if gwid in self.devices and (self.devices[gwid].get("ip") != ip):
            self.devices.pop(gwid)

        if gwid not in self.devices:
            self.devices[gwid] = device
            # Sort devices by ip.
            sort_devices = sorted(
                self.devices.items(), key=lambda i: inet_aton(i[1].get("ip", "0"))
            )
            self.devices = dict(sort_devices)

            _LOGGER.debug("Discovered a Tuya device")
        if self._callback:
            self._callback(device)


def discovery_endpoints(adapters):
    """Only enabled private, directly-connected IPv4 broadcasts."""
    endpoints=set()
    for adapter in adapters:
        if not adapter.get("enabled"):continue
        if adapter.get("name","").startswith(("docker","br-","veth","tailscale","hassio")):continue
        for ip in adapter.get("ipv4",()):
            try:i=ip_interface(f"{ip['address']}/{ip['network_prefix']}")
            except (KeyError,ValueError,TypeError):continue
            if i.version!=4 or not i.ip.is_private or i.ip.is_link_local or i.ip.is_loopback or i.network.prefixlen>=31:continue
            endpoints.add((str(i.ip),str(i.network.broadcast_address)))
    return sorted(endpoints)

def discovery_packet(address):
    """Read-only REQ_DEVINFO; three public protocol fields, no account key."""
    payload=json.dumps({"from":"app","ip":address}).encode()
    return parser.pack_message(TuyaMessage(0,0x25,None,payload,0,True,Affix.prefix_6699.value,True),hmac_key=UDP_KEY)


async def discover():
    """Discover and return devices on local network."""
    discovery = TuyaDiscovery()
    try:
        await discovery.start()
        await asyncio.sleep(DEFAULT_TIMEOUT)
    finally:
        discovery.close()
    return discovery.devices
