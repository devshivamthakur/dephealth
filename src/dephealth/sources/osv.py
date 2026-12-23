"""OSV batch lookup: one request for the whole tree. Informational only: CVEs are not a signal."""

from __future__ import annotations

from ..cache import DAY, Cache
from ..http import HTTPError, request_json
from .registry import OSV_ECOSYSTEMS

Pin = tuple[str, str, str]  # (ecosystem, name, version)

OSV_BATCH = "https://api.osv.dev/v1/querybatch"
_CHUNK = 1000  # OSV's per-request query limit


def known_vulns(pins: list[Pin], cache: Cache) -> dict[Pin, int]:
    out: dict[Pin, int] = {}
    todo: list[Pin] = []
    for pin in pins:
        hit = cache.get(f"osv:{pin[0]}:{pin[1]}=={pin[2]}")
        if hit is None:
            todo.append(pin)
        else:
            out[pin] = hit["n"]

    for i in range(0, len(todo), _CHUNK):
        chunk = todo[i : i + _CHUNK]
        body = {
            "queries": [
                {"package": {"name": n, "ecosystem": OSV_ECOSYSTEMS[e]}, "version": v}
                for e, n, v in chunk
            ]
        }
        try:
            raw = request_json(OSV_BATCH, method="POST", body=body, timeout=60)
        except HTTPError:
            continue
        for pin, result in zip(chunk, (raw or {}).get("results", []), strict=False):
            n = len(result.get("vulns") or [])
            out[pin] = n
            cache.set(f"osv:{pin[0]}:{pin[1]}=={pin[2]}", {"n": n}, DAY)
    return out
