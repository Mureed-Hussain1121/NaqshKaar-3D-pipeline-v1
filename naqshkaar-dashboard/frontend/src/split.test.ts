import { describe, expect, it } from "vitest";

import { gridNames, moved, tidy } from "./split";

describe("the cuts of a set", () => {
  it("a cut never passes its neighbour", () => {
    expect(moved([0.2, 0.8], 0, 0.95)[0]).toBeCloseTo(0.788);
    expect(moved([0.2, 0.8], 1, 0.05)[1]).toBeCloseTo(0.212);
    expect(moved([0.2], 0, 0.6)).toEqual([0.6]);
  });
  it("puts them in order and drops one that lies on another", () => {
    expect(tidy([0.8, 0.2, 0.201])).toEqual([0.2, 0.8]);
  });
  it("keeps the names when a cut is added or taken away", () => {
    expect(gridNames([["table", "bed", "table"]], 2, 1)).toEqual([["table", "bed", "table"], ["table", "bed", "table"]]);
    expect(gridNames([["table", "bed", "table"]], 1, 0)).toEqual([["table", "bed"]]);
    expect(gridNames([], 1, 0)).toEqual([[null, null]]);
  });
});
