import ipaddress
import time
from contextlib import contextmanager

import aioice.ice as ice
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCIceServer


def config():
    return RTCConfiguration(
        iceServers=[RTCIceServer(urls="stun:stun.cloudflare.com:3478")],
        bundlePolicy=RTCBundlePolicy.BALANCED,
    )


@contextmanager
def public_path():
    # This CLI has a single peer. Keep CGNAT/overlay interfaces (RFC 6598) for SSH only.
    original = ice.get_host_addresses

    def addresses(use_ipv4, use_ipv6):
        return [
            a
            for a in original(use_ipv4, use_ipv6)
            if ipaddress.ip_address(a) not in ipaddress.ip_network("100.64.0.0/10")
            and (":" not in a or ipaddress.ip_address(a).is_global)
        ]

    ice.get_host_addresses = addresses
    try:
        yield
    finally:
        ice.get_host_addresses = original


def measured(signal):
    async def exchange(offer):
        t = time.monotonic()
        print("STUN mappings", len(set(x for x in offer.sdp.splitlines() if " typ srflx" in x)), flush=True)
        answer = await signal(offer)
        paths = set()
        for line in answer.sdp.splitlines():
            if line.startswith("a=candidate:"):
                parts = line.split()
                if len(parts) >= 8:
                    paths.add((parts[2], parts[5], parts[7]))
        print(
            "Candidates per media",
            [p.count("a=candidate:") for p in answer.sdp.split("\nm=")[1:]],
            flush=True,
        )
        print(
            "answer seconds", round(time.monotonic() - t, 2), "transport/port/type", sorted(paths), flush=True
        )
        return answer

    return exchange
