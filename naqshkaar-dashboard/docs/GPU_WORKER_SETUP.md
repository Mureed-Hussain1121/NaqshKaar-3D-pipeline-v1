# GPU worker setup: instructions for the agent on the GPU machine

**Audience:** a Claude Code agent (or a person) on the GPU machine, supervised by the project owner.
**Goal:** run the TRELLIS.2 worker so the Naqshkaar 3D dashboard can generate models on this GPU.
**Done when:** the dashboard's header shows this worker online with its GPU, and one real job ends as
"Ready for your review".

## What you are setting up

```
dashboard machine (Windows)                      THIS GPU machine
  naqshkaar-dashboard  :8100  <---- HTTP ----   naqshkaar-worker-trellis2 (Docker)
  job queue, checks, UI                          = your existing TRELLIS.2 image
                                                 + the small worker program, version 2
```

The worker connects OUT to the dashboard, takes a job, downloads the product's cut-out, runs TRELLIS.2 once per
candidate and uploads each model. The dashboard does everything else (scaling to the real size, the light file for the
app, checks, review, Supabase).

## Protocol 2 in short

The worker package in this repository (`naqshkaar-catalogue-studio/generator`, version 2.2.0) already speaks it. You
need this only to understand the log or to change an engine.

| Step | Request | Notes |
|---|---|---|
| 1 | `POST /api/worker/hello`, `/claim` with `"protocol": 2` | An older worker sends none and still works: one model per job through `/result`. |
| 2 | The job | adds `protocol`, `candidates`, `candidates_done`, `limits`, and in `product` the `category`, `material`, `color`. `target_dimensions_m` is the listed size. |
| 3 | `GET` the one input | role `cutout`: **PNG with transparency**, only the product. Never remove the background again. Up to three more pictures come only with the setting `several_pictures`. |
| 4 | `POST /api/worker/jobs/{id}/candidates/{n}` | form: `worker_id`, `file` (master GLB), optional `web` (a light GLB at the same scale), `meta`, `scores` (JSON). Send each one as soon as it is ready; sending the same file twice is harmless. |
| 5 | `POST /api/worker/jobs/{id}/complete` | after the last one. At least one candidate is needed. |

A model may have any scale; +Y is up and the front faces +Z. If the worker stops half way, the next attempt gets the finished
numbers in `candidates_done` and makes only the rest. Candidate `n` uses the job's seed plus `n`.

## This computer: RTX 5070 Ti with 16 GB, and 16 GB of main memory

**Nothing here was measured on such a computer yet.** The worker was written for it and tested with a stand-in for TRELLIS.2. The
first real numbers come from step 7.

TRELLIS.2's own demo asks for 24 GB because it loads everything at once. This worker does not:

- Each network goes from disk straight to the graphics card when its stage starts and leaves when it ends. Networks the chosen
  mode does not use, and the background remover, are never loaded.
- Before every stage it looks at the free main memory and graphics memory. When there is too little it stops with a message that says
  so, instead of being ended by Linux without a word. Such a job is **not** tried again by itself: make room, then regenerate.
- Every model brings the seconds, main memory and graphics memory of each stage (Jobs page → Show log, or `gpu-test memory`).

So start with **`1024_cascade`**, the dashboard's default. Not with `512`: it loses the fabric, and choosing it "to be safe" would hide
whether the real setting works. Go down only when the memory test says that 1024 does not fit.

The 50 series needs PyTorch built for **CUDA 12.8 or later**. An image made for an older CUDA starts and then fails with "no kernel
image is available": report it, do not patch the image.

### Give Docker enough main memory

Docker Desktop runs in WSL 2, and Windows gives WSL only **half** of the memory: 8 GB here, too little. Create or edit
`C:\Users\<you>\.wslconfig` (Notepad; the name starts with a dot and has no `.txt`):

```ini
[wsl2]
memory=12GB
swap=24GB
```

Then, in PowerShell: `wsl --shutdown`, wait ten seconds, start Docker Desktop again and check:

```powershell
docker run --rm alpine free -g      # total: 11 or 12 under Mem, 24 under Swap
```

- `memory=12GB` leaves 4 GB for Windows. More makes Windows itself swap, which is slower than Linux doing it.
- `swap` is a file on `C:`. Keep 30 GB free there. Swap saves a job from being killed when the texture is baked; a stage that lives in
  swap takes many minutes, so it is a net, not a plan.
- Close the browser, VS Code and Teams while models are made. Do not run the dashboard on this computer.

## Rules

1. **Do not reinstall TRELLIS.2** or rebuild its environment. The existing image is the base; the
   Dockerfile only adds the worker program.
2. **Do not change** anything under `naqshkaar-dashboard/backend` or `frontend`. In `naqshkaar-catalogue-studio/generator` only
   `engines/trellis2.py` may need an adjustment to your TRELLIS.2 checkout: show the owner the change. If anything else there
   seems wrong, stop and report it to the owner.
3. **Secrets:** the worker key goes only into `naqshkaar-dashboard/worker/.env` (git-ignored). Never
   commit it, print it in full, or paste it into a chat.
