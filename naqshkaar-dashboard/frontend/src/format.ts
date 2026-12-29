// Words, colours and number formats used across the UI, in one place so they stay consistent.
import type { Confidence, Dimensions, JobStatus, Stage, Status3D, Who } from "./types";

export const STATUS_3D: Record<Status3D, { label: string; color: string; help: string }> = {
  none: { label: "No model", color: "gray", help: "No 3D model has been generated yet." },
  generating: { label: "Generating", color: "blue", help: "A job is waiting for or running on a GPU worker." },
  model_ready: { label: "To review", color: "teal", help: "A model passed its checks and waits for your review." },
  needs_correction: { label: "Needs fixing", color: "orange", help: "The model failed a check, or the product's size changed since it was checked." },
  failed: { label: "Failed", color: "red", help: "The last attempt failed and there is no model." },
  approved: { label: "Approved", color: "green", help: "A person approved the model. Not in Naqshkaar yet: publish it." },
  published: { label: "Published", color: "grape", help: "The approved model is in Supabase; Naqshkaar shows it." },
};

export const JOB_STATUS: Record<JobStatus, { label: string; color: string }> = {
  queued: { label: "Waiting for a worker", color: "yellow" },
  claimed: { label: "Starting", color: "blue" },
  running: { label: "Running", color: "blue" },
  uploaded: { label: "Model received", color: "teal" },
  succeeded: { label: "Done", color: "green" },
  failed: { label: "Failed", color: "red" },
  cancelled: { label: "Cancelled", color: "gray" },
};

export const ACTIVE_JOB: JobStatus[] = ["queued", "claimed", "running"];
export const isActiveJob = (status: JobStatus) => ACTIVE_JOB.includes(status);

export const CONFIDENCE: Record<Confidence, { label: string; color: string }> = {
  high: { label: "High", color: "green" },
  medium: { label: "Medium", color: "yellow" },
  low: { label: "Low", color: "orange" },
};

export const DIMENSION_SOURCE: Record<string, string> = {
  scraped_spec: "From the store's specification list",
  parsed_text: "Read from the description or title",
  category_default: "Estimated: a typical size for the category",
  manual: "Checked by a person",
};

