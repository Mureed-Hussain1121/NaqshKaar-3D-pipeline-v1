import { describe, expect, it } from "vitest";
import { editSize, greyToAlpha, toPicture } from "./mask";

describe("mask", () => {
  it("turns a grey mask into transparency", () => {
    const px = new Uint8ClampedArray([255, 255, 255, 255, 0, 0, 0, 255, 128, 128, 128, 255]);
    greyToAlpha(px);
    expect([px[3], px[7], px[11]]).toEqual([255, 0, 128]);
    expect(px[4]).toBe(255);
  });
  it("finds the pixel under the pointer when the picture is centred in a wider frame", () => {
    const at = toPicture({ x: 400, y: 100 }, { left: 0, top: 0, width: 800, height: 200 }, { width: 1000, height: 1000 });
    expect(at).toEqual({ x: 500, y: 500, scale: 0.2 });
    expect(toPicture({ x: 300, y: 0 }, { left: 0, top: 0, width: 800, height: 200 }, { width: 1000, height: 1000 }).x).toBe(0);
  });
  it("keeps the picture's shape and never enlarges it", () => {
    expect(editSize(3200, 2400)).toEqual({ width: 1600, height: 1200 });
    expect(editSize(900, 600)).toEqual({ width: 900, height: 600 });
  });
});
