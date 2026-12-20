// The one place that talks to the backend. Same origin, so the HttpOnly session cookie goes along by
// itself; every change also sends X-Dashboard: 1, which the backend demands (CSRF protection).
import type {
  Asset, Category, Corner, Engine, FlowOverview, FlowRun, Job, Page, Picture, ProductDetail, ProductSummary,
  PublishOverview, PublishResult, ReviewList, SetAnswer, Stats, Worker,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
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
    throw new ApiError(response.status, describe(data) ?? `${response.status} ${response.statusText}`);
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
    if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join("; ");
  }
  return typeof data === "string" && data.length < 300 ? data : null;
}

export interface ProductQuery {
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
    product_id: number; engine: string; image_ids: number[];
    params?: Record<string, unknown>; priority?: number;
  }) => request<Job>("POST", "/api/jobs", body),
  cancelJob: (id: string) => request<Job>("POST", `/api/jobs/${id}/cancel`),
  retryJob: (id: string) => request<Job>("POST", `/api/jobs/${id}/retry`),

  asset: (id: string) => request<Asset>("GET", `/api/assets/${id}`),
  review: (
    id: string, decision: "approve" | "reject",
    more: { note?: string; reason?: string; stretch_ok?: boolean; front_ok?: boolean } = {},
  ) => request<Asset>("POST", `/api/assets/${id}/review`, { decision, ...more }),
  turn: (id: string, degrees: number) => request<Asset>("POST", `/api/assets/${id}/turn`, { degrees }),
  usePaint: (id: string, use: boolean) => request<Asset>("POST", `/api/assets/${id}/paint`, { use }),
  checkAgain: (id: string) => request<Asset>("POST", `/api/assets/${id}/check-again`),

  flow: (all: boolean) => request<FlowOverview>("GET", `/api/flow${query({ all })}`),
  flowContinue: () => request<FlowRun>("POST", "/api/flow/continue"),
  reviewList: (all: boolean) => request<ReviewList>("GET", `/api/review${query({ all })}`),
  reviewOne: (productId: number) => request<ReviewList>("GET", `/api/review/${productId}`),
  choosePicture: (id: number) => request<Picture>("POST", `/api/pictures/${id}/choose`),
  acceptPicture: (id: number, setAnswer?: SetAnswer) =>
    request<Picture>("POST", `/api/pictures/${id}/accept`, setAnswer ? { set_answer: setAnswer } : undefined),
  saveMask: (id: number, mask: Blob) => {
    const form = new FormData();
    form.append("file", mask, "mask.png");
    return request<Picture>("PUT", `/api/pictures/${id}/mask`, form);
  },
  saveCorners: (id: number, corners: Corner[]) => request<Picture>("PUT", `/api/pictures/${id}/corners`, { corners }),
  regenerate: (productId: number, body: { engine?: string; picture_id?: number } = {}) =>
    request<{ job_id: string | null; asset_id: string | null }>("POST", `/api/products/${productId}/regenerate`, body),

  publishOverview: () => request<PublishOverview>("GET", "/api/publish"),
  publish: (productId: number, options: { dry_run?: boolean; overwrite_manual?: boolean } = {}) =>
    request<PublishResult>("POST", `/api/products/${productId}/publish`, options),
  publishRefresh: () => request<{ updated: number; failed: number }>("POST", "/api/publish/refresh"),
};
