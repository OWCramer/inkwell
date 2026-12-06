"""Game traffic proxy for Inkwell players.

The emulator sends its web requests through this proxy. Nintendo and Pretendo
hostnames are answered by this server's nginx (over plain HTTP); every other
host is refused, so this is never an open proxy.
"""
from mitmproxy import ctx, http

SUFFIXES = ("pretendo.cc", "pretendo.network", "nintendo.net", "nintendowifi.net", "pretendo-cdn.b-cdn.net")


def _ours(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in SUFFIXES)


def http_connect(flow: http.HTTPFlow) -> None:
    if not _ours(flow.request.host):
        flow.response = http.Response.make(403, b"Inkwell proxy: host not allowed")


def request(flow: http.HTTPFlow) -> None:
    host = flow.request.pretty_host
    if not _ours(host):
        flow.response = http.Response.make(403, b"Inkwell proxy: host not allowed")
        return
    original = flow.request.host_header or host
    # Nintendo hostnames map to their Pretendo equivalents.
    original = original.replace("nintendowifi.net", "pretendo.cc").replace("nintendo.net", "pretendo.cc")
    flow.request.scheme = "http"
    flow.request.host = "127.0.0.1"
    flow.request.port = 80
    flow.request.host_header = original
