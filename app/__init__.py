"""BIM-Guard application package."""

import os

# Prevent LiteLLM from fetching its model cost map from GitHub on import (F8).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
