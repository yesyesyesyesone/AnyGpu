import pytest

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
def fake_blender(tmp_path):
    return make_fake_blender(tmp_path)
