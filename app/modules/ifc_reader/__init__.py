"""Compatibility shim forwarding ``app.modules.ifc_reader`` to ``bimguard_core.ifc_reader``."""

import importlib
import sys
import types

_core = importlib.import_module("bimguard_core.ifc_reader")


class _IFCReaderShim(types.ModuleType):
    """Module proxy preserving package ``__path__`` while forwarding monkeypatches to ``_core``."""

    def __getattr__(self, name: str):
        return getattr(_core, name)

    def __setattr__(self, name: str, value) -> None:
        super().__setattr__(name, value)
        if not name.startswith("__"):
            setattr(_core, name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        if hasattr(_core, name):
            delattr(_core, name)


_mod = sys.modules[__name__]
_mod.__class__ = _IFCReaderShim
for _name, _obj in vars(_core).items():
    if not _name.startswith("__"):
        _mod.__dict__[_name] = _obj
