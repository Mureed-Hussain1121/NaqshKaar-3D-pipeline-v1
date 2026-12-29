import { describe, expect, it } from "vitest";
import { changesOf, EMPTY, keepTyped, type Draft } from "./ProductForm";

const before: Draft = {
  ...EMPTY, title: "Oak bed", retailer: "habitt", category: "bed", price: "120000", price_date: "2026-12-01", width: "188", depth: "213", height: "110",
  components: [{ name: "Bed", category: "bed", quantity: 1, width: "188", depth: "213", height: "110" }] as unknown as Draft["components"],
};
const now = (over: Partial<Draft>): Draft => ({ ...before, ...over });

describe("what the server is asked to change", () => {
  it("is nothing when nothing changed, also after typing and going back", () => {
    expect(changesOf(before, now({}), false)).toEqual({});
    expect(changesOf(before, { ...before, components: structuredClone(before.components) }, true)).toEqual({});
  });
  it("is only the field that differs, also when it was emptied", () => {
    expect(changesOf(before, now({ title: "Oak bed, king" }), false)).toEqual({ title: "Oak bed, king" });
    expect(changesOf(now({ color: "Brown" }), now({ color: "" }), false)).toEqual({ color: "" });
    expect(changesOf(before, now({ in_stock: false }), false)).toEqual({ in_stock: false });
    expect(changesOf(before, now({ category: null }), false)).toEqual({ category: null });
  });
  it("sends a price with its day, whichever of the two changed", () => {
    const both = { price: "120000", price_date: "2026-12-29" };
    expect(changesOf(before, now({ price_date: "2026-12-29" }), false)).toEqual(both);
    expect(changesOf(before, now({ price: "99000" }), false)).toEqual({ price: "99000", price_date: "2026-12-01" });
  });
  it("sends a size whole, never one side alone", () => {
    expect(changesOf(before, now({ height: "3 ft 6 in" }), false)).toEqual({ size: { width: "188", depth: "213", height: "3 ft 6 in" } });
  });
  it("changes the shop only of a product added by hand", () => {
    expect(changesOf(before, now({ retailer: "own" }), false)).toEqual({});
    expect(changesOf(before, now({ retailer: "own" }), true)).toEqual({ retailer: "own" });
  });
  it("sends all pieces when one of them changed", () => {
    const pieces = structuredClone(before.components);
    pieces[0].quantity = 2;
    expect(changesOf(before, now({ components: pieces }), false)).toEqual({ components: pieces });
  });
});

describe("somebody else changed the product meanwhile", () => {
  const fresh = now({ color: "Oak", price: "99000" });
  it("keeps what was typed and takes everything else over", () => {
    expect(keepTyped(before, now({ description: "Mine", title: "Mine too" }), fresh)).toEqual({ ...fresh, description: "Mine", title: "Mine too" });
  });
  it("keeps the typed value of a field both changed", () => {
    expect(keepTyped(before, now({ price: "80000" }), fresh).price).toBe("80000");
  });
  it("is simply the new product when nothing was typed", () => {
    expect(keepTyped(before, now({}), fresh)).toEqual(fresh);
  });
});
