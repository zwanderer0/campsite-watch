import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { DispersedPanel } from "./DispersedPanel";
import type { Dispersed } from "./api/client";

const data: Dispersed = {
  verified_on: "2026-08-02",
  fire_allowed_count: 2,
  disclaimer:
    "Planning aid only. A campfire permit never overrides a local order, and an existing fire ring does not prove a fire is legal today. Confirm your exact coordinates with the ranger district before lighting anything.",
  areas: [
    {
      key: "stanislaus-108",
      display_name: "Stanislaus NF — Hwy 108 (Niagara Creek, Eagle Meadow Rd 5N01)",
      agency: "Stanislaus National Forest, Summit Ranger District",
      drive_hours: 3.7,
      latitude: 38.24,
      longitude: -119.96,
      fire_status: "wood_fire_allowed_dispersed",
      fire_status_label: "Wood fire allowed (dispersed)",
      fire_status_detail:
        "No forest-wide campfire prohibition is currently in force. A California Campfire Permit is still required for a wood fire outside a developed campground, and the permit's clearance rules apply. ".repeat(
          2
        ),
      expected_lift: "N/A — currently the least restricted area",
      fire_order_url: "https://example.test/alerts",
      signed_order_url: "",
      district_phone: "209-965-3434",
      verified_on: "2026-08-02",
      top_sites: [
        {
          name: "Eagle Meadow Road 5N01",
          kind: "dispersed_clearing",
          why: "Level pullouts in lodgepole with existing rock rings.",
          car_ok: true,
        },
      ],
      reservable_facilities: [],
    },
    {
      key: "blm-central-coast",
      display_name: "Laguna Mountain, Upper Sweetwater, Condon Peak, Williams Hill",
      agency: "BLM Central Coast Field Office",
      drive_hours: 3,
      latitude: 36.36,
      longitude: -120.82,
      fire_status: "all_fires_prohibited",
      fire_status_label: "No fires at all",
      fire_status_detail:
        "Signed order CAC09000-26-05 prohibits building, maintaining, attending or using a campfire or open flame of any kind. There is NO exemption for agency fire rings or developed campgrounds.",
      expected_lift: "Typically mid-to-late November",
      fire_order_url: "https://example.test/blm",
      signed_order_url: "https://example.test/order.pdf",
      district_phone: "831-582-2200",
      verified_on: "2026-08-02",
      top_sites: [
        {
          name: "Upper Sweetwater Campground",
          kind: "developed_ring_campground",
          why: "Six widely separated sites tucked into oaks.",
          car_ok: true,
        },
      ],
      reservable_facilities: ["Chilkoot Campground"],
    },
  ],
};

describe("DispersedPanel markup", () => {
  const html = renderToStaticMarkup(
    createElement(DispersedPanel, {
      data,
      isLoading: false,
      isError: false,
      error: null,
      maxDriveHours: 4.5,
      onChangeMaxDriveHours: () => {},
    })
  );

  it("keeps the backend order and shows drive time, agency, and status chip", () => {
    expect(html.indexOf("Stanislaus NF")).toBeLessThan(html.indexOf("Laguna Mountain"));
    expect(html).toContain("3.7 h from Mountain View");
    expect(html).toContain("Summit Ranger District");
    expect(html).toContain("fire-chip fire-chip--allowed");
    expect(html).toContain("fire-chip fire-chip--prohibited");
    expect(html).toContain("Wood fire allowed (dispersed)");
  });

  it("offers no booking action and pairs each status with verification and a phone number", () => {
    expect(html).not.toMatch(/book/i);
    expect(html.match(/Verified 2026-08-02/g)?.length).toBe(3);
    expect(html).toContain('href="tel:2099653434"');
    expect(html).toContain('href="tel:8315822200"');
    expect(html).toContain("Official alerts");
    expect(html).toContain("Signed order PDF");
  });

  it("shows the lift estimate only on the restricted area", () => {
    expect(html).toContain("Typically mid-to-late November");
    expect(html).not.toContain("least restricted area");
    expect(html).toContain("Reservable nearby: Chilkoot Campground");
    expect(html).toContain("Read the full order summary");
    expect(html).toContain("Car OK");
    expect(html).toContain("Ring campground");
  });
});
