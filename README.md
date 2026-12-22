# AnyGPU

> **AnyDesk for GPUs.** Borrow your friend's idle GPU, CPU & RAM over the internet with a 6-digit code, with `<1s` auto-pause & VRAM flush the moment they start gaming.

**Website: https://yesyesyesyesone.github.io/AnyGpu/**

![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Chromebook%20(borrow)-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Mode](https://img.shields.io/badge/execution-Native%20Metal%20%2F%20CUDA-10b981)

<!-- Add your 15-second demo GIF here before submitting -->
<!-- ![AnyGPU Demo](docs/demo.gif) -->

---

## Why AnyGPU?

Cloud GPUs cost **$2–$4/hour**, while RTX gaming PCs and Apple Silicon Mac Studios sit idle most of the day while their owners are asleep, in class, or at work.

**AnyGPU** turns an idle computer into a private compute rig your friends can borrow from a thin MacBook, a Windows laptop, or a Chromebook, all through one clean **AnyDesk-style window** at `http://localhost:8765`.

### How It Compares

| Tool | Cost | Network | Best At | Main Limit |
| :--- | :--- | :--- | :--- | :--- |
| **AnyGPU** | **Free** | **Internet / LAN** | **6-digit friend GPU+CPU borrowing (LLMs, Blender, scripts) + `<1s` game auto-pause** | Trusted friends only; host PC must be on |
| **Exo** | Free | Local network | Splitting large LLMs across home devices | LLMs only |
| **Parsec** | Free* | Internet | Low-latency remote screen / game streaming | Streams a screen; no headless compute jobs |
| **Vast.ai / Salad** | $/hr | Internet | Renting GPUs at scale | Paid marketplace of strangers |

---

## Architecture

```mermaid
flowchart LR
    B["Borrower (Mac / Windows / Linux / Chromebook)<br/>AnyDesk-style UI @ localhost:8765"]
    R["Lightweight Relay Server<br/>6-digit code + 60s TTL + 3-strike lockout"]
    H["Host Rig (Mac Metal / Windows & Linux CUDA)<br/>Allow/Deny pop-up + Safety Sliders"]
    W1["Native Ollama Proxy<br/>(keep_alive: 0 instant VRAM flush)"]
    W2["Compute Runner<br/>(Blender --disable-autoexec / Python)"]
    G["Activity & Game Watcher (250ms poll)<br/>(macOS HIDIdleTime / Win32 GetLastInputInfo)"]

    B <--> |"WebSocket (wss:// when relay is deployed)"| R
    R <--> |"WebSocket (wss:// when relay is deployed)"| H
    H --> W1
    H --> W2
    G -. "Input / game launch -> VRAM eviction" .-> W1
    G -. "Stop & re-queue" .-> W2
```

---

## Core Features

* **AnyDesk-Style Single Window (`http://localhost:8765`):**
  * **Left Panel ("Your Rig — Lend"):** Live 6-digit invite code, chip/GPU/CPU/RAM/Ollama specs, Host Safety Sliders, 1-click **Panic Kick**, and explicit **Allow / Deny** approval for every connection.
  * **Right Panel ("Borrow a Friend's Rig"):** Enter a friend's 6-digit code and use their hardware once they click Allow.
* **Native Workers, No Docker GPU:** Macs use **Metal**, Windows/Linux PCs use **CUDA / OptiX / Vulkan** directly. (Docker on macOS runs in a Linux VM and can't reach the Apple GPU.)
* **Borrow Local AI (Zero Downloads):** Streams tokens from your friend's Ollama models to your laptop with `0 GB` downloaded locally.
* **Borrow Compute Jobs:** Runs packed Blender `.blend` scenes headlessly (`--background --disable-autoexec`) or Python scripts in a temp folder, with live logs and auto-downloaded outputs. The host approves every job, and each job has a timeout.
* **`<1s` Game & Activity Auto-Pause + VRAM Flush:** Polls for mouse/keyboard input and launched games every 250ms, sends `keep_alive: 0` to unload Ollama models from VRAM, and stops/re-queues compute jobs so the host's game isn't slowed down. A 1-click **"Simulate Friend Gaming"** button lets you test it on a single machine.
* **Host Safety Guardrails:** Max GPU temp cap (default `75°C`), disk auto-cleanup, Quiet Hours, and 1-click Panic Kick.
* **Close-Laptop-Safe Queue & Live Stats:** The host holds finished outputs until the borrower reconnects. Shows live tokens/sec and estimated cloud dollars saved.

### Platform Support

| Platform | Lend (Host) | Borrow |
| :--- | :---: | :---: |
| macOS (Apple Silicon, Metal) | ✅ | ✅ |
| Windows (NVIDIA CUDA / OptiX) | ✅ | ✅ |
| Linux (NVIDIA CUDA / Vulkan) | ✅ | ✅ |
| Chromebook | ❌ | ✅ (browser) |

---

## Security: Trusted Friends Only

Running someone else's Python script on your machine is **remote code execution**. AnyGPU's temp folder is **not a sandbox**. Safeguards:

* Every connection needs an explicit **Allow** from the host.
* Every compute job needs host approval and is killed when it hits its timeout.
* Blender always runs with `--disable-autoexec`, so embedded scripts inside `.blend` files don't run.
* Pairing codes expire after 60s, and 3 wrong guesses lock the code.
* **Panic Kick** disconnects the borrower and stops all jobs instantly.

Only lend your rig to people you trust.

---

## Quickstart (1 Command)

**Requirements:** Python 3.10+. Optional: [Ollama](https://ollama.com) (for LLM borrowing) and [Blender](https://www.blender.org) (for render jobs) on the host. On Windows, run `start.sh` from Git Bash or WSL.

```bash
git clone https://github.com/yesyesyesyesone/AnyGpu.git
cd AnyGpu
./start.sh
```

Boots the local relay, host daemon, and dashboard, and opens **`http://localhost:8765`** with your 6-digit code.

To try both sides on one computer, run `./start.sh --demo` and click **Use My Code**. Demo mode doesn't pause when you move the mouse.

### Connecting Two Computers Over the Internet
1. Deploy `relay/` on Render or Fly.io (free tier) to get a public WebSocket URL (`wss://your-relay.onrender.com/ws`).
2. Set `ANYGPU_RELAY=wss://your-relay.onrender.com/ws` on both machines and run `./start.sh`.
3. Host shares the 6-digit code → Borrower enters it → Host clicks **Allow**.

---

## Project Structure

```text
anygpu/
├── relay/            # 6-digit pairing WebSocket relay (60s TTL + 3-strike lockout)
├── host/             # Host daemon: hardware detection, Ollama proxy, Blender/Python runner, auto-pause watcher
├── ui/               # White/slate AnyDesk-style web dashboard (localhost:8765), plain HTML/JS
├── tests/            # End-to-end test (pairing -> job -> auto-pause -> output), Ollama/Blender mocked
├── .gitlab-ci.yml    # GitLab CI pipeline
├── start.sh          # 1-command launcher
├── LICENSE           # MIT
└── README.md
```

---

## Running Tests

```bash
python3 -m pytest tests/
```

CI runs without a GPU, so the tests use a mock Ollama server and a stub Blender runner.

---

## License

MIT License. See [LICENSE](LICENSE).
