import pytest


@pytest.fixture(autouse=True)
def reports(monkeypatch, tmp_path_factory):
    """Keep test reports out of the user's real reports folder."""
    folder = tmp_path_factory.mktemp("local")
    monkeypatch.setenv("LOCALAPPDATA", str(folder))
    return folder / "tg-streamfix" / "reports"
