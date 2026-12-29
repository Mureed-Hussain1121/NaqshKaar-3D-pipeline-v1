# Naqshkaar 3D dashboard

Everything between the stores and the app, in the browser: read the stores, correct and add products, choose and cut out
pictures, make 3D models on a **GPU worker** (TRELLIS.2 on your GPU machine), look at them, and publish them to Supabase.

```
catalogue scraper ──► PostgreSQL  schema public  (products, picture links)   ◄── owned by the scraper
                          │
                          ▼
                  this dashboard ──► schema studio  (jobs, inputs, models)     ◄── owned by the dashboard
                          ▲  │
         GPU worker  ─────┘  │  pulls jobs over HTTP with an API key, uploads one or more GLBs
         (the generator)     │  (the worker connects OUT; the GPU machine needs no open port)
```

**New here? Read [docs/TEAM_GUIDE.md](docs/TEAM_GUIDE.md): setup, the weekly routine, and what to do when something fails.**
On Windows `scripts\start.ps1` does the whole setup and starts the dashboard; `scripts\run.ps1` does every automatic step.

## Going live (once)

1. **Dashboard:** `backend\.venv\Scripts\naqshkaar-dashboard create-key "your name" --scope admin`,
   then `naqshkaar-dashboard serve --host 0.0.0.0 --port 8100`, open http://localhost:8100 and sign in.
   Allow port 8100 through the firewall if the GPU worker is on another machine (see the GPU guide).
2. **Supabase:** put the service-role key in `backend/.env` (`SUPABASE_SERVICE_KEY=`), run
   `docs/supabase/002_catalogue_contract_v1.sql` in the SQL Editor (recommended), then `naqshkaar-dashboard supabase-check`.
3. **GPU worker:** follow [docs/GPU_WORKER_SETUP.md](docs/GPU_WORKER_SETUP.md) on the GPU machine
   (give its agent that file, a worker key and the dashboard's address).
4. **First product:** Generate 3D -> TRELLIS.2 -> review -> approve -> Publish -> Preview -> Publish.
   Check it appears in Naqshkaar.

Models made by the **mock** test engine can never be published to a real project.

## Status

Done: every page below, sets with a model for each piece, made beds, publishing. **Verified** on real scraped products with
stand-ins for Supabase and the stores, and read-only against the live Supabase. **Not proven yet:** several pictures of one
product (`cycle`, `route`) on a real GPU (`gpu-test several` compares them), and the Stores page against the real stores.

## Setup

Needs the catalogue scraper's PostgreSQL running and migrated (`catalogue-scraper: alembic upgrade head`).

```powershell
cd naqshkaar-dashboard\backend
copy .env.example .env            # put the scraper's DATABASE_URL in it
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\alembic upgrade head            # creates schema `studio`; touches nothing else
.venv\Scripts\naqshkaar-dashboard seed         # engines: trellis2, trellis, mock
.venv\Scripts\naqshkaar-dashboard db-check
.venv\Scripts\naqshkaar-dashboard serve --host 0.0.0.0 --port 8100
```

`--host 0.0.0.0` is needed only when a worker on ANOTHER machine (or in Docker) connects. API docs:
http://localhost:8100/docs

### The web UI

Build it once (and after every UI change); the backend then serves it on the same address:
```powershell
cd naqshkaar-dashboardrontend
npm install
npm run build        # about 30 s
```
Open **http://localhost:8100** and sign in with an admin key (see Keys). You stay signed in on that
browser for 7 days; revoking the key signs it out at once.

| Page | What you do there |
|---|---|
| **Home** | What needs you, with a button for each; what is running. |
| **Products** | Search, filter, choose many. A product's own page changes its name, price, size, category and pieces, brings and cuts out pictures, and adds a product by hand. |
| **Review** | One model after another beside its photo: *Original* or *App version*, approve, send back, turn, dress a bed, split a set. |
| **Generate 3D** | An engine and one to four pictures. |
| **Jobs** | What the GPU does and did; try again, cancel, the log. |
| **Publish** | What the app has and what would change; publish, hide, show again, delete. |
| **Stores** | Read a store now or every day, stop it, settle what was held back. The scraper's own program does the reading. |
| **Settings** | Keys, qualities, storage, backups, health, the bin, history. |

What a person changes lies beside the store's data, never over it (`services/edits.py`). Deleting is a bin for 30 days. Long
work is a task (`services/tasks.py`): it survives closing the page and a restart, and can be stopped.

The header always shows whether a GPU worker is online: jobs queue either way, but only run when a
worker for their engine is connected.

Changing the UI: `npm run dev` serves it on http://localhost:5174 with live reload (the API stays on
8100); `npm test` runs its unit tests.

