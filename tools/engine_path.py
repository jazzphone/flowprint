"""Load Flowprint's engine as `flowprint_engine` straight from its folder, so tools and tests need no Home Assistant."""

import importlib.util
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "custom_components" / "flowprint" / "engine"

if "flowprint_engine" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "flowprint_engine", ENGINE / "__init__.py", submodule_search_locations=[str(ENGINE)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["flowprint_engine"] = module
    spec.loader.exec_module(module)
