// Shapes returned by the dashboard API (backend: naqshkaar_dashboard/services/catalogue.py,
// serializers.py). Keep in step with those files.

export type Status3D =
  | "none" | "generating" | "model_ready" | "needs_correction" | "failed" | "approved" | "published";
export type JobStatus =
  | "queued" | "claimed" | "running" | "uploaded" | "succeeded" | "failed" | "cancelled";
export type Confidence = "high" | "medium" | "low";

export interface Dimensions {
  width_cm: number | null;
  depth_cm: number | null;
  height_cm: number | null;
  source: string | null;
  confidence: Confidence | null;
}

export interface ProductSummary {
  id: number;
  title: string;
  brand: string | null;
  store: { slug: string; name: string };
  category: { slug: string; name: string } | null;
  category_source: "scraped" | "manual";
  price: number | null;
  currency: string;
  in_stock: boolean | null;
  dimensions: Dimensions;
  placement_type: string | null;
  color: string | null;
  material: string | null;
  style: string | null;
  needs_review: boolean;
  review_reasons: string[];
  product_url: string;
  source_product_id: string;
  is_active: boolean;
  primary_image_url: string | null;
  image_count: number;
  retailer: string;
  price_checked_at: string | null;
  live: "live" | "hidden" | "none"; // in the app
  edited: boolean;
  version: number; // of what people changed: a save names the one it was made from
  own: boolean; // added here by hand
  selected: boolean; // on the working list
  line_id: string | null;
  variant_label: string | null;
  components: Piece[] | null;
  pieces: number; // 1: no set
  in_the_bin: boolean;
  status_3d: Status3D;
  latest_asset_id: string | null;
  model_status: string;
  needs_model_refresh: boolean;
  first_seen_at: string | null;
  last_scraped_at: string | null;
  updated_at: string | null;
}

export interface ProductImage {
  id: number;
  source_url: string;
  position: number;
  is_primary: boolean;
}

export type AssetStatus =
  | "received" | "checking" | "in_review" | "needs_correction" | "approved" | "rejected" | "stale";

export interface Check {
  code: string;
  label: string;
  outcome: "pass" | "warn" | "fail" | "pending";
  message: string;
  required: boolean;
}

/** One colour of the model, beside the same place in the photo. Lab: lightness, then two colour axes. */
export interface PaintArea {
  share: number;
  paint: [number, number, number];
  photo: [number, number, number] | null;
  shift: [number, number, number] | null;
  why_not: string | null;
  limited?: boolean;
}

/** The model seen from where the photo was taken. */
export interface PhotoMatch {
  overlap: number;
  azimuth: number;
  elevation: number;
  fov: number;
  elsewhere: number | null;
  areas: PaintArea[];
  offered: boolean;
  pictures: 2 | 3;
}

export interface StoreRun {
  id: number; status: "running" | "success" | "suspect" | "failed" | "stopped"; started_at: string; finished_at: string | null;
  found: number; new: number; updated: number; unchanged: number; failed: number; flagged: number; notes: string | null;
}

export interface StoreInfo {
  slug: string; name: string; products: number; clean: number; runs: StoreRun[]; held: { code: string; count: number; label: string }[];
}

export interface Schedule { on: boolean; at: string; stores: string[] }

export interface StoresOverview {
  stores: StoreInfo[]; schedule: Schedule; folder: string; running: Task | null; ways: Record<StoreWay, string>;
}

export type StoreWay = "known" | "all" | "try";
export type HeldFix = "size" | "pieces" | "category" | "change" | "picture";

export interface HeldProduct {
  id: number; title: string; store: string; product_url: string; category: string | null; price: string | null; edit_version: number;
  size_cm: (number | null)[]; reasons: string[]; page_says: Record<string, string>; suggested: string | null;
  changes: { what: "price" | "name" | "pictures"; old: string | null; new: string | null; since: string | null }[];
}

export interface HeldList { code: string; label: string; fix: HeldFix; total: number; items: HeldProduct[] }

export interface DoctorFinding { code: string; state: "ok" | "warn" | "fail"; text: string; store: string | null; todo: string }

