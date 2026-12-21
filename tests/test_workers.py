"""Worker tests: Ollama streaming + <1s VRAM flush, Blender argument order, Python job isolation."""

import asyncio
import base64
import os

import pytest

from host.hardware import ollama_models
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
