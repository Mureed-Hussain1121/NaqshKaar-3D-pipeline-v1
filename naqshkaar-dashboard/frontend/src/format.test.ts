import { describe, expect, it } from "vitest";
import { duration, explainReason, feet, formatPrice, formatSize, labToCss, relativeTime, sizedImage } from "./format";

describe("explainReason", () => {
  it("names the suggested category and gives the exact fix", () => {
    const r = explainReason("category_conflict:armchairs", 6);
    expect(r.label).toBe("Category looks wrong");
    expect(r.help).toContain("Armchairs");
    expect(r.fix).toBe("python -m catalogue.cli set-category 6 armchairs");
  });
  it("lists the axes a default size was used for", () => {
    expect(explainReason("dimension_from_category_default:width,depth", 7).help).toContain("width and depth");
  });
  it("still shows an unknown code instead of hiding it", () => {
    const r = explainReason("brand_new_code:x", 1);
    expect(r.label).toBe("Brand new code");
    expect(r.help).toBe("brand_new_code:x");
    expect(r.fix).toBeNull();
  });
});

describe("formatting", () => {
  it("formats sizes, missing axes and missing sizes", () => {
    expect(formatSize({ width_cm: 119.4, depth_cm: 71.1, height_cm: 71 })).toBe("119.4 × 71.1 × 71 cm");
    expect(formatSize({ width_cm: 80, depth_cm: null, height_cm: 85 })).toBe("80 × ? × 85 cm");
    expect(formatSize({ width_cm: null, depth_cm: null, height_cm: null })).toBe("No size");
  });
  it("formats prices", () => {
    expect(formatPrice(52260, "PKR")).toBe("PKR 52,260");
    expect(formatPrice(null, "PKR")).toBe("—");
  });
  it("says how long ago", () => {
    const now = new Date("2026-12-12T12:00:00Z");
    expect(relativeTime("2026-12-12T11:59:50Z", now)).toBe("just now");
    expect(relativeTime("2026-12-12T09:00:00Z", now)).toBe("3 h ago");
    expect(relativeTime("2026-12-11T12:00:00Z", now)).toBe("1 day ago");
  });
});

describe("sizedImage", () => {
  it("asks a Shopify CDN for the size needed and keeps other parameters", () => {
    const url = "https://habitt.com/cdn/shop/files/a.jpg?v=1765260671";
    expect(sizedImage(url, 200)).toBe("https://habitt.com/cdn/shop/files/a.jpg?v=1765260671&width=200");
  });
  it("leaves any other store's URL alone", () => {
    expect(sizedImage("https://example.com/p/a.jpg", 200)).toBe("https://example.com/p/a.jpg");
    expect(sizedImage(null, 200)).toBeNull();
  });
});

describe("labToCss", () => {
  it("gives a measured colour back as the screen shows it", () => {
    expect(labToCss([0, 0, 0])).toBe("rgb(0 0 0)");
    expect(labToCss([100, 0, 0])).toBe("rgb(255 255 255)");
    expect(labToCss([32.8, 25.1, 18.1])).toBe("rgb(120 60 50)");
  });
});

describe("how long and how big, in words", () => {
  it.each([
    [0, "1 s"], [1.4, "1 s"], [89, "89 s"], [90, "2 min"], [600, "10 min"], [3569, "59 min"], [3600, "1 h 0 min"], [4200, "1 h 10 min"], [90000, "25 h 0 min"],
  ])("%s seconds are %s", (seconds, words) => {
    expect(duration(seconds)).toBe(words);
  });

  it.each([
    [188, "6′ 2″"], [30.48, "1′"], [29, "11″"], [182.88, "6′"], [0, "0″"],
  ])("%s cm are %s", (cm, words) => {
    expect(feet(cm)).toBe(words);
  });

  it("never says twelve inches", () => {
    for (let cm = 1; cm < 400; cm += 0.5) expect(feet(cm)).not.toContain("12″");
  });
});
