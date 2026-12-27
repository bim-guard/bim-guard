"""Compatibility shim aliasing ``app.modules.ifc_reader`` to ``bimguard_core.ifc_reader``."""

import importlib
import sys

_core = importlib.import_module("bimguard_core.ifc_reader")
for _p in list(__path__):
    if _p not in _core.__path__:
        _core.__path__.append(_p)
sys.modules[__name__] = _core