## Keys

```powershell
naqshkaar-dashboard create-key "gpu machine" --scope worker   # for the GPU worker
naqshkaar-dashboard create-key "me" --scope admin              # for the admin API / UI
naqshkaar-dashboard list-keys
naqshkaar-dashboard revoke-key <id>
```
A key is printed **once**; only its hash is stored. Worker keys cannot administer; admin keys cannot
pose as workers.

## The TRELLIS.2 worker on the GPU machine

`worker/` layers the worker program on your **existing** TRELLIS.2 Docker image (no reinstall):
`Dockerfile.trellis2`, `docker-compose.yml`, `.env.example`, and `inspect_image.sh`, which finds the
Python and TRELLIS.2 folder inside the image. Step-by-step instructions, written for the agent on the
GPU machine: **[docs/GPU_WORKER_SETUP.md](docs/GPU_WORKER_SETUP.md)**.

## Connecting a worker

On the worker machine (the v1 generator package, unchanged):
```
STUDIO_URL=http://<dashboard machine IP>:8100
STUDIO_API_KEY=nqk_...        # a worker key
ENGINES=trellis2
python -m naqshkaar_generator
```
Test without a GPU: `ENGINES=mock`, or the v1 image `naqshkaar-catalogue-studio-generator-mock`
with `STUDIO_URL=http://host.docker.internal:8100`.

## Engines and pictures

| Engine | Pictures | GPU | Note |
|---|---|---|---|
| `trellis2` | 1–4 | 24 GB | Best quality. One clear front view is enough; how several are used (`cycle` or `route`) is a setting. |
| `trellis` | 1–4 | 16 GB | Several views reconstruct hidden sides better. |
| `mock` | 1–8 | none | A textured box at the product's size. For testing. |

Choosing more pictures than an engine uses is **refused**, not silently trimmed.

A job always starts from a cut-out. Pictures are kept by content hash under `backend/data/`, so a retry gets exactly the same
input even if the store changes its picture.

Every picture of a product is judged, not only the store's first one. A real photo of this product alone, at least 1,000 px on its
shortest side, on a plain or transparent background comes first. A picture an AI made (its file says so, or its exact size does),
one that another colour or size shows too, a room scene and a set are taken last, and what only a person can say about them is
written on the model (`services/questions.py`); it stops no job. `choose` makes the final list, `contact-sheet` shows it on paper.

## Jobs

