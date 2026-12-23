import pytest

from host import workers
from relay.server import create_app
from tests.fakes import BackgroundServer, fake_ollama_app, make_fake_blender


@pytest.fixture
def ollama():
    app = fake_ollama_app()
    with BackgroundServer(app) as server:
        server.app = app
        yield server


@pytest.fixture
def relay():
    with BackgroundServer(create_app()) as server:
        yield server


@pytest.fixture
def fake_blender(tmp_path, monkeypatch):
    real = workers.blender_folders  # this one is a Python script, so its sandbox has to let Python start
    monkeypatch.setattr(workers, "blender_folders", lambda path: real(path) + workers.python_folders())
    return make_fake_blender(tmp_path)
