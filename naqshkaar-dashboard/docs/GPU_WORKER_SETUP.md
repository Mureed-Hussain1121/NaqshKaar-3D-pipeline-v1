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
                                                 + the small worker program (unchanged v1 generator)
```

The worker connects OUT to the dashboard, takes a job, downloads its picture, runs TRELLIS.2, uploads
one GLB. The dashboard does everything else (scaling to real size, checks, review, Supabase).

## Rules

1. **Do not reinstall TRELLIS.2** or rebuild its environment. The existing image is the base; the
   Dockerfile only adds the worker program.
2. **Do not change** anything under `naqshkaar-dashboard/backend`, `frontend` or `naqshkaar-catalogue-studio/generator`.
   If something there seems wrong, stop and report it to the owner.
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
git clone https://github.com/faiqahmed493/NaqshKaar-3D-pipeline-v1.git
cd NaqshKaar-3D-pipeline-v1
```
Later, to take the owner's updates: `git pull`, then rebuild the worker (step 5's `up -d --build`).

Run everything from the repository root (the folder that contains `naqshkaar-dashboard/`).

**1. The GPU works in Docker.**
```sh
nvidia-smi
docker run --rm --gpus all <TRELLIS.2 image> nvidia-smi
```
Both must list the GPU. TRELLIS.2 needs about 24 GB of GPU memory. If the second command fails, the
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

**7. Report to the owner:** GPU name and memory, the image name, the values from step 3, the seconds and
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
| `CUDA out of memory` | Less than ~24 GB free: stop other GPU programs; the job is retried once |
| Job fails with an error about `pipeline_type` or `run()` | The TRELLIS.2 checkout in the image is newer/older than the adapter expects. Report the full error; do not edit the adapter without the owner |
| Generated model is 50+ MB | Ask the owner to lower `decimation_target` (e.g. 200000) and `texture_size` (1024) for TRELLIS.2 in the dashboard (Generate 3D -> Advanced settings), for a browser-friendly size |

## Useful commands

```sh
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml ps        # is it running
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml logs -f   # what it is doing
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml restart   # after changing .env
docker compose -f naqshkaar-dashboard/worker/docker-compose.yml down      # stop it
```
The container restarts by itself after a reboot (`restart: unless-stopped`).
