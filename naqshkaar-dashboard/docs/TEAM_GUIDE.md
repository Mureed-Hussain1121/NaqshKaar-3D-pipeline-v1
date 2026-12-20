# From the store to the app: the team's guide

Three projects, next to each other in one folder. They meet only through data.

| Project | Folder | Does |
|---|---|---|
| Scraper | `Naqshkaar-Catalogue-Scapper-v1` | reads the store: price, stock, size, pictures |
| Dashboard | `NaqshKaar-3D-pipeline-v1\naqshkaar-dashboard` | pictures, 3D models, review, publishing |
| App | `Naqshkaar-FYP` | reads the published products from Supabase |

Every product goes: **scraped → size ok → picture ok → queued → generated → reviewed → published**. The dashboard's **Flow** page
shows where each one is, what stops it and who does what next.

## First-time setup (once per computer)

Install Docker Desktop, Node.js 22 or later, Python 3.12 and [uv](https://docs.astral.sh/uv/). Start Docker Desktop. Then, in
PowerShell (each script can be run again at any time; it never replaces anything you have):

```powershell
powershell -ExecutionPolicy Bypass -File Naqshkaar-Catalogue-Scapper-v1\scripts\start.ps1
powershell -ExecutionPolicy Bypass -File NaqshKaar-3D-pipeline-v1\naqshkaar-dashboard\scripts\start.ps1 -Lan
```

The second one keeps running: it is the dashboard, at http://localhost:8100. Make yourself a key in another window and sign in:

```powershell
cd NaqshKaar-3D-pipeline-v1\naqshkaar-dashboard\backend
.venv\Scripts\naqshkaar-dashboard create-key "your name" --scope admin
```

Still to do once, by the owner:
1. Put Supabase's service-role key into `naqshkaar-dashboard\backend\.env` (`SUPABASE_SERVICE_KEY=`). Never in a chat, never in git.
2. Read `docs\supabase\002_catalogue_contract_v1.sql` and run it in Supabase's SQL editor. It only adds columns. Until then stock
   is not published, so a sold-out product is switched off instead.
3. Set up the GPU computer: [GPU_WORKER_SETUP.md](GPU_WORKER_SETUP.md).

## Every week

| | What | How |
|---|---|---|
| 1 | New prices, stock and sizes | scraper: `scripts\weekly.ps1` (about 15 minutes) |
| 2 | Pictures, cut-outs, jobs | dashboard: `scripts\run.ps1` (about 35 s per new picture) |
| 3 | Put right what the Flow page gives to **You** | mostly: a size to check, a cut-out to correct |
| 4 | The GPU computer makes the models | nothing to do; the header shows whether it is online |
| 5 | Review | the **Review** page; press `?` for the keys. `A` approve, `R` reject, `J` next |
| 6 | Publish | the **Publish** page: look at *Preview*, then *Publish all ready*, then *Update prices & stock* |
| 7 | The app reads it | in the app: `uv run poe catalogue-sync --dry-run`, then without `--dry-run` |

A new price or stock needs no new model. A new **size** does not either, if the old model still fits: it is fitted again and waits
for a short review.

## A new list of products to model

The scraper offers candidates, the dashboard looks at their pictures and makes the final list:

1. scraper: `.venv\Scripts\python.exe -m catalogue.cli targets --candidates candidates.json` (the weekly script writes it too)
2. dashboard: `.venv\Scripts\python.exe -m naqshkaar_dashboard.cli choose <path>\candidates.json --report list.md`. It replaces the
   list on the Flow page and queues nothing.
3. `... -m naqshkaar_dashboard.cli contact-sheet <path>\sheet.pdf` and look at every page **before** any GPU time is spent. A picture that
   will not do (something else is in it, the wrong view): write `id reason` in a text file and run step 2 again with `--leave-out <file>`.
4. `scripts\run.ps1` queues the jobs.

A product gets a place only when nothing waits for a person. These do wait, and the Review page asks about them:

| The page says | What to look for | Then |
|---|---|---|
| Made by an AI / probably | Is it exactly the product on the store's page? Often it is not. | Choose a real photo. Accept only when you are sure. |
| The same picture is shown for … | Which size or colour does the photo show? | Accept it for that one only; the other stays out. |
| It shows a room | Is it a real photo, and is the whole product in it? | Accept, or choose another. |
| A set of several pieces | The cut-out keeps all pieces, the size is only the main one's. | Correct the cut-out until only the main piece is left, or set the size of the whole set in the scraper; then press the button that is true. |

An AI picture is never the published photo either while the store has a real one.

## What to look at when reviewing

It is this product; nothing extra was built in (plant, rug, wall, cushion); it stands upright and faces the pink "front"; shape,
colours and surface look like the photo. When a model was stretched between 8 % and 15 %, the page shows both shapes side by side
first. Before you can approve, confirm that its front faces the label (`F`): the size alone cannot tell front from back.

**Next to the photo.** The page shows the model from the angle the photo was taken from, and how much of the photo's outline it covers.
Below 80 % look twice: often something else is in the cut-out (a plant, a lamp), or the shape is wrong. `V` turns the 3D view to that angle. The
number only informs; it never approves.

**Corrected colours.** When the outline fits well and the paint is clearly off, the page offers the model with its paint moved
towards the photo: before and after, next to the photo. Press *Use the corrected colours* only if "after" is closer to the real
product. The move is limited, the weave stays, and it can be taken back. Nothing is changed without that press.

More than 15 % stretch is never accepted: another candidate, then another picture is tried, and then you are asked to check the size.

A cushion or throw lying **on** the product cannot be removed from a photo. Choose another picture, or reject.

## When something fails

| You see | Do this |
|---|---|
| "refused 3 request(s)" in the scraper | The store wants us to slow down. Stop for today; run it again tomorrow. Never faster, never from another address. |
| "Check the listed size" | Open the store's page, read the size, then in the scraper: `python -m catalogue.cli set-dimensions <id> -w .. -d .. -H ..` |
| "ran out of memory" while cutting out | Close the browser and other programs, run `scripts\run.ps1` again: it carries on. |
| "No worker … is online" | Start the GPU computer. Jobs wait; nothing is lost. |
| A job failed | Jobs page → Show log. Then Regenerate on the Review page. |
| "The light file … could not be made" | Run `scripts\start.ps1` again (it installs the model tool), then *Check again*. |
| "Naqshkaar's own check could not run" | The app must lie next to this project with `uv sync` done, or set `APP_REPO` in `backend\.env`. |
| "Supabase already has a row … did not create" | It was entered by hand. See `naqshkaar-dashboard replace-list`, decide, then run the command it gives: `publish <id> --replaces <row>`. |
| The dashboard does not start: port in use | `scripts\start.ps1 -Port 8101`. The app uses 5173; the dashboard's own development page uses 5174. |
| Everything else | `naqshkaar-dashboard db-check` and `supabase-check` (both only read) say what is missing. |

Stopping anything half way is safe. Nothing is published without an approval, and nothing is ever deleted from Supabase's table.

## Rehearse without risk

`python tests\stand_in_supabase.py <folder>` (in `backend`) is a pretend Supabase on your computer. It prints the two settings to
start the dashboard with. Only there can models of the mock engine be published.

## When the app's light changes

The Review page shows models in the app's own light. After a change to `Naqshkaar-FYP\frontend\src\viewer3d\lighting.ts`, copy that
file over `naqshkaar-dashboard\frontend\src\appLighting.ts` (keep the four lines at the top).

## Stores

Only Habitt is scraped. **Interwood's terms forbid it** ("spider, crawl, or scrape", section 12): it stays off until Interwood gives
written permission. A new store needs its terms read first; the scraper refuses to start without that.
