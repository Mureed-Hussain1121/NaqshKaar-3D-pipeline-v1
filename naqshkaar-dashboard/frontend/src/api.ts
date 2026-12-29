// The one place that talks to the backend. Same origin, so the HttpOnly session cookie goes along by
// itself; every change also sends X-Dashboard: 1, which the backend demands (CSRF protection).
import type {
  AppView, Asset, BeddingInfo, BeddingWish, BinItem, DoctorFinding, HeldList, ReadSize, RunLine, StoresOverview, StoreWay, Category, Corner, DashboardSettings, Edits, Engine, Filters, FlowOverview, HealthItem, HistoryItem,
  HomeData, Job, Key, LiveAction, Made, Page, Picture, ProductDetail, ProductSummary, PublishOverview, PublishResult, Quality,
  ReviewList, SetAnswer, SplitView, Stats, StorageUse, Task, TheSet, Worker,
} from "./types";

export class ApiError extends Error {
  /** `field`: which field of a form is not right, when the server says so. */
  constructor(public status: number, message: string, public field: string | null = null) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-Dashboard"] = "1";
  const form = body instanceof FormData; // the browser writes its own Content-Type for a file
  if (body !== undefined && !form) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : form ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "The dashboard server cannot be reached. Is it running?");
  }
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  const data = text ? safeJson(text) : null;
  if (!response.ok) {
    throw new ApiError(response.status, describe(data) ?? `${response.status} ${response.statusText}`, fieldOf(data));
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** FastAPI errors: {"detail": "..."} or {"detail": [{"msg": ...}, ...]}. */
function describe(data: unknown): string | null {
  if (data && typeof data === "object" && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object" && "message" in detail) return String((detail as { message: unknown }).message);
    if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join("; ");
  }
  return typeof data === "string" && data.length < 300 ? data : null;
}

function fieldOf(data: unknown): string | null {
  const detail = data && typeof data === "object" ? (data as { detail?: { field?: unknown } }).detail : null;
  return detail && typeof detail === "object" && typeof detail.field === "string" ? detail.field : null;
}

export interface ProductQuery {
  store?: string | null;
  live?: string | null;
  held?: string | null;
  own?: boolean;
  selected?: boolean;
  search?: string;
  category?: string | null;
  status_3d?: string | null;
  needs_review?: boolean;
  include_inactive?: boolean;
  sort?: string;
  descending?: boolean;
  limit?: number;
  offset?: number;
}

function query(params: object): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "" || value === false) continue;
    q.set(key, String(value));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

function fileForm(file: File): FormData {
  const form = new FormData();
  form.append("file", file, file.name);
  return form;
}

