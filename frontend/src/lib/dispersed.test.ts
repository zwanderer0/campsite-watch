import { describe, expect, it } from "vitest";
import {
  dispersedHeadline,
  dispersedSiteKindLabel,
  driveTimeLabel,
  fireStatusTone,
  isLongFireDetail,
  showsExpectedLift,
  telHref,
} from "./dispersed";

describe("fireStatusTone", () => {
  it("maps every backend status to its own colour family", () => {
    expect(fireStatusTone("wood_fire_allowed_dispersed")).toBe("allowed");
    expect(fireStatusTone("conditional")).toBe("conditional");
    expect(fireStatusTone("ring_only_developed_sites")).toBe("ring");
    expect(fireStatusTone("all_fires_prohibited")).toBe("prohibited");
    expect(fireStatusTone("unknown")).toBe("unknown");
  });

  it("treats an unrecognised status as unknown rather than permitted", () => {
    expect(fireStatusTone("")).toBe("unknown");
    expect(fireStatusTone("wood_fire_allowed")).toBe("unknown");
  });
});

describe("dispersedSiteKindLabel", () => {
  it("uses the short badge wording for known kinds", () => {
    expect(dispersedSiteKindLabel("developed_ring_campground")).toBe("Ring campground");
    expect(dispersedSiteKindLabel("primitive_campground")).toBe("Primitive");
    expect(dispersedSiteKindLabel("dispersed_clearing")).toBe("Dispersed clearing");
  });

  it("falls back to readable words for a kind it has never seen", () => {
    expect(dispersedSiteKindLabel("walk_in_flat")).toBe("Walk in flat");
    expect(dispersedSiteKindLabel("")).toBe("Site");
  });
});

describe("driveTimeLabel", () => {
  it("names the origin so the number is never ambiguous", () => {
    expect(driveTimeLabel(3.7)).toBe("3.7 h from Mountain View");
    expect(driveTimeLabel(3)).toBe("3 h from Mountain View");
    expect(driveTimeLabel(4.46)).toBe("4.5 h from Mountain View");
  });

  it("does not invent a drive time", () => {
    expect(driveTimeLabel(0)).toBe("Drive time unknown");
    expect(driveTimeLabel(Number.NaN)).toBe("Drive time unknown");
  });
});

describe("dispersedHeadline", () => {
  it("leads with how many areas permit a wood fire", () => {
    expect(dispersedHeadline(2, 4, 4.5)).toBe(
      "4 areas within 4.5 h · 2 currently permit a wood fire"
    );
    expect(dispersedHeadline(1, 3, 4)).toBe(
      "3 areas within 4 h · 1 currently permits a wood fire"
    );
  });

  it("says so plainly when nothing in range permits a fire", () => {
    expect(dispersedHeadline(0, 4, 3)).toBe(
      "4 areas within 3 h · none currently permit a wood fire"
    );
  });

  it("handles an empty radius", () => {
    expect(dispersedHeadline(0, 0, 3)).toBe("No researched areas within 3 h");
  });

  it("never phrases the status as permission for the reader", () => {
    for (const line of [
      dispersedHeadline(2, 4, 4.5),
      dispersedHeadline(0, 4, 3),
      dispersedHeadline(0, 0, 3),
    ]) {
      expect(line).not.toMatch(/you can|allowed to|go ahead|safe to/i);
    }
  });
});

describe("showsExpectedLift", () => {
  it("shows the lift estimate only where an order is actually restricting fires", () => {
    expect(showsExpectedLift("all_fires_prohibited", "Typically mid-to-late November")).toBe(
      true
    );
    expect(showsExpectedLift("ring_only_developed_sites", "With the first autumn rains")).toBe(
      true
    );
  });

  it("hides it where a wood fire is already permitted", () => {
    expect(
      showsExpectedLift("wood_fire_allowed_dispersed", "N/A — currently the least restricted area")
    ).toBe(false);
    expect(showsExpectedLift("conditional", "N/A — no active forest-wide order found")).toBe(
      false
    );
  });

  it("hides placeholder and empty text", () => {
    expect(showsExpectedLift("all_fires_prohibited", "N/A — nothing in force")).toBe(false);
    expect(showsExpectedLift("all_fires_prohibited", "   ")).toBe(false);
    expect(showsExpectedLift("all_fires_prohibited", undefined)).toBe(false);
  });
});

describe("isLongFireDetail", () => {
  it("asks for a read-more toggle only on paragraphs that need one", () => {
    expect(isLongFireDetail("Wood fires are permitted in dispersed sites.")).toBe(false);
    expect(isLongFireDetail("x".repeat(221))).toBe(true);
    expect(isLongFireDetail(undefined)).toBe(false);
  });
});

describe("telHref", () => {
  it("dials the district office", () => {
    expect(telHref("209-965-3434")).toBe("tel:2099653434");
    expect(telHref("+1 (831) 582-2200")).toBe("tel:+18315822200");
  });

  it("returns null rather than a broken link", () => {
    expect(telHref("")).toBeNull();
    expect(telHref("call us")).toBeNull();
    expect(telHref("911")).toBeNull();
  });
});
