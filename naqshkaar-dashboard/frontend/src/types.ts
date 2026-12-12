// Shapes returned by the dashboard API (backend: naqshkaar_dashboard/services/catalogue.py,
// serializers.py). Keep in step with those files.

export type Status3D = "none" | "generating" | "model_ready" | "failed" | "approved";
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

export interface Asset {
  id: string;
  product_id: number;
  job_id: string | null;
  engine: string | null;
  status: string;
  size_bytes: number;
  target_dimensions_cm: { width: number | null; depth: number | null; height: number | null };
  runtime_meta: Record<string, unknown>;
  file_url: string;
  created_at: string;
}

export interface Job {
  id: string;
  product_id: number;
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
  params?: Record<string, unknown>;
  runtime_meta?: Record<string, unknown>;
  log?: string;
}

export interface ProductDetail extends ProductSummary {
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
    model_ready: number; failed: number; approved: number;
  };
  workers_online: Worker[];
  engines_online: string[];
}

export interface Category { slug: string; name: string; products: number }

export interface Page<T> { total: number; items: T[] }
