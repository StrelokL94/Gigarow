"""Lookup indexes: a lookup table (the keys of a column, ready to match) is built once and reused.

Twenty XLOOKUP cells that read the same column of a 3-million-row sheet build its key table once instead of
twenty times, and a recalculation after an edit on ANOTHER sheet reuses it too. An entry is only used while the
data it was built from is exactly the same (the objects are checked, not just a version number); the least
recently used entries are dropped when the memory budget is reached.
"""
from __future__ import annotations

import itertools
import threading
import weakref
from collections import OrderedDict

_STAMPS = itertools.count(1)
_LOCK = threading.Lock()
_ENTRIES: "OrderedDict[tuple, tuple]" = OrderedDict()      # key -> (weak refs, value, bytes)
_BYTES = 0
STATS = {"hits": 0, "builds": 0}


def new_stamp() -> int:
    """A number that is never handed out twice: a document gets a new one whenever its data changes."""
    return next(_STAMPS)


def budget() -> int:
    try:
        from largefile import available_ram_bytes
        free = available_ram_bytes()
    except Exception:  # noqa: BLE001
        free = 4 * 1024 ** 3
    return int(min(max(free * 0.2, 256 * 1024 ** 2), 3 * 1024 ** 3))


def _size(v) -> int:
    try:
        return int(v.estimated_size())
    except Exception:  # noqa: BLE001
        try:
            return sum(int(x.estimated_size()) for x in v)
        except Exception:  # noqa: BLE001
            return 1024


def _refs(objs):
    out = []
    for o in objs:
        try:
            out.append(weakref.ref(o))
        except TypeError:
            return None
    return tuple(out)


def _alive(refs, objs) -> bool:
    return len(refs) == len(objs) and all(r() is o for r, o in zip(refs, objs))


def doc_key(doc):
    """(key, objects that must still be the same) for the current data of a sheet, or None."""
    st = getattr(doc, "data_stamp", None)
    if st is None:
        return None
    if getattr(doc, "large", False):
        return (id(doc), st, doc.cache, len(doc.steps), len(doc.overlay or {}), bool(doc.stale_formulas)), (doc,)
    base = getattr(doc, "base", None)
    if base is None:
        return None
    return (id(doc), st, id(base), base.height), (doc, base)


def cached(key, objs, build):
    """The value for key, built with build() the first time (or when the objects it depends on changed)."""
    global _BYTES
    if key is None:
        return build()
    with _LOCK:
        hit = _ENTRIES.get(key)
        if hit is not None and _alive(hit[0], objs):
            _ENTRIES.move_to_end(key)
            STATS["hits"] += 1
            return hit[1]
    val = build()
    refs = _refs(objs)
    if refs is None:
        return val
    size = _size(val)
    with _LOCK:
        STATS["builds"] += 1
        for k in [k for k, (r, _, _) in _ENTRIES.items() if any(x() is None for x in r)]:
            _BYTES -= _ENTRIES.pop(k)[2]                # the data it was made from is gone
        old = _ENTRIES.pop(key, None)
        if old is not None:
            _BYTES -= old[2]
        cap = budget()
        if size > cap:
            return val
        _ENTRIES[key] = (refs, val, size)
        _BYTES += size
        while _BYTES > cap and _ENTRIES:
            _, (_, _, sz) = _ENTRIES.popitem(last=False)
            _BYTES -= sz
    return val


def clear():
    global _BYTES
    with _LOCK:
        _ENTRIES.clear()
        _BYTES = 0


def info() -> str:
    with _LOCK:
        return f"{len(_ENTRIES)} lookup indexes, {_BYTES / 1024 ** 2:,.0f} MB"