export const api = {
  signIn: (key: string) => request<{ name: string }>("POST", "/api/session", { key }),
  whoAmI: () => request<{ name: string | null }>("GET", "/api/session"),
  signOut: () => request<void>("DELETE", "/api/session"),

  products: (q: ProductQuery) => request<Page<ProductSummary>>("GET", `/api/products${query(q)}`),
  product: (id: number) => request<ProductDetail>("GET", `/api/products/${id}`),
  categories: () => request<Category[]>("GET", "/api/categories"),
  stats: () => request<Stats>("GET", "/api/stats"),

  engines: () => request<Engine[]>("GET", "/api/engines"),
  workers: () => request<Worker[]>("GET", "/api/workers"),
  jobs: (q: { status?: string; product_id?: number; limit?: number; offset?: number }) =>
    request<Page<Job>>("GET", `/api/jobs${query(q)}`),
  job: (id: string) => request<Job>("GET", `/api/jobs/${id}`),
  createJob: (body: {
    product_id: number; engine: string; picture_ids: number[]; candidates?: number; quality?: Quality;
    params?: Record<string, unknown>; priority?: number;
  }) => request<Made>("POST", "/api/jobs", body),
  cancelJob: (id: string) => request<Job>("POST", `/api/jobs/${id}/cancel`),
  retryJob: (id: string) => request<Made>("POST", `/api/jobs/${id}/retry`),
  jobFirst: (id: string) => request<Job>("POST", `/api/jobs/${id}/first`),
  jobTimes: () => request<{ items: { engine: string; quality: string; jobs: number; seconds: number }[] }>("GET", "/api/job-times"),

  home: () => request<HomeData>("GET", "/api/home"),
  goOn: () => request<Task>("POST", "/api/continue"),
  tasks: () => request<{ items: Task[] }>("GET", "/api/tasks"),
  cancelTask: (id: number) => request<Task>("POST", `/api/tasks/${id}/cancel`),
  taskAgain: (id: number) => request<Task>("POST", `/api/tasks/${id}/again`),
  history: (before?: number) => request<{ items: HistoryItem[] }>("GET", `/api/history${query({ before })}`),

  filters: () => request<Filters>("GET", "/api/filters"),
  addProduct: (body: Record<string, unknown>) => request<{ id: number }>("POST", "/api/products", body),
  changeProduct: (id: number, version: number, changes: Record<string, unknown>, reset: string[] = []) =>
    request<Edits>("PATCH", `/api/products/${id}`, { version, changes, reset }),
  copyProduct: (id: number, body: Record<string, unknown>) => request<{ id: number }>("POST", `/api/products/${id}/copy`, body),
  acceptReason: (id: number, version: number, reason: string) =>
    request<Edits>("POST", `/api/products/${id}/accept-reason`, { version, reason }),
  productHistory: (id: number) => request<{ items: HistoryItem[] }>("GET", `/api/products/${id}/history`),
  bulk: (body: {
    product_ids: number[]; action: string; category?: string; engine?: string; quality?: Quality; candidates?: number; sure?: boolean;
  }) => request<{ task?: Task; changed?: number }>("POST", "/api/products/bulk", body),

  pictures: (productId: number) => request<Picture[]>("GET", `/api/products/${productId}/pictures`),
  fetchPictures: (productId: number) => request<Task>("POST", `/api/products/${productId}/pictures/fetch`),
  uploadPicture: (productId: number, file: File) => request<Picture>("POST", `/api/products/${productId}/pictures`, fileForm(file)),
  uploadModel: (productId: number, file: File, piece?: string) => request<Asset>("POST", `/api/products/${productId}/model${query({ piece })}`, fileForm(file)),

  set: (productId: number) => request<TheSet>("GET", `/api/products/${productId}/set`),
  /** `cutOut`: the same photo once more, for this piece alone. */
  pictureOfPiece: (id: number, piece: string | null, cutOut = false) => request<Picture>("POST", `/api/pictures/${id}/piece`, { piece, cut_out: cutOut }),
  pieceModel: (productId: number, piece: string, assetId: string) => request<Asset>("POST", `/api/products/${productId}/set/model`, { piece, asset_id: assetId }),
  splitView: (assetId: string, turn: number | null) => request<SplitView>("GET", `/api/assets/${assetId}/split${turn === null ? "" : `?turn=${turn}`}`),
  split: (assetId: string, cuts: Pick<SplitView, "x" | "z" | "names" | "turn">) => request<{ items: Asset[] }>("POST", `/api/assets/${assetId}/split`, cuts),

  orderPictures: (productId: number, ids: number[]) =>
    request<Picture[]>("POST", `/api/products/${productId}/pictures/order`, { picture_ids: ids }),
  markPicture: (id: number, mark: Picture["mark"]) => request<Picture[]>("POST", `/api/pictures/${id}/mark`, { mark }),
  cutOut: (id: number) => request<Task>("POST", `/api/pictures/${id}/cut-out`),
  outline: async (id: number, points: [number, number, boolean][], box: [number, number, number, number] | null): Promise<Blob> => {
    const response = await fetch(`/api/pictures/${id}/outline`, {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Dashboard": "1" },
      body: JSON.stringify({ points, box }),
    });
    if (!response.ok) throw new ApiError(response.status, describe(safeJson(await response.text())) ?? "It did not work");
    return response.blob();
  },

  bin: () => request<{ days: number; items: BinItem[] }>("GET", "/api/bin"),
  toBin: (kind: BinItem["kind"], ref: string | number, takeOff = false) =>
    request<unknown>("POST", "/api/bin", { kind, ref: String(ref), take_off: takeOff }),
  fromBin: (kind: BinItem["kind"], ref: string) => request<unknown>("POST", "/api/bin/back", { kind, ref }),
  deleteForGood: (kind: BinItem["kind"], ref: string) => request<{ files: number }>("POST", "/api/bin/for-good", { kind, ref }),

  settings: () => request<DashboardSettings>("GET", "/api/settings"),
  setSetting: (name: keyof DashboardSettings, value: unknown) => request<{ value: unknown }>("PUT", `/api/settings/${name}`, { value }),
  keys: () => request<{ items: Key[] }>("GET", "/api/keys"),
  makeKey: (name: string, scope: string) => request<{ id: number; key: string }>("POST", "/api/keys", { name, scope }),
  revokeKey: (id: number) => request<unknown>("POST", `/api/keys/${id}/revoke`),
  storageUse: () => request<StorageUse>("GET", "/api/storage"),
  freeSpace: (codes: string[]) => request<{ files: number; bytes: number }>("POST", "/api/storage/free", { codes }),
  backups: () => request<{ folder: string; items: { name: string; bytes: number; at: string }[] }>("GET", "/api/backups"),
  backUp: () => request<Task>("POST", "/api/backups"),
  health: () => request<{ items: HealthItem[] }>("GET", "/api/health/all"),

  asset: (id: string) => request<Asset>("GET", `/api/assets/${id}`),
  review: (
    id: string, decision: "approve" | "reject",
    more: { note?: string; reason?: string; stretch_ok?: boolean; front_ok?: boolean; notes_ok?: boolean; product_ok?: boolean } = {},
  ) => request<Asset>("POST", `/api/assets/${id}/review`, { decision, ...more }),
  turn: (id: string, degrees: number) => request<Asset>("POST", `/api/assets/${id}/turn`, { degrees }),
  usePaint: (id: string, use: boolean) => request<Asset>("POST", `/api/assets/${id}/paint`, { use }),
  remakeLight: (assetIds?: string[]) =>
    request<{ task: Task | null }>("POST", "/api/assets/remake-light", assetIds ? { asset_ids: assetIds } : {}),
  checkAgain: (id: string) => request<Asset>("POST", `/api/assets/${id}/check-again`),

  stores: () => request<StoresOverview>("GET", "/api/stores"),
  doctor: () => request<{ ready: boolean; findings: DoctorFinding[] }>("GET", "/api/stores/doctor"),
  held: (code: string, store: string | null, offset = 0) => request<HeldList>("GET", `/api/stores/held${query({ code, store, offset })}`),
  runStore: (store: string, way: StoreWay) => request<Task>("POST", `/api/stores/${store}/run`, { way }),
  runLog: (taskId: number) => request<{ lines: RunLine[] }>("GET", `/api/stores/runs/${taskId}/log`),
  heldChange: (productId: number, what: string, accept: boolean) => request<{ message: string }>("POST", `/api/products/${productId}/held-change`, { what, accept }),
  readSizes: (pictureId: number) => request<{ found: ReadSize[] }>("GET", `/api/pictures/${pictureId}/sizes`),

  bedding: (id: string) => request<BeddingInfo>("GET", `/api/assets/${id}/bedding`),
  setBedding: (id: string, wish: BeddingWish | null) => request<Asset>("PUT", `/api/assets/${id}/bedding`, wish ?? undefined),
  /** The bedding alone, as an address the 3D view can open. The caller lets it go (`URL.revokeObjectURL`). */
  beddingPreview: async (id: string, wish: BeddingWish, signal: AbortSignal): Promise<string> => {
    const response = await fetch(`/api/assets/${id}/bedding/preview`, {
      method: "POST", credentials: "same-origin", signal, headers: { "Content-Type": "application/json", "X-Dashboard": "1" }, body: JSON.stringify(wish),
    });
    if (!response.ok) throw new ApiError(response.status, describe(safeJson(await response.text())) ?? "It did not work");
    return URL.createObjectURL(await response.blob());
  },

  flow: (all: boolean) => request<FlowOverview>("GET", `/api/flow${query({ all })}`),
  reviewList: (all: boolean) => request<ReviewList>("GET", `/api/review${query({ all })}`),
  reviewOne: (productId: number, piece?: string | null) => request<ReviewList>("GET", `/api/review/${productId}${query({ piece })}`),
  choosePicture: (id: number) => request<Picture>("POST", `/api/pictures/${id}/choose`),
  acceptPicture: (id: number, setAnswer?: SetAnswer) =>
    request<Picture>("POST", `/api/pictures/${id}/accept`, setAnswer ? { set_answer: setAnswer } : undefined),
  /** `base`: the outline it was made from; somebody else's newer one is never written over. */
  saveMask: (id: number, mask: Blob, base: string) => {
    const form = new FormData();
    form.append("file", mask, "mask.png");
    return request<Picture>("PUT", `/api/pictures/${id}/mask${query({ base })}`, form);
  },
  saveCorners: (id: number, corners: Corner[]) => request<Picture>("PUT", `/api/pictures/${id}/corners`, { corners }),
  regenerate: (productId: number, body: { engine?: string; picture_id?: number; piece?: string } = {}) =>
    request<Made>("POST", `/api/products/${productId}/regenerate`, body),

  publishOverview: () => request<PublishOverview>("GET", "/api/publish"),
  publish: (productId: number, options: { dry_run?: boolean; overwrite_manual?: boolean } = {}) =>
    request<PublishResult>("POST", `/api/products/${productId}/publish`, options),
  live: (productId: number, action: LiveAction, more: { dry_run?: boolean; name?: string } = {}) =>
    request<PublishResult>("POST", `/api/products/${productId}/live`, { action, ...more }),
  appView: (productId: number) => request<AppView>("GET", `/api/products/${productId}/app-view`),
  publishRefresh: () => request<{ updated: number; failed: number }>("POST", "/api/publish/refresh"),
};
