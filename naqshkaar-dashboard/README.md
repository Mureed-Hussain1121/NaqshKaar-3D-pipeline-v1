# Naqshkaar 3D dashboard

Turns scraped products into 3D models. It reads the products the **catalogue scraper** collected,
lets a person pick pictures and an engine, queues a generation job, and hands it to a **GPU worker**
(TRELLIS.2 on your GPU machine). Later phases add the web UI (Phase 3), scale checks and publishing
to Supabase (Phase 4).

```
catalogue scraper ──► PostgreSQL  schema public  (products, picture links)   ◄── owned by the scraper
                          │
                          ▼
                  this dashboard ──► schema studio  (jobs, inputs, models)     ◄── owned by the dashboard
                          ▲  │
         GPU worker  ─────┘  │  pulls jobs over HTTP with an API key, uploads one GLB
         (v1 generator,      │  (the worker connects OUT; the GPU machine needs no open port)
          unchanged)
```

## Status (Phase 3)

Done: the web UI (catalogue, 3D generation, jobs), job queue, worker protocol, API keys, picture
download, CLI. **Verified** with the unmodified v1 worker Docker image on a real scraped product.
Not yet: scale qualification and approval, Supabase publishing (Phase 4).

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
| **Catalogue** | Every scraped product. Filter by category, 3D state or review; the cards at the top are filters too. **Columns** shows any field in the table. Click a row (or Enter) for everything: pictures, size and where it came from, review issues with the command that fixes each, the 3D model, the store's specification. |
| **Generate 3D** | Products without a model are listed first. Pick an engine and the pictures, then **Generate**. TRELLIS.2 uses one picture, so choosing another switches to it. The page warns before you start if the size is only an estimate or no worker is online. The model appears with a pink box of the product's real size. |
| **Jobs** | Every job, live. Cancel a running one, run a finished one again, read its log. |

The header always shows whether a GPU worker is online: jobs queue either way, but only run when a
worker for their engine is connected.

Changing the UI: `npm run dev` serves it on http://localhost:5173 with live reload (the API stays on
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
| `trellis2` | **1** | 24 GB | Best quality. Uses one picture only: choose the clearest front view. |
| `trellis` | 1–4 | 16 GB | Several views reconstruct hidden sides better. |
| `mock` | 1–8 | none | A textured box at the product's size. For testing. |

Choosing more pictures than an engine uses is **refused**, not silently trimmed. If your TRELLIS.2
build accepts more, change `studio.engines.max_input_images`; `seed` never overwrites your edit.

Pictures are downloaded from the store **when the job is created**, converted to PNG and stored by
content hash under `backend/data/`, so a retry gets exactly the same input even if the store
changes its picture.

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
58 tests on a separate database `<db>_dashboard_test` (tests refuse any name not ending in `_test`).
`test_v1_worker.py` runs the real v1 worker code in-process; it is skipped unless the generator is
installed: `pip install -e ..\..\naqshkaar-catalogue-studio\generator`.
