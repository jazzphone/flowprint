"""These tests need Home Assistant's recorder, which has to start before Home Assistant does."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    yield