4. **Ask the owner** for anything this document does not settle. Do not guess an IP address or image name.

## You need from the owner

| What | How the owner gets it |
|---|---|
| The dashboard address | On the dashboard machine: `ipconfig` -> IPv4 address. The URL is `http://<that IP>:8100` |
| A worker key | On the dashboard machine: `naqshkaar-dashboard create-key "gpu machine" --scope worker` |
| The TRELLIS.2 image name | `docker images` on this machine (ask the owner which one works) |

The owner must also start the dashboard so other machines can reach it:
`naqshkaar-dashboard serve --host 0.0.0.0 --port 8100`, and allow port 8100 through the Windows firewall
(PowerShell as administrator):
`New-NetFirewallRule -DisplayName "Naqshkaar dashboard" -Direction Inbound -Protocol TCP -LocalPort 8100 -Action Allow -Profile Private`

## Steps

**0. Get the code** (from GitHub; private repositories need the owner's GitHub sign-in on this machine):
```sh
git clone https://github.com/Mureed-Hussain1121/NaqshKaar-3D-pipeline-v1.git
cd NaqshKaar-3D-pipeline-v1
git switch improve/review      # protocol 2 is on this branch until the owner has merged it into main
```
Later, to take the owner's updates: `git pull`, then rebuild the worker (step 5's `up -d --build`). **Needed for 2.2.0 of 2026-12-29.** Every model it
makes then says `worker_version` 2.2.0 in its details.

Run everything from the repository root (the folder that contains `naqshkaar-dashboard/`).

**1. The GPU works in Docker.**
```sh
nvidia-smi
docker run --rm --gpus all <TRELLIS.2 image> nvidia-smi
```
Both must list the GPU. If the second command fails, the
NVIDIA Container Toolkit is missing: report it, do not install drivers without the owner.

**2. The dashboard is reachable from here.**
```sh
curl http://<dashboard IP>:8100/api/health
```
Expect `{"ok":true,...}`. If it times out: the dashboard is not started with `--host 0.0.0.0`, or the
firewall rule is missing (ask the owner).

**3. Find the two values inside the image.** Read-only; it changes nothing:
```sh
sh naqshkaar-dashboard/worker/inspect_image.sh <TRELLIS.2 image>
```
It prints `TRELLIS2_PYTHON=...` and `TRELLIS2_REPO=...`, whether CUDA is available, and where the image
keeps model weights. If it prints NOT FOUND, report its output to the owner.

**4. Fill in the settings.**
```sh
cp naqshkaar-dashboard/worker/.env.example naqshkaar-dashboard/worker/.env
```
Set `TRELLIS2_BASE_IMAGE`, `TRELLIS2_PYTHON`, `TRELLIS2_REPO`, `HF_CACHE_DIR` (from step 3),
`STUDIO_URL`, `STUDIO_API_KEY`. First set **`ENGINES=mock`**.

**5. Connection test without the GPU (mock engine).**
```sh
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml up -d --build
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml logs -f
```
Expect `connected to http://...:8100 as gpu-trellis2; engines: mock`. The owner generates one product
with the **Mock** engine on the Generate 3D page; the log shows `claimed job` and `uploaded`, and the
dashboard shows the model "Ready for your review". The building, network, key and upload all work.

**6. Switch to TRELLIS.2.** Set `ENGINES=trellis2` in `.env`, then:
```sh
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml up -d
```
Expect `engine trellis2 ready` and `connected ... engines: trellis2`. The first job loads the weights
(minutes the first time, faster after). The owner generates one real product with **TRELLIS.2**.

**7. The memory test, then the settings, one at a time.** The dashboard picks eight products that are hard in different ways: a fabric
sofa, a dark velvet chair, a wardrobe, a king bed, a glass or metal table, a thin-legged table, an office chair and an L-shaped sofa.
`naqshkaar-dashboard calibration` shows which; it changes nothing.

Everything below runs **on the dashboard machine**, in `naqshkaar-dashboard\backend`, while the dashboard and this worker are running. One
command does one step: it queues the models, waits, and writes one comparison sheet. Stopped half way? Run it again, it goes on.

```powershell
.venv\Scripts\naqshkaar-dashboard gpu-test memory     # 1 model: seconds and memory of every stage
.venv\Scripts\naqshkaar-dashboard gpu-test a          # 8 models: 1024_cascade with its own number of steps
.venv\Scripts\naqshkaar-dashboard gpu-test a --keep
.venv\Scripts\naqshkaar-dashboard gpu-test b          # + 12 rough shapes, the best fitting one is finished
.venv\Scripts\naqshkaar-dashboard gpu-test c          # + 22 steps instead of 12
.venv\Scripts\naqshkaar-dashboard gpu-test d          # + 1536_cascade
.venv\Scripts\naqshkaar-dashboard gpu-test e          # + several pictures at once (an experiment, off by default)
.venv\Scripts\naqshkaar-dashboard gpu-test several    # one photo, `cycle` and `route` side by side (see below)
.venv\Scripts\naqshkaar-dashboard gpu-test            # where it stands
.venv\Scripts\naqshkaar-dashboard gpu-test --use      # at the end: every job from now on uses what was kept
```

