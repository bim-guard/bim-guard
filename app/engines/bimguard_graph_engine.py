import importlib
import sys

sys.modules[__name__] = importlib.import_module("bimguard_core.engines.bimguard_graph_engine")
