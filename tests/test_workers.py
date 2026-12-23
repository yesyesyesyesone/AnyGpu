"""Worker tests: Ollama streaming + <1s VRAM flush, Blender argument order, Python job isolation."""

import asyncio
import base64
import os

import pytest

from host.hardware import ollama_models
from host import sandbox
from host.workers import ComputeRunner, JobError, OllamaProxy, blender_command


def b64(text: str | bytes) -> str:
    return base64.b64encode(text.encode() if isinstance(text, str) else text).decode()


# ---------------------------------------------------------------- Ollama


def test_lists_ollama_models(ollama):
    models = ollama_models(ollama.http)
    assert [m["name"] for m in models] == ["llama3.2:3b", "qwen2.5-coder:7b"]
    assert models[0]["size_gb"] == 2.0


def test_ollama_down_returns_none():
    assert ollama_models("http://127.0.0.1:9") is None


def test_streams_tokens_with_live_tps(ollama):
    tokens = []

    async def on_token(tok, tps):
        tokens.append((tok, tps))

    stats = asyncio.run(OllamaProxy(ollama.http).generate("llama3.2:3b", "hi", on_token))
    assert "".join(t for t, _ in tokens) == "Hello from your friend's GPU!"
    assert stats["tokens"] == 6 and stats["tps"] > 0
    assert all(tps > 0 for _, tps in tokens)


def test_evict_cancels_stream_and_flushes_vram_under_one_second(ollama):
    proxy = OllamaProxy(ollama.http)
    got = []

    async def go():
        async def on_token(tok, tps):
            got.append(tok)

        stream = asyncio.create_task(proxy.generate("llama3.2:3b", "long story", on_token))
        while len(got) < 3:
            await asyncio.sleep(0.01)
        ms = await proxy.evict()
        with pytest.raises(asyncio.CancelledError):
            await stream
        return ms

    ms = asyncio.run(go())
    assert ms < 1000
    assert [m for m, _ in ollama.app.state.unloads] == ["llama3.2:3b"]
    assert ollama.app.state.loaded == set()
    assert len(got) < 50  # stopped well before the 600-token story finished


# ---------------------------------------------------------------- Blender


def test_disable_autoexec_comes_before_blend_path():
    cmd = blender_command("blender", "/tmp/j/scene.blend", "/tmp/j/output", "METAL", 1, 1)
    assert cmd[:4] == ["blender", "--background", "--disable-autoexec", "/tmp/j/scene.blend"]
    assert cmd[-3:] == ["--", "--cycles-device", "METAL"]
    assert "--render-frame" in cmd

    anim = blender_command("blender", "s.blend", "out", "OPTIX", 1, 24)
    assert anim[anim.index("--frame-start") + 1] == "1" and "--render-anim" in anim


def test_blender_job_renders_frames(fake_blender):
    runner = ComputeRunner(backend="METAL", blender_path=fake_blender)
    job = runner.create_job({"kind": "blender", "filename": "scene.blend", "data_b64": b64(b"BLENDER-v5"),
                             "frame_start": 1, "frame_end": 3}, owner="sam")
    logs = []
    state = asyncio.run(runner.run(job, logs.append))
    assert state == "done", (job.error, logs)
    assert [o["name"] for o in job.outputs()] == ["frame_0001.png", "frame_0002.png", "frame_0003.png"]
    assert any("device=METAL" in line for line in logs)
    runner.cleanup(job)
    assert not job.workdir.exists()


# ---------------------------------------------------------------- Python


def test_python_job_runs_isolated_with_stripped_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    script = """
import os, sys
print("secret:", os.environ.get("OPENAI_API_KEY"))
print("isolated:", sys.flags.isolated)
out = os.environ["ANYGPU_OUTPUT_DIR"]
open(os.path.join(out, "result.txt"), "w").write("42")
print("cwd_is_job_dir:", os.path.realpath(os.getcwd()) == os.path.realpath(os.path.dirname(out)))
"""
    runner = ComputeRunner()
    job = runner.create_job({"kind": "python", "filename": "train.py", "data_b64": b64(script)}, owner="sam")
    logs = []
    assert asyncio.run(runner.run(job, logs.append)) == "done"
    assert "secret: None" in logs
    assert "isolated: 1" in logs
    assert "cwd_is_job_dir: True" in logs
    assert job.outputs() == [{"name": "result.txt", "size": 2}]
    runner.cleanup(job)


def test_python_job_timeout_kills_it():
    runner = ComputeRunner()
    job = runner.create_job({"kind": "python", "filename": "spin.py",
                             "data_b64": b64("import time\nprint('start')\ntime.sleep(30)")},
                            owner="sam", default_timeout=0.5)
    assert asyncio.run(runner.run(job, lambda _: None)) == "timeout"
    assert "timeout" in job.error
    runner.cleanup(job)


def test_stop_with_requeue_puts_job_back_in_queue():
    runner = ComputeRunner()
    job = runner.create_job({"kind": "python", "filename": "long.py",
                             "data_b64": b64("import time\nprint('go', flush=True)\ntime.sleep(30)")}, owner="sam")

    async def go():
        logs = []
        task = asyncio.create_task(runner.run(job, logs.append))
        while not logs:
            await asyncio.sleep(0.01)
        runner.stop(job, requeue=True)
        return await asyncio.wait_for(task, timeout=3)

    assert asyncio.run(go()) == "queued"
    runner.cleanup(job)


@pytest.mark.parametrize("request_, message", [
    ({"kind": "shell", "filename": "x.sh", "data_b64": b64("ls")}, "kind"),
    ({"kind": "python", "filename": "x.blend", "data_b64": b64("x")}, ".py"),
    ({"kind": "blender", "filename": "x.blend", "data_b64": "!!!"}, "base64"),
    ({"kind": "blender", "filename": "x.blend", "data_b64": b64("x"), "frame_start": 5, "frame_end": 1}, "frame"),
])
def test_rejects_bad_job_requests(request_, message):
    with pytest.raises(JobError, match=message):
        ComputeRunner().create_job(request_, owner="sam")


