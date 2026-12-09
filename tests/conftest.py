"""Engine-comparison tests need the optional Kùzu engine (`pip install -e ".[dev]"`). Without it they are skipped,
so a plain `pip install -e .` checkout still gets a clean run of the Relate tests."""
import importlib.util

import pytest

NEEDS_KUZU = {"test_fdir_engines_and_python_agree_end_to_end", "test_engines_agree_except_known_bugs",
              "test_cli_build_isolated_records_memory", "test_q07_variant_handles_shared_parent_names"}


def pytest_collection_modifyitems(config, items):
    if importlib.util.find_spec("kuzu") is not None:
        return
    skip = pytest.mark.skip(reason="needs the optional kuzu engine: pip install -e '.[dev]'")
    for item in items:
        if "[kuzu]" in item.nodeid or item.originalname in NEEDS_KUZU:
            item.add_marker(skip)
