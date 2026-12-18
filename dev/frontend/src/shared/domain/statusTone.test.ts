import { describe, expect, it } from "vitest";
import { TONE_BG, TONE_COLOR, type StatusTone } from "./roleStatus";

const TONES: StatusTone[] = ["orange", "yellow", "red", "green", "gray"];

describe("status tone colors", () => {
  it("covers the five semantic tones", () => {
    expect(Object.keys(TONE_COLOR).sort()).toEqual([...TONES].sort());
    expect(Object.keys(TONE_BG).sort()).toEqual([...TONES].sort());
  });

  it("only references token variables, never raw colors", () => {
    for (const tone of TONES) {
      expect(TONE_COLOR[tone]).toMatch(/^var\(--tone-[a-z]+\)$/);
      expect(TONE_BG[tone]).toMatch(/^var\(--tone-[a-z]+-bg\)$/);
    }
  });
});
