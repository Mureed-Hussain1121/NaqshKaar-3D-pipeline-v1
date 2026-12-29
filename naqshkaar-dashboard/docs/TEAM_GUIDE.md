# From the store to the app: the team's guide

Three projects, next to each other in one folder. They meet only through data.

| Project | Folder | Does |
|---|---|---|
| Scraper | `Naqshkaar-Catalogue-Scapper-v1` | reads the store: price, stock, size, pictures |
| Dashboard | `NaqshKaar-3D-pipeline-v1\naqshkaar-dashboard` | pictures, 3D models, review, publishing |
| App | `Naqshkaar-FYP` | reads the published products from Supabase |

Every product goes: **scraped → size ok → picture ok → queued → generated → reviewed → published**. The dashboard's **Home** page says
what needs you, with a button for each.

| Page | What you do there |
|---|---|
| Home | See what needs you: pictures to choose, models to look at, failed jobs, products ready to publish or changed, sizes held back. |
| Products | Search and filter; choose many and make models, publish, hide, change the category or the working list. Open one to change its name, price, size, category, pieces; to bring or cut out pictures; to add a product by hand. |
| Review | Look at a model beside its photo and approve it or send it back. Dress a bed. |
| Generate 3D | Make a model from one to four pictures. |
| Jobs | What the GPU computer does and did. |
| Publish | Bring products into the app, update, hide, show again, delete. |
| Stores | Read the stores' prices and stock, now or every day; settle what is held back. |
| Settings | Keys, qualities, storage, backups, health, the bin, history. |

**What you change never overwrites the store's data.** It lies beside it, field by field, with your name and "Back to the store's value". Deleting is a
bin for 30 days.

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

| | What | Where |
|---|---|---|
| 1 | New prices, stock and sizes | **Stores**: *Update prices and stock*, or switch on "every day". Once a week *Read the whole store* for new products. The scraper's `scripts\weekly.ps1` does the same. |
| 2 | Settle what is held back | **Stores**, "Held back": the store's own text stands beside the size boxes. |
| 3 | Pictures, cut-outs, jobs | **Home**: *Go on*, or `scripts\run.ps1` (about 35 s per new picture) |
| 4 | The GPU computer makes the models | nothing to do; the header shows whether it is online |
| 5 | Review | **Review**; press `?` for the keys. `A` approve, `R` send back, `J` next |
| 6 | Publish | **Publish**: *What the app gets*, then *Publish* or *Publish again* |
| 7 | The app reads it | in the app: `uv run poe catalogue-sync --dry-run`, then without `--dry-run` |

A new price or stock needs no new model. A new **size** does not either, if the old model still fits: it is fitted again and waits
for a short review.

**A strange change waits for you.** When a store moves a price by more than 60 % or below Rs 500, gives a product another one's name, or replaces all its
pictures, the old value stays and the product is held. On **Stores** press *The store is right* or *A mistake: keep ours*.

## A new list of products to model

The scraper offers candidates, the dashboard looks at their pictures and makes the final list:

1. scraper: `.venv\Scripts\python.exe -m catalogue.cli targets --candidates candidates.json` (the weekly script writes it too)
2. dashboard: `.venv\Scripts\python.exe -m naqshkaar_dashboard.cli choose <path>\candidates.json --report list.md`. It replaces the
   list on the Flow page and queues nothing.
3. `... -m naqshkaar_dashboard.cli contact-sheet <path>\sheet.pdf` and look at every page **before** any GPU time is spent. A picture that
   will not do (something else is in it, the wrong view): write `id reason` in a text file and run step 2 again with `--leave-out <file>`.
4. `scripts\run.ps1` queues the jobs.

The automatic run takes real photos first. What only a person can say about a picture stops no job: it is written on the model, and you answer it when you
approve:

| The model says | What to look for | Then |
|---|---|---|
| Its picture was made by an AI | Is it exactly the product on the store's page? Often it is not. | Send it back and choose a real photo. Approve only when you are sure. |
| Another product has the same picture | Which size or colour does the photo show? | Approve it for that one only. |
| Its picture shows a room | Is it a real photo, and is the whole product in it? | Approve, or choose another. |
| Its picture shows a set | Is only the main piece in the cut-out? | See "Sets" below. |
| Part of it is hidden in the photo | The hidden side is guessed. | Fine for a side table's back; not for its front. |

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

