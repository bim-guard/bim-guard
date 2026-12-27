import importlib
import sys

sys.modules[__name__] = importlib.import_module("bimguard_core.ifc_reader.ontology_namespaces")