export function humanizeSlug(slug: string): string {
  const s = slug.replace(/[-_]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function listAxes(detail: string): string {
  const axes = detail.split(",").filter(Boolean);
  return axes.length > 1 ? `${axes.slice(0, -1).join(", ")} and ${axes.at(-1)}` : axes[0] ?? "";
}

interface ReasonText {
  label: string;
  help: (detail: string) => string;
  fix?: (productId: number, detail: string) => string;
}

const SET_SIZE = (id: number) =>
  `python -m catalogue.cli set-dimensions ${id} -w <cm> -d <cm> -H <cm>`;

const REASONS: Record<string, ReasonText> = {
  category_conflict: {
    label: "Category looks wrong",
    help: (d) =>
      `The title names ${humanizeSlug(d)}, but the store listed the product in another collection. ` +
      `The category was not changed: a person decides.`,
    fix: (id, d) => `python -m catalogue.cli set-category ${id} ${d}`,
  },
  unmapped_category: {
    label: "No category",
    help: () => "The store's category is not in our category map, so there is no category and no typical size.",
  },
  missing_description: { label: "No description", help: () => "The store page has no description." },
  multiple_prices_in_field: {
    label: "Several prices",
    help: () => "The price field held more than one price; the lowest was used.",
  },
  dimension_from_category_default: {
    label: "Size estimated",
    help: (d) => `No ${listAxes(d)} was found on the store page; a typical size for the category was used.`,
    fix: SET_SIZE,
  },
  dimensions_missing: {
    label: "Size missing",
    help: (d) => `No ${listAxes(d)} was found, and the category has no typical size.`,
    fix: SET_SIZE,
  },
  dimension_out_of_range: {
    label: "Size looks wrong",
    help: (d) => `The ${listAxes(d)} is far from the category's usual size. Check the store page.`,
    fix: SET_SIZE,
  },
  dimension_unit_assumed_cm: {
    label: "Unit assumed",
    help: () => "The size had no unit; centimetres were assumed.",
    fix: SET_SIZE,
  },
  dimension_unit_guessed_mm: {
    label: "Unit guessed",
    help: () => "The size had no unit; millimetres fitted the category best.",
    fix: SET_SIZE,
  },
  dimension_unit_guessed_inches: {
    label: "Unit guessed",
    help: () => "The size had no unit; inches fitted the category best.",
    fix: SET_SIZE,
  },
  dimension_range_value: {
    label: "Size was a range",
    help: () => "A size was given as a range (for example 100-110 cm); the lower value was used.",
  },
  multiple_dimension_sets: {
    label: "Several sizes",
    help: () => "The page lists several sizes (for example 2- and 3-seater); the first one was used.",
    fix: SET_SIZE,
  },
  variant_picture_unknown: {
    label: "Which picture?",
    help: () => "It is not certain which picture shows this colour or size: choose it on the Review page.",
  },
  set_parts_missing: { label: "Set without part sizes", help: () => "The page does not give each part of the set its own size." },
  dimension_implausible: {
    label: "Impossible size",
    help: (d) => `The ${listAxes(d)} cannot be right for this kind of product. Check the store page.`,
    fix: SET_SIZE,
  },
  dimension_name_mismatch: {
    label: "Size and name disagree",
    help: () => "The listed size does not match the size in the product's name.",
    fix: SET_SIZE,
  },
  dimension_axes_swapped: {
    label: "Sides mixed up",
    help: () => "Width, depth and height seem to be in another order on the store page.",
    fix: SET_SIZE,
  },
  dimension_looks_like_inches: {
    label: "Inches as cm?",
    help: () => "The size looks like inches written as centimetres.",
    fix: SET_SIZE,
  },
  dimension_one_module: {
    label: "One module only",
    help: () => "The size seems to be that of one module, not of the whole product.",
    fix: SET_SIZE,
  },
  dimension_size_not_named: { label: "Whose size?", help: () => "Several sizes are sold, and the page does not say which one this size is.", fix: SET_SIZE },
  dimension_without_mirror: { label: "Height without the mirror", help: () => "It is sold with a mirror, and the height is the dresser's alone. Its picture shows both.", fix: SET_SIZE },
  dimension_part_taller: { label: "Back higher than the whole", help: () => "The page gives the back a greater height than the whole product.", fix: SET_SIZE },
  change_held: { label: "Strange change", help: (d) => `The store changed the ${d || "product"} so much that it may be a mistake. Decide on the Stores page.` },
  dimension_conflict: { label: "Sizes disagree", help: () => "Two parts of the page give different sizes.", fix: SET_SIZE },
  dimension_axes_ambiguous: {
    label: "Width or depth unclear",
    help: () => "Length, width and depth were all given; which one is which was a guess.",
    fix: SET_SIZE,
  },
};

export interface Reason {
  code: string;
  label: string;
  help: string;
  fix: string | null;
}

/** "dimension_from_category_default:width,depth" -> plain words and, if any, the command that fixes it. */
export function explainReason(raw: string, productId: number): Reason {
  const [code, detail = ""] = raw.split(/:(.*)/s);
  const text = REASONS[code];
  if (!text) return { code, label: humanizeSlug(code), help: raw, fix: null };
  return { code, label: text.label, help: text.help(detail), fix: text.fix ? text.fix(productId, detail) : null };
}

const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const decimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

export function formatPrice(price: number | null, currency: string): string {
  return price === null ? "—" : `${currency} ${number.format(price)}`;
}

export function formatSize(d: Pick<Dimensions, "width_cm" | "depth_cm" | "height_cm">): string {
  const values = [d.width_cm, d.depth_cm, d.height_cm];
  if (values.every((v) => v === null)) return "No size";
  return `${values.map((v) => (v === null ? "?" : decimal.format(v))).join(" × ")} cm`;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${decimal.format(n / 1024)} KB`;
  return `${decimal.format(n / 1024 ** 2)} MB`;
}

/** "4 min", "1 h 10 min": how long something takes. */
export function duration(seconds: number): string {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** 188.0 cm as people say it in feet: 6′ 2″. */
export function feet(cm: number): string {
  const inches = Math.round(cm / 2.54);
  return inches < 12 ? `${inches}″` : `${Math.floor(inches / 12)}′${inches % 12 ? ` ${inches % 12}″` : ""}`;
}

export function relativeTime(iso: string | null, now: Date = new Date()): string {
  if (!iso) return "—";
  const seconds = Math.round((now.getTime() - new Date(iso).getTime()) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 14) return `${days} day${days === 1 ? "" : "s"} ago`;
  return new Date(iso).toLocaleDateString();
}

export function absoluteTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "—";
}

/** Shopify CDNs (Habitt is one) resize on the fly with ?width=. Other stores: the URL as it is. */
export function sizedImage(url: string | null, width: number): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    if (!u.pathname.includes("/cdn/shop/")) return url;
    u.searchParams.set("width", String(width));
    return u.toString();
  } catch {
    return url;
  }
}

/** One of our own pictures, no larger than needed: the originals have up to 60 megapixels. */
export function small(url: string | null, px: number): string | null {
  return url && `${url}${url.includes("?") ? "&" : "?"}px=${px}`;
}

export const ASSET_STATUS: Record<string, { label: string; color: string }> = {
  received: { label: "Waiting to be checked", color: "gray" },
  checking: { label: "Checking…", color: "blue" },
  in_review: { label: "Ready for your review", color: "teal" },
  needs_correction: { label: "Needs fixing", color: "orange" },
  approved: { label: "Approved", color: "green" },
  rejected: { label: "Rejected", color: "red" },
  stale: { label: "Size changed: check again", color: "orange" },
};

export const PUBLISH_STATE: Record<string, { label: string; color: string }> = {
  ready: { label: "Not published", color: "teal" },
  published: { label: "Live", color: "grape" },
  update_ready: { label: "Live, newer here", color: "blue" },
  hidden: { label: "Hidden", color: "gray" },
  blocked: { label: "Held back", color: "orange" },
  published_blocked: { label: "Live, needs attention", color: "orange" },
};

export const STAGE: Record<Stage, string> = {
  scraped: "Scraped",
  size_ok: "Size ok",
  picture_ok: "Picture ok",
  queued: "Queued",
  generated: "Generated",
  reviewed: "Reviewed",
  published: "Published",
};

export const WHO: Record<Who, { label: string; color: string }> = {
  person: { label: "You", color: "orange" },
  dashboard: { label: "Dashboard", color: "blue" },
  gpu: { label: "GPU worker", color: "grape" },
  store: { label: "Store", color: "gray" },
  nobody: { label: "Done", color: "teal" },
};

/** A Lab colour (D65), as the server measures it, for the screen. */
export function labToCss([l, a, b]: [number, number, number]): string {
  const fy = (l + 16) / 116;
  const back = (f: number) => (f > 6 / 29 ? f ** 3 : (f - 16 / 116) / 7.787);
  const x = 0.95047 * back(fy + a / 500), y = back(fy), z = 1.08883 * back(fy - b / 200);
  const linear = [3.2404542 * x - 1.5371385 * y - 0.4985314 * z, -0.969266 * x + 1.8760108 * y + 0.041556 * z, 0.0556434 * x - 0.2040259 * y + 1.0572252 * z];
  return `rgb(${linear.map((v) => Math.min(1, Math.max(0, v))).map((v) => Math.round(255 * (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055))).join(" ")})`;
}