export interface RunLine {
  event: "start" | "request" | "product" | "end" | "error" | "text"; title?: string | null; kind?: string; detail?: string; number?: number;
  message?: string; status?: string; notes?: string[]; store?: string; pause_seconds?: number; url?: string;
}

export interface ReadSize { text: string; cm: string | null; number: string | null; box: [number, number, number, number]; sure: number }

export interface Bedding { colour: string; pillows: number; add_mattress: boolean; by?: string; at?: string }

export interface BeddingWish extends Pick<Bedding, "colour" | "pillows" | "add_mattress"> { mattress: MattressEdges | null }

export interface MattressEdges { left: number; right: number; back: number; front: number; top: number }

export interface BeddingInfo extends Bedding {
  on: boolean; mattress: MattressEdges; by_hand: boolean; problem: string | null; has_pillows: boolean;
  colours: Record<string, string>; size_m: { width: number; depth: number; height: number }; bare_url: string;
}

export interface Asset {
  bedding: Bedding | null; // on a bed, in the app's file only
  id: string;
  product_id: number;
  piece: string | null; // of a set; null: the product itself
  job_id: string | null;
  engine: string | null;
  status: AssetStatus;
  fitted: boolean;
  checks: Check[];
  fitted_extents_m: { width: number; depth: number; height: number } | null;
  distortion: number | null;
  yaw_deg: number;
  auto_yaw_deg: number;
  triangles: number | null;
  checked_at: string | null;
  check_error: string | null;
  review_note: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  size_bytes: number;
  target_dimensions_cm: { width: number | null; depth: number | null; height: number | null };
  runtime_meta: Record<string, unknown>;
  file_url: string;
  web_file_url: string | null; // the light file: exactly what the app loads
  web_size_bytes: number | null;
  web_triangles: number | null;
  candidate: number;
  picture_id: number | null;
  worker_scores: Record<string, unknown>;
  metrics: {
    score?: number;
    photo_overlap?: number;
    correction?: { width: number; depth: number; height: number };
    colour_difference?: number;
    metal_share?: number;
    texture_px?: number;
    sharpness?: number;
    loose?: { share: number; count: number };
    web_colours?: { mean: number; p95: number; before: number[]; after: number[] };
    web_made_by?: string;
  };
  needs_stretch_look: boolean;
  shown_as_a_box: boolean; // stretched above x1.15: the app shows a box
  notes: { code: string; label: string; message: string }[]; // what "Approve anyway?" shows
  approved_with: { by: string; at: string; notes: { code: string; label: string; message: string }[]; exactly_this_product?: boolean } | null;
  web_is_current: boolean;
  uploaded_by: string | null;
  front_confirmed_by: string | null;
  photo_match: PhotoMatch | null;
  photo_picture_url: string | null; // photo | model | model with corrected colours, as one picture
  paint: { by: string; at: string } | null; // the correction is in use
  reject_reason: string | null;
  created_at: string;
}

export interface Job {
  id: string;
  product_id: number;
  piece: string | null;
  product_title: string | null;
  engine: string;
  status: JobStatus;
  progress: number;
  priority: number;
  attempts: number;
  max_attempts: number;
  worker_id: string | null;
  error_message: string | null;
  target_dimensions_cm: {
    width: number | null; depth: number | null; height: number | null; source: string | null;
  };
  asset_id: string | null;
  inputs: {
    position: number; product_image_id: number | null; source_url: string; role: string;
    width_px: number; height_px: number;
  }[];
  created_at: string;
  claimed_at: string | null;
  started_at: string | null;
  heartbeat_at: string | null;
  finished_at: string | null;
  protocol: number;
  from_a_raw_photo: boolean;
  candidates: number;
  asset_ids: string[];
  params?: Record<string, unknown>;
  runtime_meta?: Record<string, unknown>;
  log?: string;
}

/** What came of asking for a model: a job, a model built here, or a task that removes the background first. */
export interface Made { job_id: string | null; asset_id: string | null; task_id: number | null; message: string | null }

