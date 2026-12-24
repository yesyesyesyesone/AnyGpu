# AnyGPU

> Use a friend's gaming PC from your laptop for AI chat, Blender renders and Python scripts. Or turn a spare computer into a 24/7 AI server for up to 25 people. Jobs run in a sandbox, and everything stops the moment the owner starts gaming.

**[Website](https://yesyesyesyesone.github.io/AnyGpu/)** · **[Code on GitHub](https://github.com/yesyesyesyesone/AnyGpu)** · **[Download for Windows](https://github.com/yesyesyesyesone/AnyGpu/releases/latest/download/AnyGPU-Windows.zip)**

**Mac (Apple chip):** paste this into Terminal. It installs the app, or updates it.

```bash
curl -fsSL https://yesyesyesyesone.github.io/AnyGpu/install.sh | sh
```

![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Chromebook%20(borrow)-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://github.com/yesyesyesyesone/AnyGpu/actions/workflows/tests.yml/badge.svg)](https://github.com/yesyesyesyesone/AnyGpu/actions)
![Mode](https://img.shields.io/badge/execution-Native%20Metal%20%2F%20CUDA-10b981)

![AnyGPU: borrow a friend's GPU](web/share.jpg)

The app has three tabs: Share, Borrow and Settings.

![The AnyGPU window, sharing a computer](web/app-share-light.webp)

---

## Why AnyGPU?

Cloud GPUs cost **$2–$4/hour**, while RTX gaming PCs and Apple Silicon Mac Studios sit idle most of the day while their owners are asleep, in class, or at work.

**AnyGPU** turns an idle computer into a private compute rig your friends can borrow from a thin MacBook, a Windows laptop, or a Chromebook, all through one window.

### How It Compares

| Tool | Cost | Network | Best At | Main Limit |
| :--- | :--- | :--- | :--- | :--- |
| **AnyGPU** | **Free** | **Internet / LAN** | **Borrowing a friend's GPU+CPU (LLMs, Blender, scripts), or sharing one as an AI server** | Host PC must be on; needs a relay outside your Wi-Fi |
| **Exo** | Free | Local network | Splitting large LLMs across home devices | LLMs only |
| **Parsec** | Free* | Internet | Low-latency remote screen / game streaming | Streams a screen; no headless compute jobs |
| **Vast.ai / Salad** | $/hr | Internet | Renting GPUs at scale | Paid marketplace of strangers |

---

## Architecture

```mermaid
flowchart LR
    B["Borrower (Mac / Windows / Linux / Chromebook)<br/>the app, or any browser"]
    R["Lightweight Relay Server<br/>codes + 3-strike lockout + Borrow page"]
    H["Host Rig (Mac Metal / Windows & Linux CUDA)<br/>Allow/Deny pop-up + Safety Sliders"]
    W1["Native Ollama Proxy<br/>(keep_alive: 0 instant VRAM flush)"]
    W2["Sandboxed Compute Runner<br/>(Blender --disable-autoexec / Python)"]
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

* **One Window:** lend on the left, borrow on the right. **Panic Kick** disconnects everyone and stops their work.
* **Four Ways to Share:**
  * **One Friend:** a one-time 6-digit code. You allow each person and each job.
  * **24/7 AI Server:** up to 25 people, one 9-digit code that stays the same, AI chat only, and the computer stays awake.
  * **While I Sleep:** open from 11 pm to 8 am. Friends you've allowed come back without asking.
  * **Render Box:** five friends share it for long renders and scripts, with no time limit.
* **Join from Any Browser:** turn on **Share on My Wi-Fi** and send the link. Nothing to install on the other side.
* **A Real Sandbox:** renders and scripts can't read your files, go online or touch your other apps (see [Security](#security)).
* **Native Workers, No Docker GPU:** Macs use **Metal**, Windows/Linux PCs use **CUDA / OptiX / Vulkan** directly. (Docker on macOS runs in a Linux VM and can't reach the Apple GPU.)
* **Borrow Local AI (Zero Downloads):** Streams tokens from your friend's Ollama models to your laptop with `0 GB` downloaded locally.
* **Borrow Compute Jobs:** Runs packed Blender `.blend` scenes headlessly (`--background --disable-autoexec`) or Python scripts, with live logs and auto-downloaded outputs. The host approves every job. A job can run for 8 hours by default; the owner can pick anything from 30 minutes to no limit.
* **`<1s` Game & Activity Auto-Pause + VRAM Flush:** Polls for mouse/keyboard input and launched games every 250ms, sends `keep_alive: 0` to unload Ollama models from VRAM, and stops/re-queues compute jobs so the host's game isn't slowed down. The **Simulate Gaming** button in Settings lets you test it on a single machine.
* **Host Safety Guardrails:** Max GPU temp cap (default `75°C`), disk auto-cleanup, Quiet Hours, and 1-click Panic Kick.
* **Close-Laptop-Safe Queue & Live Stats:** The host holds finished outputs until the borrower reconnects. Shows live tokens/sec and estimated cloud dollars saved.

### Platform Support

| Platform | Lend (Host) | Borrow |
| :--- | :---: | :---: |
| macOS (Apple Silicon, Metal) | ✅ | ✅ |
| Windows (NVIDIA CUDA / OptiX) | ✅ | ✅ |
| Linux (NVIDIA CUDA / Vulkan) | ✅ | ✅ |
| Phone, tablet, Chromebook | ❌ | ✅ (browser) |

---

## Security

Running someone else's script on your computer is **remote code execution**, so every render and script runs in a sandbox ([host/sandbox.py](host/sandbox.py)):

| | Sandbox | Without it |
| :--- | :--- | :--- |
| macOS | Seatbelt, built in | |
| Linux | [bubblewrap](https://github.com/containers/bubblewrap): `sudo apt install bubblewrap` | Scripts are refused |
| Windows | None yet | Scripts are refused, unless you turn that off |

Inside it, a job can use the GPU, Python or Blender, the file it was sent, and its own folder. It can't read your other files, use the network, or see your other apps. When it ends, everything it started is stopped. On top of that:

* You allow each person, and each render and script. The presets that relax this say so.
* One-time codes last 10 minutes and work once. 3 wrong guesses lock you out for 5 minutes.
* Blender always runs with `--disable-autoexec`, so scripts inside `.blend` files don't start.
* The lender can read the prompts and files you send, and so can whoever runs the relay. Wi-Fi links use plain `http`, so only use them on Wi-Fi you trust.

No sandbox is perfect. Only lend to people you trust.

---

## Quickstart (1 Command)

On a Mac or Windows PC you can install the app above instead. The Windows build isn't signed, so click **More info**, then **Run anyway**.

**Requirements to run it from the code:** Python 3.10+. Optional: [Ollama](https://ollama.com) (for LLM borrowing) and [Blender](https://www.blender.org) (for render jobs) on the host. On Windows, run `start.sh` from Git Bash or WSL.

```bash
git clone https://github.com/yesyesyesyesone/AnyGpu.git
cd AnyGpu
./start.sh
```

Opens **`http://localhost:8765`** with your code. To start as an AI server, run `./start.sh --preset ai_server`.

To try both sides on one computer, run `./start.sh --demo` and click **Try it with my own code** on the Borrow tab. Demo mode doesn't pause when you move the mouse.

### Connecting Two Computers Over the Internet
On the same Wi-Fi you don't need this: turn on **Share on My Wi-Fi** and send the link.

1. Put this whole repository on a small server (Render and Fly.io both work) with `pip install -r requirements.txt` as the build step and `python -m relay.server` as the start command.
2. In the app, open Settings and type its address, like `my-relay.onrender.com`, into **Internet Relay**. (Or set `ANYGPU_RELAY=wss://my-relay.onrender.com/ws`.)
3. Send the link the app shows. It opens in any browser, and anyone who has the app can type the code instead, once they use the same relay.

---

## Project Structure

```text
anygpu/
├── relay/            # Pairing relay (codes, 3-strike lockout) that also serves the Borrow page
├── host/             # Host daemon: hardware detection, Ollama proxy, sandboxed Blender/Python runner, auto-pause watcher
├── ui/               # The app's window, plain HTML/JS
├── web/              # The website
├── desktop.py        # The desktop app (desktop.spec packages it)
├── mac-app.sh        # Builds the Mac app on your own Mac, and uploads it to GitHub with --upload
├── tests/            # End-to-end test (pairing -> job -> auto-pause -> output), Ollama/Blender mocked
├── .github/          # GitHub: runs the tests, publishes the website, builds the Mac and Windows apps
├── logos/, models/   # Logo drafts and the 3D graphics card (Blender)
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

## Builds and Releases

Every push to `main` runs the tests and puts `web/` online with GitHub Pages. When the app itself changed, [GitHub Actions](https://github.com/yesyesyesyesone/AnyGpu/actions) also builds the Mac and Windows apps, starts each one to be sure it runs, and puts them on the [Releases page](https://github.com/yesyesyesyesone/AnyGpu/releases).

If GitHub has no Mac free, a project maintainer who has signed in with `gh auth login` can build the Mac app on a Mac with an Apple chip:

```bash
./mac-app.sh --upload
```

---

## License

AnyGPU is free and open source under the [MIT License](LICENSE): you can use, change, share and sell it, as long as you keep the copyright and license notice. It comes with no warranty.

The website uses [three.js](https://threejs.org), also under the MIT License ([its license](web/three-0.180.0/LICENSE)). AnyGPU isn't made or approved by NVIDIA.
