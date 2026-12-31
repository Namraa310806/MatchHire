"""Phase 5A test fixtures.

The locmem cache backend persists for the whole pytest process; without
per-test clearing, jobs:list/match payloads written by one test would be
served to the next. Clear all caches before every test.
"""

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()
