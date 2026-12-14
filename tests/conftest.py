import pytest


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    monkeypatch.setenv("OPENAPPLY_NO_KEYRING", "1")  # tests never read the real password store