Rules for this day:

1. **Memory first.** Do not start step a while `gpu-test memory` says that less than 1.5 GB stayed free, or when it stopped for memory.
   Then: `.wslconfig` above, close programs, try again. Only if it still does not fit: the last line of "If something goes wrong".
2. **One change at a time.** Every step is what was kept plus its own change, with the same pictures and the same seed. The command does this.
3. **Keep a change only if it is better on most of the eight products.** The command counts: the score is how well the model covers its photo
   from the photo's own angle, and a model the checks refuse loses. Then open the sheet. The score sees the outline, not the
   fabric: a person's eyes have the last word. Worth keeping: `gpu-test b --keep`. If not, simply go on with the next step.
4. A step that makes everything slower has to be clearly better, not just a little.
5. Step e needs a second good picture of the same product; products without one are left out and the command says so.

**Several photos of one product (`gpu-test several`, new in 2.2.0).** Rebuild the worker first (`up -d --build`): an image of 2.1.0 does not know these ways. The
command takes products with at least two good photos and makes each three times with the same seed: from one photo, with `cycle` (one photo per step, in turn), and
with `route` (every part of the object listens to the photo that shows it best, after UMI3D). The sheet shows them beside each other with seconds and memory. If the card's
memory runs out in `route`, the worker goes on with `cycle` and says so in the job. **How good either looks has never been seen on a real GPU**: it is written and tested with
small stand-in networks only. The dashboard uses `cycle` until the owner chooses under Settings, Quality.

Write down for the owner: the table of the memory test, for each step "better on … of 8", seconds per model, and the sheets.

Only then start the rest: `scripts\run.ps1` on the dashboard machine queues the selected products.

**8. Report to the owner:** GPU name and memory, the image name, the values from step 3, the table of the memory test, the sheets
and counts of step 7 (they are in `naqshkaar-dashboard\backend\data\gpu-test`), and the size of the generated GLB (shown under the
model).

## If something goes wrong

| Symptom (worker log) | Cause and fix |
|---|---|
| `engine trellis2 unavailable: TRELLIS2_REPO=... does not exist` | Wrong `TRELLIS2_REPO`: run step 3 again and copy the exact value |
| `No requested engine is usable on this machine` | Read the warning above it; usually the line above |
| `STUDIO_API_KEY is missing or malformed` | The key must start with `nqk_`; make a new worker key |
| `studio not reachable` / connection refused | Step 2 fails: dashboard not on `0.0.0.0`, firewall, or wrong IP |
| HTTP 401 / 403 | Revoked key, or an admin key was used: make a **worker** key |
| `Stopped before '…': only … GB of main memory is free` | Close programs; raise `memory` in `.wslconfig`, `wsl --shutdown`, start Docker again; then Regenerate. It is not retried by itself |
| `Stopped before '…': only … GB of graphics memory is free`, `CUDA out of memory` | Stop other GPU programs (games, browsers with video). Still too little: add `max_num_tokens` 32768 (the shape gets a little coarser), then `texture_size` 2048, and only last `pipeline_type` `512` (dashboard: Generate 3D → Advanced settings). Write down which one helped |
| The worker disappears without a message, `docker compose ps` shows it restarting | Linux ended it for memory (`docker inspect` shows `OOMKilled`): see `.wslconfig` above |
| `401` or `gated repo` while loading `facebook/dinov3-…` | TRELLIS.2 reads the picture with DINOv3, whose weights need an accepted licence: the owner accepts it on huggingface.co with their account and puts a read token into `HF_TOKEN` in `worker/.env`. Not needed when the image already holds the weights |
| `the cut-out has no transparency` | The dashboard is older than this worker: update it (`git pull`, `scripts\start.ps1`) |
| `409 Candidate … was already sent, with another file` | Two workers share one `WORKER_ID`: give each its own |
| Job fails with an error about `pipeline_type` or `run()` | The TRELLIS.2 checkout in the image is newer/older than the adapter expects. Report the full error; do not edit the adapter without the owner |
| Generated model is 100+ MB | Ask the owner to lower `decimation_target` (e.g. 300000) in the dashboard. The app's light file is made separately and stays small |

## Before a commercial launch: one licence

TRELLIS.2 is MIT, and so is this worker. But TRELLIS.2 bakes the texture with **nvdiffrast**, and NVIDIA's licence for it allows
**research and evaluation only**. For the FYP that is fine. Before Naqshkaar earns money with these models the owner has to settle it: ask
NVIDIA for a commercial licence, or have the baking replaced by another rasteriser. Nothing in this repository solves that yet. The same
goes for TRELLIS.2's background remover (RMBG 2.0, non-commercial): this worker never loads it.

## Useful commands

```sh
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml ps        # is it running
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml logs -f   # what it is doing
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml restart   # after changing .env
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml down      # stop it
```
The container restarts by itself after a reboot (`restart: unless-stopped`).