export interface Task {
  id: number;
  kind: string;
  title: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  progress: number;
  message: string | null;
  error: string | null;
  cancel_requested: boolean;
  finished: number;
  result: Record<string, unknown>;
  problems: string[];
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface HomeNeed { code: string; count: number; label: string; button: string; to: string }
export interface HomeData {
  needs: HomeNeed[];
  in_the_app: number;
  hidden: number;
  gpu: { online: { id: string; gpu: string | null }[]; last_seen: string | null; waiting_jobs: number };
  last_price_update: string | null;
  working_list: { products: number; stages: { code: Stage; here: number }[] };
  tasks: Task[];
  bin: number;
}

export interface HistoryItem {
  id: number; at: string; who: string; what: string; words: string; product_id: number | null; ref: string | null;
  title: string | null; before: unknown; after: unknown;
}

export interface BinItem {
  kind: "product" | "model" | "picture" | "job"; ref: string; product_id: number; title: string; deleted_at: string;
  deleted_by: string | null; goes_at: string; with_its_product: boolean;
}

export interface Filters {
  held: { code: string; label: string; products: number }[];
  stores: { slug: string; name: string; products: number }[];
}

export interface AppView extends PublishItem {
  row: Record<string, unknown>;
  live_row: Record<string, unknown> | null;
  message: string;
  picture_url: string | null;
  buy_link: { shown: boolean; why: string };
  model_version: string | null; // changes with the app's file: part of its address, so no old one is shown
}

export type Quality = "fast" | "normal" | "best";
export interface DashboardSettings {
  presets: Record<Quality, { label: string; params: Record<string, unknown> }>;
  scraper_folder: string;
  backup_folder: string;
  prices_every_day: { on: boolean; at: string; stores: string[] };
  several_pictures: "cycle" | "route";
}
export interface Key {
  id: number; name: string; scope: "admin" | "worker"; prefix: string; created_at: string; last_used_at: string | null;
  revoked_at: string | null; this_one: boolean;
}
export interface StorageUse {
  kinds: { kind: string; label: string; files: number; bytes: number }[];
  can_go: { code: string; label: string; files: number; bytes: number; some: string[] }[];
}
export interface HealthItem { code: string; label: string; ok: boolean | null; message: string }

export interface Piece {
  key?: string; // as the server names it; sent back as `was`, so a renamed piece keeps its models
  was?: string;
  name: string; category: string; quantity: number;
  width?: string; depth?: string; height?: string; size_source?: "store" | "person";
}

export type EditField =
  | "title" | "description" | "price" | "in_stock" | "category" | "size" | "color" | "material" | "product_url" | "components";

export interface Edits {
  version: number;
  own: boolean;
  changed: Partial<Record<EditField, { by: string; at: string; store: unknown; store_then: unknown; store_changed: boolean }>>;
  updated_by: string | null;
  updated_at: string | null;
  accepted_reasons: string[];
  buy_link: { shown: boolean; why: string };
}

export interface ProductDetail extends ProductSummary {
  edits: Edits;
  description: string | null;
  attributes: { spec?: Record<string, string>; [key: string]: unknown };
  images: ProductImage[];
  jobs: Job[];
  assets: Asset[];
}

export interface Engine {
  code: string;
  display_name: string;
  supports_multi_image: boolean;
  max_input_images: number;
  min_vram_gb: number | null;
  default_params: Record<string, unknown>;
  is_enabled: boolean;
  notes: string | null;
  online_workers: number;
}

export interface Worker {
  id: string;
  engines: string[];
  hostname: string | null;
  gpu_name: string | null;
  gpu_vram_gb: number | null;
  version: string | null;
  online: boolean;
  last_seen_at: string;
}

export interface Stats {
  catalogue: {
    products: number; needs_review: number; no_model: number; generating: number;
    model_ready: number; needs_correction: number; failed: number; approved: number; published: number;
  };
  workers_online: Worker[];
  engines_online: string[];
}

export interface Category { slug: string; name: string; products: number }

export interface Page<T> { total: number; items: T[] }

export type PublishState = "ready" | "published" | "update_ready" | "blocked" | "published_blocked" | "hidden";
export type LiveAction = "publish" | "again" | "refresh" | "hide" | "show" | "delete";

export interface PublishItem {
  product_id: number;
  pieces: number;
  boxes: string[]; // why pieces of the set go without a model
  title: string;
  retailer: string;
  shown_as_a_box: boolean;
  may_stand_backwards: boolean;
  published_by: string | null;
  supabase_id: string | null;
  changed: Record<string, { app: unknown; here: unknown }>;
  state: PublishState;
  reasons: string[];
  asset_id: string | null;
  published_at: string | null;
  model_path: string | null;
  last_error: string | null;
}

export interface PublishOverview { configured: boolean; url: string | null; bucket: string; items: PublishItem[] }

export interface PublishResult {
  product_id: number;
  status: "published" | "skipped" | "failed" | "dry_run";
  message: string;
  row: Record<string, unknown>;
  model_path: string | null;
  thumbnail_path: string | null;
}

export type Corner = [number, number];
export type SetAnswer = "main_part" | "whole_set";

export interface PlacedPiece {
  key: string; name: string; x: number; y: number; turn: number; size_m: [number, number, number]; // width, depth, height
  file_url: string | null; approved: boolean;
}

export interface SetPiece {
  key: string; name: string; category: string; quantity: number; main: boolean;
  size_cm: number[] | null; size_source: "store" | "person";
  picture_ids: number[]; models: Asset[];
  state: "no_size" | "approved" | "making" | "to_review" | "failed" | "none";
  sold_alone: { product_id: number; title: string; asset_id: string | null; size_cm: number[] | null; difference: number | null }[];
}

export interface TheSet { product_id: number; title: string; count: number; pieces: SetPiece[]; placed: PlacedPiece[] | null }

export interface SplitView {
  asset_id: string; turn: number; front: string; above: string; size_m: number[]; x: number[]; z: number[]; names: (string | null)[][];
  how: "gaps" | "sizes" | "none"; pieces: { key: string; name: string; quantity: number }[];
}

export interface Picture {
  id: number;
  product_id: number;
  piece: string | null;
  source_url: string;
  listed: boolean;
  width_px: number | null;
  height_px: number | null;
  score: number | null;
  scores: Record<string, number>;
  original_url: string | null;
  cutout_url: string | null;
  mask_url: string | null;
  mask_version: string;
  origin: "store" | "upload" | "set"; // set: one piece of the photo of the whole set
  file_name: string | null;
  added_by: string | null;
  mark: "main" | "side" | "not_this" | null;
  position: number;
  corners: Corner[] | null;
  made_by: string | null;
  edited_by: string | null;
  chosen: boolean;
  chosen_by: string | null;
  accepted_by: string | null;
  ai_mark: "named" | "probable" | null; // an AI made it, or probably did
  asks_about_set: boolean; // several pieces, but the size is only the main one's
  problems: string[];
  error: string | null;
}

export type Stage = "scraped" | "size_ok" | "picture_ok" | "queued" | "generated" | "reviewed" | "published";
export type Who = "dashboard" | "person" | "gpu" | "store" | "nobody";

export interface FlowItem {
  product_id: number;
  pieces: number;
  title: string;
  store: string | null;
  category: string | null;
  price: string | null;
  in_stock: boolean | null;
  product_url: string;
  asset_id: string | null;
  stage: Stage;
  who: Who;
  action: string;
  blocker: string | null;
}

export interface FlowOverview {
  stages: { code: Stage; here: number }[];
  waiting_for: Partial<Record<Who, number>>;
  selected: number;
  showing: "all" | "selected";
  items: FlowItem[];
}

export interface FlowRun {
  queued: number; built: number; checked: number; stale: number; problems: string[] | null;
}

export interface ReviewItem {
  piece: string | null; // one piece of a set, reviewed like a product
  product: Pick<ProductSummary,
    "id" | "title" | "store" | "category" | "price" | "currency" | "dimensions" | "color" | "material" | "product_url" | "review_reasons">;
  is_flat: boolean;
  is_set: boolean;
  pictures: Picture[];
  candidates: Asset[];
  step: { stage: Stage; action: string; blocker: string | null };
}

export interface ReviewList { items: ReviewItem[]; reject_reasons: Record<string, string> }
