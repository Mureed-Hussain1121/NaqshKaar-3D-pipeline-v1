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

The worker package in this repository (`naqshkaar-catalogue-studio/generator`, version 2.0.0) already speaks it. You
need this only to understand the log or to change an engine.

| Step | Request | Notes |
|---|---|---|
| 1 | `POST /api/worker/hello`, `/claim` with `"protocol": 2` | An older worker sends none and still works: one model per job through `/result`. |
| 2 | The job | adds `protocol`, `candidates`, `candidates_done`, `limits`, and in `product` the `category`, `material`, `color`. `target_dimensions_m` is the listed size. |
| 3 | `GET` the one input | role `cutout`: **PNG with transparency**, only the product. Never remove the background again. |
| 4 | `POST /api/worker/jobs/{id}/candidates/{n}` | form: `worker_id`, `file` (master GLB), optional `web` (a light GLB at the same scale), `meta`, `scores` (JSON). Send each one as soon as it is ready; sending the same file twice is harmless. |
| 5 | `POST /api/worker/jobs/{id}/complete` | after the last one. At least one candidate is needed. |

A model may have any scale; +Y is up and the front faces +Z. If the worker stops half way, the next attempt gets the finished
numbers in `candidates_done` and makes only the rest. Candidate `n` uses the job's seed plus `n`.

## This GPU: RTX 5070 Ti, 16 GB

- **TRELLIS.2 asks for about 24 GB** at its full resolution. With 16 GB start with `pipeline_type` `"512"` (in the dashboard:
  Generate 3D → Advanced settings, or the engine's default parameters), note `peak_vram_gb`, then try `"1024"`. Nobody has tested this
  on a 16 GB card for this project yet: report what you measure.
- If it still runs out of memory, the engine `trellis` (the first TRELLIS) is made for 16 GB and is already supported.
- The 50 series needs PyTorch built for **CUDA 12.8 or later**. An image made for an older CUDA starts and then fails with "no kernel
  image is available": report it, do not patch the image.
- The computer has 16 GB of main memory. Close other programs during the first load of the weights.
- Keep `decimation_target` at 500000 or less. The dashboard makes the light file itself; a larger master only costs time.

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
Later, to take the owner's updates: `git pull`, then rebuild the worker (step 5's `up -d --build`).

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

**7. The calibration set.** Eight products that are hard in different ways: a fabric sofa, a dark velvet chair, a wardrobe, a
king bed, a glass or metal table, a thin-legged table, an office chair and an L-shaped sofa. On the dashboard machine the owner runs

```powershell
naqshkaar-dashboard calibration            # which products were chosen; changes nothing
naqshkaar-dashboard calibration --queue    # puts them at the front of the queue
```

The command says which kinds have no product with a good size and picture yet (it ends with exit code 1 then) and queues the
others. On 2026-12-20 the catalogue held 11 scraped products, so most kinds were still missing. Start with what there is.

Let all that were queued finish before making any more. Then look at them on the Review page and write down, per product: the stretch, the
colour distance, seconds and `peak_vram_gb`, and what is visibly wrong. Change **one** setting at a time (`pipeline_type`, then the
number of candidates) and run the set again only if something is wrong in most of them. Only then start the rest.

**8. Report to the owner:** GPU name and memory, the image name, the values from step 3, the seconds and
`peak_vram_gb` of the first TRELLIS.2 job (Jobs page -> Show log, or the worker log), and the size of
the generated GLB (shown under the model).

## If something goes wrong

| Symptom (worker log) | Cause and fix |
|---|---|
| `engine trellis2 unavailable: TRELLIS2_REPO=... does not exist` | Wrong `TRELLIS2_REPO`: run step 3 again and copy the exact value |
| `No requested engine is usable on this machine` | Read the warning above it; usually the line above |
| `STUDIO_API_KEY is missing or malformed` | The key must start with `nqk_`; make a new worker key |
| `studio not reachable` / connection refused | Step 2 fails: dashboard not on `0.0.0.0`, firewall, or wrong IP |
| HTTP 401 / 403 | Revoked key, or an admin key was used: make a **worker** key |
| `CUDA out of memory` | Use a smaller `pipeline_type` ("512"); stop other GPU programs. The job is retried once |
| `the cut-out has no transparency` | The dashboard is older than this worker: update it (`git pull`, `scripts\start.ps1`) |
| `409 Candidate … was already sent, with another file` | Two workers share one `WORKER_ID`: give each its own |
| Job fails with an error about `pipeline_type` or `run()` | The TRELLIS.2 checkout in the image is newer/older than the adapter expects. Report the full error; do not edit the adapter without the owner |
| Generated model is 100+ MB | Ask the owner to lower `decimation_target` (e.g. 300000) in the dashboard. The app's light file is made separately and stays small |

## Useful commands

```sh
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml ps        # is it running
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml logs -f   # what it is doing
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml restart   # after changing .env
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml down      # stop it
```
The container restarts by itself after a reboot (`restart: unless-stopped`).