def test_path_traversal_filename_is_neutralised():
    runner = ComputeRunner()
    job = runner.create_job({"kind": "python", "filename": "../../etc/evil.py", "data_b64": b64("print(1)")}, owner="sam")
    assert job.input_path.parent == job.workdir
    assert job.filename == "evil.py"
    runner.cleanup(job)


# ---------------------------------------------------------------- the sandbox

sandboxed = pytest.mark.skipif(not sandbox.kind(), reason="this computer has no sandbox")


def run_script(script, runner=None):
    runner = runner or ComputeRunner()
    job, logs = runner.create_job({"kind": "python", "filename": "a.py", "data_b64": b64(script)}, owner="sam"), []
    state = asyncio.run(runner.run(job, logs.append))
    return runner, job, state, logs


@sandboxed
def test_a_script_cannot_reach_the_owners_files_the_network_or_other_apps(tmp_path):
    secret = tmp_path / "diary.txt"
    secret.write_text("private")
    script = f"""
import os, socket, subprocess
def attempt(name, action):
    try: action(); print(name, "GOT OUT")
    except Exception: print(name, "blocked")
attempt("read", lambda: open({str(secret)!r}).read())
attempt("list", lambda: os.listdir({str(tmp_path)!r}))
attempt("home", lambda: os.listdir({os.path.expanduser("~")!r}))
attempt("write", lambda: open({str(tmp_path / "new.txt")!r}, "w"))
attempt("child", lambda: subprocess.run(["/bin/cat", {str(secret)!r}], check=True, capture_output=True))
attempt("link", lambda: os.link({str(secret)!r}, "output/hard"))
attempt("network", lambda: socket.create_connection(("127.0.0.1", {free_port_with_listener()}), 2))
attempt("app", lambda: subprocess.run(["/usr/bin/osascript", "-e", 'tell application "Finder" to count windows'], check=True, capture_output=True, timeout=5))
"""
    runner, job, state, logs = run_script(script)
    assert state == "done", logs
    assert len(logs) == 8 and all(line.endswith("blocked") for line in logs), "\n".join(logs)
    assert not (tmp_path / "new.txt").exists()
    runner.cleanup(job)


def free_port_with_listener():
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    free_port_with_listener.keep = server  # stays open for the rest of the run
    return server.getsockname()[1]


@pytest.mark.skipif(os.name == "nt", reason="links need special rights on Windows")
def test_a_job_cannot_smuggle_files_out_through_links(tmp_path):
    secret = tmp_path / "diary.txt"
    secret.write_text("private")
    runner, job, state, logs = run_script(f"import os\nos.symlink({str(secret)!r}, 'output/gift.txt')\nopen('output/real.txt', 'w').write('ok')")
    assert state == "done", logs
    assert job.outputs() == [{"name": "real.txt", "size": 2}]
    with pytest.raises(OSError):
        job.open_output("gift.txt")
    assert job.open_output("real.txt").read() == b"ok"
    runner.cleanup(job)

    runner, job, state, logs = run_script(f"import os\nos.rmdir('output')\nos.symlink({str(tmp_path)!r}, 'output')")
    assert state == "done" and job.outputs() == [], logs
    with pytest.raises(OSError):
        job.open_output("diary.txt")
    assert secret.exists()
    runner.cleanup(job)
    assert secret.read_text() == "private"


@pytest.mark.skipif(os.name == "nt", reason="uses process groups")
def test_nothing_keeps_running_after_a_job_ends():
    import psutil
    runner, job, state, logs = run_script("import subprocess, sys\nprint(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']).pid, flush=True)")
    assert state == "done", logs
    pid = int(logs[0])
    assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    runner.cleanup(job)


def test_without_a_sandbox_scripts_are_refused_unless_the_owner_says_so(monkeypatch):
    monkeypatch.setattr(sandbox, "kind", lambda: None)
    request = {"kind": "python", "filename": "a.py", "data_b64": b64("print(1)")}
    with pytest.raises(JobError, match="no sandbox"):
        ComputeRunner(need_sandbox=True).create_job(request, owner="sam")
    ComputeRunner(need_sandbox=True).create_job({"kind": "blender", "filename": "a.blend", "data_b64": b64("x")}, owner="sam")
    runner, job, state, logs = run_script("print('ran')", ComputeRunner(need_sandbox=False))
    assert (state, logs) == ("done", ["ran"])


def test_linux_sandbox_command():
    """Built here, run only on Linux: no network, the folder is the only thing it can write to."""
    cmd = sandbox.bubblewrap(["python3", "a.py"], "/tmp", ["/usr"])
    assert cmd[0] == "bwrap" and "--unshare-all" in cmd and "--share-net" not in cmd
    assert cmd[cmd.index("--bind") + 1] == os.path.realpath("/tmp") and cmd.count("--bind") == 1
    assert cmd[-3:] == ["--", "python3", "a.py"]


@pytest.mark.parametrize("owner, asked, expected", [(0, None, 0), (0, 90, 90), (3600, None, 3600), (3600, 60, 60), (3600, 7200, 3600)])
def test_the_borrower_can_only_ask_for_less_time_and_there_can_be_no_limit(owner, asked, expected):
    runner = ComputeRunner(need_sandbox=False)
    job = runner.create_job({"kind": "python", "filename": "a.py", "data_b64": b64("1"), "timeout": asked}, owner="sam", default_timeout=owner)
    assert job.timeout == expected
    runner.cleanup(job)