**More than 15 % stretch** can be approved, but the app will show a labelled box until the listed size is right: check it on the store's page.

**App version and Original.** The switch above the model shows the file the app loads, or the model as it was made. When the page says that an older tool made the
app version, press *Make the app version again*: its colours may be wrong.

## Sets: one model per piece

"King Bed & 2 Side Tables" is three pieces. The product's own model is the main piece, the bed. On the product's page, **Pieces** shows how the app will place
them and gives every other piece its model in one of these ways:

| Way | When |
|---|---|
| A picture shows it alone | The store photographed the side table by itself. The best way. |
| Cut it out of a photo of the set | *Show where it is*: click the piece, or draw a box around it. |
| Use the model of … | The same piece is sold alone and has a model. |
| Split a model | One model shows the whole set: move the cuts, name the parts. |
| Nothing | The app draws a box with the piece's name. A set can be published like this. |

Side tables that are part of the headboard are one piece with the bed. Chairs pushed under a table come out better from their own photo.

## A made bed

The store's real photo shows a bare mattress. In Review, **Dress this bed** lays a duvet and pillows on it: choose the colour and the pillows, and *Add a mattress*
when the photo shows only the frame. If it does not lie right, correct the mattress with the sliders. It is part of the app's file only, and the app says that the
bedding is not included.

A cushion or throw lying **on** the product cannot be removed from a photo. Choose another picture, or reject.

## When something fails

| You see | Do this |
|---|---|
| "refused 3 request(s)" in the scraper | The store wants us to slow down. Stop for today; run it again tomorrow. Never faster, never from another address. |
| "Check the listed size" | Open the store's page, read the size and type it on the product's page: `188 cm`, `74 in` or `6 ft 2 in`. Is it drawn in a picture? **Pictures**, *Read sizes from this picture*. |
| A run of the scraper goes wrong | **Stores**, *Check*: it says in plain words what is missing. |
| The text reader or "Click the object" is not installed | In `naqshkaar-dashboard\backend`: `uv pip install --python .venv\Scripts\python.exe -e .` and `.venv\Scripts\naqshkaar-dashboard get-click-model` |
| "ran out of memory" while cutting out | Close the browser and other programs, run `scripts\run.ps1` again: it carries on. |
| "No worker … is online" | Start the GPU computer. Jobs wait; nothing is lost. |
| A job failed | Jobs page → Show log. Then *Try again* on the Jobs page. |
| "The file for the app … could not be made" | Run `scripts\start.ps1` again (it installs the model tool), then *Check again*. |
| "Naqshkaar's own check could not run" | The app must lie next to this project with `uv sync` done, or set `APP_REPO` in `backend\.env`. |
| "Supabase already has a row … did not create" | It was entered by hand. See `naqshkaar-dashboard replace-list`, decide, then run the command it gives: `publish <id> --replaces <row>`. |
| The dashboard does not start: port in use | `scripts\start.ps1 -Port 8101`. The app uses 5173; the dashboard's own development page uses 5174. |
| Everything else | `naqshkaar-dashboard db-check` and `supabase-check` (both only read) say what is missing. |

Stopping anything half way is safe. Nothing is published without an approval, and a row is deleted from the app only when you type the product's name.

## Rehearse without risk

`python tests\stand_in_supabase.py <folder>` (in `backend`) is a pretend Supabase on your computer. It prints the two settings to
start the dashboard with. Only there can models of the mock engine be published.

## When the app's light changes

The Review page shows models in the app's own light. After a change to `Naqshkaar-FYP\frontend\src\viewer3d\lighting.ts`, copy that
file over `naqshkaar-dashboard\frontend\src\appLighting.ts` (keep the four lines at the top).

## Stores

Habitt and Interwood are both read. **Both stores gave their permission on 2026-12-20**; the written copies still have to be filed (`config/stores/*.yaml` in the
scraper). Their limits stay: one run at a time, long pauses, robots.txt first, and three refusals end a run. No proxy and nothing faster, ever. A new store needs
its terms read first; the scraper refuses to start without that.
