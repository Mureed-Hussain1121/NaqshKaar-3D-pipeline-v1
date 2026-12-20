import { describe, expect, it } from "vitest";
import { actionFor, type KeyState } from "./reviewKeys";

const idle: KeyState = { choosingReason: false, comparing: false, needsStretchLook: false, busy: false };

describe("actionFor", () => {
  it("approves with one key, whatever the keyboard's case", () => {
    expect(actionFor("a", idle)).toEqual({ do: "approve" });
    expect(actionFor("A", idle)).toEqual({ do: "approve" });
  });
  it("shows the model from the photo's angle", () => {
    expect(actionFor("v", idle)).toEqual({ do: "photoAngle" });
  });
  it("confirms the front with its own key, not with the one that approves", () => {
    expect(actionFor("f", idle)).toEqual({ do: "front" });
    expect(actionFor("f", { ...idle, choosingReason: true })).toBeNull();
  });
  it("never approves a stretched model before both shapes were shown", () => {
    const stretched = { ...idle, needsStretchLook: true };
    expect(actionFor("a", stretched)).toEqual({ do: "compare" });
    expect(actionFor("Enter", stretched)).toBeNull();
    expect(actionFor("Enter", { ...stretched, comparing: true })).toEqual({ do: "confirmStretch" });
  });
  it("takes a reason only while the reasons are shown", () => {
    expect(actionFor("3", idle)).toBeNull();
    expect(actionFor("3", { ...idle, choosingReason: true })).toEqual({ do: "reason", index: 2 });
    expect(actionFor("a", { ...idle, choosingReason: true })).toBeNull();
  });
  it("leaves typing and the browser's own shortcuts alone", () => {
    expect(actionFor("a", { ...idle, busy: true })).toBeNull();
    expect(actionFor("r", idle, true)).toBeNull(); // Ctrl+R reloads, it does not reject
  });
});