`queued → claimed → running → uploaded` (→ `succeeded` after Phase 4's checks). A worker that stops
sending heartbeats for `JOB_STALE_MINUTES` (20) loses the job, which is queued again until
`JOB_MAX_ATTEMPTS` (2) runs out. Cancelling a running job tells the worker to stop at its next step.

## The contract with the scraper

`src/naqshkaar_dashboard/scraper.py` lists every scraper column the dashboard reads; `db-check`,
`/api/health` and start-up verify them. The dashboard writes only `products.model_status`,
`model3d_url` and `needs_model_refresh` (reserved for it by the scraper's SKILL.md §12, from
Phase 4). It never deletes scraper rows.

## Tests

```powershell
.venv\Scripts\python -m pytest
```
They use a separate database `<db>_dashboard_test` (tests refuse any name not ending in `_test`) and can reach neither the store
nor Supabase. `test_v1_worker.py` runs the worker as it was before protocol 2, `test_protocol_v2.py` today's worker with the mock
engine's faults; tests marked `node` run the real model tool. The pages: `npm test` and `npm run build` in `frontend`.

## Checking and review

When a worker uploads a model, the dashboard checks it within a few seconds:

1. **Fit** it to the product's real W x D x H (metres, +Y up, standing on the floor, centred), turning
   it a quarter turn if its footprint is the wrong way round. Fitting is **lossless**: one root node with
   the transform is added; meshes, materials and textures are byte for byte the engine's. For a set it is the main piece's size.
2. **Measure** the fitted file. Only a file that is broken is refused (and tried again once); everything else is a note for the
   person: every axis within max(5 mm, 1 %); proportions stretched at most ×1.08, or up to ×1.15 after a person compared both
   shapes, above that the app shows a labelled box; only metal looks like metal (a fabric marked as metal is put right); no loose pieces or built-in floor;
   colours like the photo's; a sharp texture; self-contained; opens again.
3. Make the **light file** the app loads (`webmodel/`): 60k to 100k triangles, 2K WebP, Draco, about 1 to 5 MB, never over 15 MB.
   It must keep the model's colours (CIEDE2000 on the same points: at most 3 on average, 8 for 95 % of them) and at least 90 % of
   the fine detail (fabric, wood grain); metal and roughness are 1K. A file made by an older version of the tool is never
   published: `remake-light` or *Make the app version again*.
   Its vertices are in metres with plain float bounds, because the app's server reads the size from them.
4. A model waits **for your review** (Review page). Approving asks
   you to confirm what the checks cannot see: the right product, nothing extra built in (walls, rugs),
   right way up, front facing the pink "front" label. **Turn 90 / 180** fixes orientation; **Check again**
   re-measures after the product's size changed.

Approving sets the scraper's `products.model_status` to `verified` (the column its SKILL.md reserves for
the 3D side). If the store's size changes later, the model becomes **stale** and must be checked again.

## Sets and beds

"King Bed & 2 Side Tables": the product's own model is the largest piece; every other piece has its own (`parts.py`,
`services/pieces.py`), from its own photo, cut out of the set's photo, taken from the same thing sold alone, or cut from a model of
the whole set (`split.py`). A piece without one is a labelled box in the app and stops nothing.

*Dress this bed* (`services/dress.py`) lays a duvet and pillows from our own kit (`backend/src/naqshkaar_dashboard/bedding`, cloth
simulated by `bedding/make_kit.py`) on the mattress it finds, in the app's file only. The file says so
(`asset.extras.shown_with`), and the app tells people that the bedding is not included.

## Publishing to Supabase (what Naqshkaar reads)

One-time setup:
1. Supabase -> Project Settings -> API: copy the **service_role** key into `backend/.env` as
   `SUPABASE_SERVICE_KEY=...` (`SUPABASE_URL` is already set). Never commit it or paste it in a chat.
2. Recommended: run `docs/supabase/002_catalogue_contract_v1.sql` in the Supabase SQL Editor (additive only; it includes 001).
   New columns are used as soon as they exist.
3. `naqshkaar-dashboard supabase-check` must say all columns present and the bucket readable.

Publishing a product uploads `models/<category>/<handle>-<version>.glb` (the light file) and
`thumbnails/<category>/<handle>-<version>.webp` (a real photo: the store's main picture unless an AI made it), then adds or updates its row
in `products` as contract v1 says (`contract/catalogue-product/v1`, the same files in all three repositories):
the app's own category names, prices and sizes as decimal text. Before anything is uploaded the row is checked
against the contract and the file is read by Naqshkaar's own code (`APP_REPO`).

Rules that keep Naqshkaar safe:
- a product the scraper still has a question about, or whose category the app does not know, is not published;
- only **approved** models fitted to the product's **current** size;
- a size **estimated** from the category is never published (set the real one with the scraper's
  `set-dimensions`);
- a row the dashboard **did not create** (your rows entered by hand) is **never overwritten**
  (`publish <id> --replaces <row>`, from `replace-list`, is for when you decide otherwise);
- a new version gets new file names (no stale caches); the old version's files are removed;
- if the row cannot be written, the uploaded files are removed again; a row is deleted only when a person presses *Delete*.

```powershell
naqshkaar-dashboard publish --all-ready --dry-run   # what would be written, writes nothing
naqshkaar-dashboard publish --all-ready             # or the Publish page
naqshkaar-dashboard publish-refresh                 # after each scrape: price, stock, still sold
```
