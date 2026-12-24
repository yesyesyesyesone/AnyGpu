import pytest

from host import daemon, sandbox, workers
from relay.server import create_app
from tests.fakes import BackgroundServer, fake_ollama_app, make_fake_blender


@pytest.fixture(autouse=True)
def allow_no_sandbox(monkeypatch):
    """The Linux machines that run the tests online have no bubblewrap. There, jobs run as they do for an owner who allows them without a sandbox."""
    if not sandbox.kind():
        monkeypatch.setitem(daemon.DEFAULT_SETTINGS, "need_sandbox", False)
        make = workers.ComputeRunner.__init__
        monkeypatch.setattr(make, "__defaults__", (*make.__defaults__[:-1], False))  # need_sandbox is the last one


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
