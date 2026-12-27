"""Compatibility shim re-exporting ``bimguard_core.ifc_reader``."""

import bimguard_core.ifc_reader as _core_ifc_reader

_SKIP = frozenset(
    {"__name__", "__package__", "__path__", "__file__", "__loader__", "__spec__", "__cached__"}
)
for _name, _obj in vars(_core_ifc_reader).items():
    if _name not in _SKIP:
        globals()[_name] = _obj
