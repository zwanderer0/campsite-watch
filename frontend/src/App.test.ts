import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ageSeconds,
  bestParkOpenLabel,
  bestSiteNextFreeLabel,
  bestSitesStatusLine,
  bestStayLabel,
  buildDateRail,
  compactPickOrder,
  deriveFallbackCommandCenter,
  mapFramePoint,
  openingToCommandOpening,
  ownerPickBadge,
  parkInventorySummary,
  parseVerificationDeepLink,
  stayCountLabel,
  visibleSites,
  SITE_PREVIEW_LIMIT,
  presentCampgroundMonitoring,
  presentOpeningFreshness,
  presentRecheckResult,
  presentVerificationFinish,
  presentVerificationFinishError,
  recheckTarget,
  resolveVerificationToken,
  stayEventLabel,
  stayMetaLine,
  systemLastActivityIso,
} from "./App";
import { api, type ActionNeeded, type Campground, type Health, type Opening } from "./api/client";
import { MODE_LABEL_KEYS } from "./lib/modes";

// Minimal pure test without DOM for smoke
describe("coverage mode labels", () => {
  it("includes manual captcha mode", () => {
    expect(MODE_LABEL_KEYS).toContain("manual_check_required");
  });
});

describe("truthful campground monitoring presentation", () => {
  const campground = {
    id: 1,
    external_id: "park-1",
    provider: "reserve_america",
    campground_name: "Anthony Chabot",
    park_name: "Anthony Chabot",
    enabled: true,
    coverage_mode: "official_alerts",
    coverage_notes: "",
    official_alert_supported: true,
    official_alert_configured: false,
    last_scan_at: "2026-07-28T03:10:00Z",
    last_scan_status: "ok",
    last_error: null,
    drive_minutes_from_94041: 55,
    booking_url: "https://example.test/book",
    connection_state: "manual",
    monitoring_state: "setup_required",
    monitoring_label: "Official alert setup required",
    monitoring_detail: "Set the alert on ReserveAmerica.",
    alert_setup_url: "https://example.test/alerts",
    can_alert_telegram: false,
  } satisfies Campground;

  it("does not turn a ReserveAmerica auth probe into Needs check", () => {
    const status = presentCampgroundMonitoring(campground, {
      ok: false,
      detail: "authenticated=False indicator=none",
    });

    expect(status.monitoringLabel).toBe("Official alert setup required");
    expect(status.nextAction).toBe("official_alert");
    expect(status.isLiveInventory).toBe(false);
    expect(JSON.stringify(status)).not.toMatch(/needs check|authenticated=false/i);
    expect(status.telegramDetail).toMatch(/external.+not forwarded to Telegram/i);
  });

  it("keeps the setup action until browser evidence verifies the alert", () => {
    const status = presentCampgroundMonitoring({
      ...campground,
      official_alert_configured: true,
      monitoring_state: "setup_required",
      monitoring_label: "ReserveAmerica alert not verified",
      monitoring_detail: "The account-page check did not find this park's alert.",
      official_alert_last_checked_at: "2026-07-28T03:15:00Z",
    });

    expect(status.nextAction).toBe("official_alert");
    expect(status.nextActionLabel).toBe("Check ReserveAmerica now");
    expect(status.accountLabel).toBe("Alert not verified");
  });

  it("removes the setup action only after backend browser verification", () => {
    const status = presentCampgroundMonitoring({
      ...campground,
      official_alert_configured: true,
      monitoring_state: "official_alert_verified",
      monitoring_label: "ReserveAmerica alert verified",
      monitoring_detail: "Watcher found the park alert on the account page.",
      official_alert_verified_at: "2026-07-28T03:16:00Z",
      official_alert_last_checked_at: "2026-07-28T03:16:00Z",
      official_alert_match_count: 1,
    });

    expect(status.monitoringLabel).toBe("ReserveAmerica alert verified");
    expect(status.monitoringDetail).toMatch(/watcher found/i);
    expect(status.nextAction).toBe("none");
    expect(status.nextActionLabel).toBe("Watcher verified");
    expect(status.accountLabel).toBe("Browser-verified");
  });

  it("shows ReserveAmerica as live when its inventory watcher is enabled", () => {
    const status = presentCampgroundMonitoring({
      ...campground,
      monitoring_state: "live_polling",
      monitoring_label: "Live inventory checks",
      monitoring_detail: "Matching openings can trigger Telegram.",
      connection_state: "up",
      can_alert_telegram: true,
      official_alert_verified_at: "2026-07-28T03:16:00Z",
    });

    expect(status.monitoringLabel).toBe("Live inventory checks");
    expect(status.nextAction).toBe("none");
    expect(status.accountLabel).toBe("Backup alert verified");
    expect(status.telegramDetail).toMatch(/alert Telegram/i);
    expect(status.isLiveInventory).toBe(true);
    expect(status.lastActivityDetail).toBe("Most recent live inventory scan");
  });

  it("uses the latest live scan for a live ReserveAmerica System row", () => {
    const liveCampground = {
      ...campground,
      monitoring_state: "live_polling",
      monitoring_label: "Live inventory checks",
      monitoring_detail: "Matching openings can trigger Telegram.",
      connection_state: "up",
      can_alert_telegram: true,
      last_scan_at: "2026-07-28T03:20:00Z",
      official_alert_verified_at: "2026-07-28T01:00:00Z",
      official_alert_last_checked_at: "2026-07-28T01:00:00Z",
    };
    const status = presentCampgroundMonitoring(liveCampground);

    expect(systemLastActivityIso(liveCampground, status)).toBe(
      "2026-07-28T03:20:00Z"
    );
  });

  it("keeps account verification time for non-live official-alert rows", () => {
    const externalCampground = {
      ...campground,
      official_alert_last_checked_at: "2026-07-28T01:00:00Z",
      last_scan_at: "2026-07-28T03:20:00Z",
    };
    const status = presentCampgroundMonitoring(externalCampground);

    expect(systemLastActivityIso(externalCampground, status)).toBe(
      "2026-07-28T01:00:00Z"
    );
  });

  it("never calls Memorial live even when its raw connection is up", () => {
    const status = presentCampgroundMonitoring({
      ...campground,
      id: 2,
      external_id: "memorial",
      provider: "san_mateo",
      campground_name: "Memorial Park",
      park_name: "Memorial Park",
      coverage_mode: "manual_check_required",
      official_alert_supported: false,
      connection_state: "up",
      monitoring_state: "human_assisted",
      monitoring_label: "Page reachable",
      monitoring_detail: "Raw connection says up.",
      alert_setup_url: null,
    });

    expect(status.monitoringLabel).toBe("Human-assisted only");
    expect(status.monitoringDetail).toMatch(/not monitored automatically/i);
    expect(status.nextAction).toBe("private_check");
    expect(status.nextActionLabel).toBe("Open availability search");
    expect(status.accountLabel).toBe("No account login");
    expect(status.isLiveInventory).toBe(false);
    expect(status.telegramDetail).toMatch(/no automatic inventory alerts/i);
  });

  it("shows the shared Santa Clara session as signed in without making it live", () => {
    const status = presentCampgroundMonitoring(
      {
        ...campground,
        id: 3,
        external_id: "uvas_canyon",
        provider: "santa_clara",
        campground_name: "Uvas Canyon",
        park_name: "Santa Clara County Parks",
        coverage_mode: "manual_check_required",
        official_alert_supported: false,
        connection_state: "manual",
        monitoring_state: "human_assisted",
        monitoring_label: "Human-assisted only",
        monitoring_detail: "Manual inventory only.",
        alert_setup_url: null,
      },
      {
        ok: true,
        detail: "authenticated=True indicator=santa_clara:account-page",
      }
    );

    expect(status.accountLabel).toBe("Signed in");
    expect(status.accountDetail).toMatch(/session is confirmed/i);
    expect(status.nextActionLabel).toBe("Open availability search");
    expect(status.telegramDetail).toMatch(/not a login warning/i);
    expect(status.isLiveInventory).toBe(false);
  });
});

describe("dashboard timestamps", () => {
  afterEach(() => vi.useRealTimers());

  it("treats offset-less API timestamps as UTC, not browser-local time", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-28T03:11:00Z"));
    expect(ageSeconds("2026-07-28T03:10:00")).toBe(60);
  });
});

describe("fast-action command center", () => {
  const opening: Opening = {
    id: 23,
    fingerprint: "portola-23-weekend",
    provider: "reserve_california",
    park_name: "Portola Redwoods",
    campground_name: "Portola Redwoods Campground",
    campsite_id: "23",
    campsite_name: "Site 23",
    start_date: "2026-09-18",
    end_date: "2026-09-20",
    nights: 2,
    price_total: null,
    site_attributes: { tent_suitable: true },
    booking_url: "https://example.test/site/23",
    rank_score: 82,
    rank_reason: "Saturday night · fire ring · under drive limit",
    event_type: "new_opening",
    first_seen_at: "2026-07-28T03:10:00Z",
    last_seen_at: "2026-07-28T03:10:20Z",
    alerted: false,
    dismissed: false,
    drive_minutes_from_94041: 45,
    has_fire_ring: true,
    access: "Drive-in",
    live_verified: true,
  };

  it("builds a Friday, Saturday, checkout date rail", () => {
    expect(buildDateRail("2026-09-18", "2026-09-20")).toEqual([
      { weekday: "Fri", monthDay: "SEP 18", status: "available" },
      { weekday: "Sat", monthDay: "SEP 19", status: "available" },
      { weekday: "Sun", monthDay: "SEP 20", status: "checkout" },
    ]);
  });

  it("normalizes a legacy opening into the urgent UI contract", () => {
    const result = openingToCommandOpening(opening);
    expect(result.match_level).toBe("Excellent");
    expect(result.tent_suitable).toBe(true);
    expect(result.fire_ring).toBe(true);
    expect(result.verification_overdue).toBe(false);
  });

  it("keeps Book now and does not claim rechecking for an old opening while idle", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-28T03:20:00Z"));
    const staleOpening = {
      ...openingToCommandOpening(opening),
      last_verified_at: "2026-07-28T03:10:00Z",
      verification_overdue: false,
    };

    const result = presentOpeningFreshness(
      staleOpening,
      false,
      "2026-07-28T03:25:00Z"
    );

    expect(result.stale).toBe(true);
    expect(result.title).toBe("LAST SEEN OPEN");
    expect(result.title).not.toMatch(/rechecking/i);
    expect(result.notice).toMatch(/Last verified 10m ago/i);
    expect(result.notice).toMatch(/Next automatic check in 5m/i);
    expect(result.notice).not.toMatch(/running now/i);
    expect(result.bookingLabel).toBe("Book now");
    vi.useRealTimers();
  });

  it("claims rechecking only while a scan is actually in progress", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-28T03:20:00Z"));
    const staleOpening = {
      ...openingToCommandOpening(opening),
      last_verified_at: "2026-07-28T03:10:00Z",
      verification_overdue: true,
    };

    const result = presentOpeningFreshness(
      staleOpening,
      true,
      "2026-07-28T03:25:00Z"
    );

    expect(result.title).toBe("LAST SEEN OPEN — RECHECKING");
    expect(result.notice).toMatch(/scan is running now/i);
    expect(result.bookingLabel).toBe("Book now");
    vi.useRealTimers();
  });

  it("falls back to existing endpoints and prioritizes a human action", () => {
    const health = {
      status: "ok",
      db_ok: true,
      last_scan_at: "2026-07-28T03:10:00Z",
      inventory_last_verified_at: "2026-07-28T03:10:00Z",
      app: "watcher",
      timezone: "America/Los_Angeles",
      origin: "Mountain View",
      owner_email: "owner@example.test",
      openings_available: 1,
      alerts_total: 0,
    } satisfies Health;
    const action: ActionNeeded = {
      campground_name: "Memorial Park",
      park_name: "Memorial Park",
      provider: "san_mateo",
      action_needed: "solve_captcha",
      connection_state: "manual",
      last_error: "Human verification required",
      solve_url: "https://example.test/verify",
      recovery_url: null,
      booking_url: "https://example.test/book",
      label: "Complete CAPTCHA",
    };
    const center = deriveFallbackCommandCenter(
      health,
      {
        mode: "permitted_polling",
        ready: true,
        scan_in_progress: false,
        blockers: [],
        warnings: [],
        loop: {
          routine_scan_interval_seconds: 900,
          active_opening_freshness_seconds: 180,
          providers: ["reserve_california"],
          when_polling_disabled: "saved only",
        },
      },
      [action],
      [opening]
    );

    expect(center.watcher.state).toBe("action_needed");
    expect(center.human_action?.kind).toBe("solve_captcha");
    expect(center.actions).toHaveLength(1);
    expect(center.action_count).toBe(1);
    expect(center.primary_opening?.campsite_name).toBe("Site 23");
  });
});

describe("private verification handoff", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("parses a Telegram verification deep link only when both values exist", () => {
    expect(
      parseVerificationDeepLink("?verify_action=action-23&token=signed.token&source=telegram")
    ).toEqual({ actionId: "action-23", token: "signed.token" });
    expect(parseVerificationDeepLink("?verify_action=action-23")).toBeNull();
    expect(parseVerificationDeepLink("?token=signed.token")).toBeNull();
  });

  it("accepts a direct action token or extracts one from the returned browser URL", () => {
    expect(resolveVerificationToken({ action_token: "direct-token" })).toBe("direct-token");
    expect(
      resolveVerificationToken({
        browser_url: "https://watcher.test/?verify_action=abc&token=url-token",
      })
    ).toBe("url-token");
  });

  it("maps a displayed frame click to the fixed 1280 by 900 browser", () => {
    const rect = { left: 10, top: 20, width: 640, height: 450 };
    expect(mapFramePoint(330, 245, rect)).toEqual({ x: 640, y: 450 });
    expect(mapFramePoint(-100, 9999, rect)).toEqual({ x: 0, y: 899 });
  });

  it("closes a finished browser even when independent verification is still blocked", () => {
    const presentation = presentVerificationFinish({
      verified: false,
      status: "awaiting_verification",
      note: "Action Needed remains until a fresh check succeeds.",
    });

    expect(presentation.verified).toBe(false);
    expect(presentation.closeBrowser).toBe(true);
    expect(presentation.message).toMatch(/Action Needed remains/i);
  });

  it("closes a stale browser panel and tells the owner to reopen it", () => {
    const presentation = presentVerificationFinishError(
      new Error("API 409: verification browser session is not running")
    );

    expect(presentation.closeBrowser).toBe(true);
    expect(presentation.message).toMatch(/already closed/i);
    expect(presentation.message).toMatch(/Reopen/i);
  });

  it("also closes a provider page that ended during frame polling", () => {
    const presentation = presentVerificationFinishError(
      new Error("API 409: the private browser page ended; reopen it to continue")
    );

    expect(presentation.closeBrowser).toBe(true);
    expect(presentation.resetToken).toBe(false);
    expect(presentation.message).toMatch(/Reopen/i);
  });

  it("preserves the browser but resets an expired action token", () => {
    const presentation = presentVerificationFinishError(
      new Error('401: {"detail":"token expired"}')
    );

    expect(presentation.closeBrowser).toBe(true);
    expect(presentation.resetToken).toBe(true);
    expect(presentation.message).toMatch(/browser is still open/i);
    expect(presentation.message).toMatch(/fresh link/i);
  });

  it("sends secure-browser clicks as token-authenticated JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ running: true }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.sendVerificationBrowserInput("action-23", "private-token", {
      kind: "click",
      x: 640,
      y: 450,
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = new Headers(init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-Action-Token")).toBe("private-token");
    expect(JSON.parse(String(init.body))).toEqual({
      kind: "click",
      x: 640,
      y: 450,
    });
  });

  it("uses token-scoped native Chrome start and finish endpoints", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ opened: true, verified: false }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.startNativeVerificationBrowser("action-23", "private-token");
    await api.finishNativeVerificationBrowser("action-23", "private-token");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/human-actions/action-23/native-browser/start",
      expect.objectContaining({ method: "POST" })
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/human-actions/action-23/native-browser/finish",
      expect.objectContaining({ method: "POST" })
    );
    for (const [, init] of fetchMock.mock.calls as [string, RequestInit][]) {
      expect(new Headers(init.headers).get("X-Action-Token")).toBe(
        "private-token"
      );
    }
  });
});

describe("owner site pick badges", () => {
  it("marks the owner's first choice apart from the rest of the order", () => {
    expect(ownerPickBadge(1, false)).toEqual({ label: "⭐ #1 pick", tone: "top" });
    expect(ownerPickBadge(4, false)).toEqual({ label: "#4 pick", tone: "pick" });
  });

  it("warns on avoided sites and stays silent on unranked ones", () => {
    expect(ownerPickBadge(null, true)).toEqual({ label: "⚠ avoid", tone: "avoid" });
    expect(ownerPickBadge(2, true)).toEqual({ label: "⚠ avoid", tone: "avoid" });
    expect(ownerPickBadge(null, false)).toBeNull();
    expect(ownerPickBadge(undefined, undefined)).toBeNull();
  });
});

describe("per-campground grouping on a phone", () => {
  const site = (name: string, stays: number) => ({
    campsite_name: name,
    stays: Array.from({ length: stays }, (_, index) => ({ index })),
  });

  it("previews only the owner's first sites until the rest are asked for", () => {
    const sites = [site("1", 2), site("4", 1), site("5", 3), site("12", 1), site("18", 1)];

    expect(visibleSites(sites, false)).toHaveLength(SITE_PREVIEW_LIMIT);
    expect(visibleSites(sites, false).map((entry) => entry.campsite_name)).toEqual([
      "1",
      "4",
      "5",
    ]);
    expect(visibleSites(sites, true)).toHaveLength(5);
  });

  it("never hides sites when a park has no more than the preview limit", () => {
    const sites = [site("1", 1), site("4", 1)];
    expect(visibleSites(sites, false)).toEqual(sites);
    expect(visibleSites([], false)).toEqual([]);
  });

  it("counts sites and stays for the collapsed campground header", () => {
    expect(parkInventorySummary({ sites: [site("1", 2), site("4", 3)], site_count: 2 })).toEqual({
      siteCount: 2,
      stayCount: 5,
      label: "2 sites · 5 stays",
    });
    expect(parkInventorySummary({ sites: [site("1", 1)], site_count: 1 }).label).toBe(
      "1 site · 1 stay"
    );
    expect(parkInventorySummary({ sites: [], site_count: 0 }).label).toBe("No availability");
  });

  it("labels a site's stay count without a bare number", () => {
    expect(stayCountLabel(1)).toBe("1 stay");
    expect(stayCountLabel(7)).toBe("7 stays");
    expect(stayCountLabel(0)).toBe("no stays");
  });

  it("shortens a long pick order for a phone-width header", () => {
    expect(compactPickOrder({ pick_order: ["1", "4", "5"], avoid: [], summary: "" })).toBe(
      "1 → 4 → 5"
    );
    expect(
      compactPickOrder({
        pick_order: ["1", "4", "5", "7", "12", "18"],
        avoid: [],
        summary: "",
      })
    ).toBe("1 → 4 → 5 → 7 +2 more");
    expect(compactPickOrder({ pick_order: [], avoid: ["9"], summary: "" })).toBeNull();
    expect(compactPickOrder(null)).toBeNull();
  });
});

describe("stay row wording", () => {
  it("says what happened in plain words instead of the raw event name", () => {
    expect(stayEventLabel("new_opening")).toBe("New opening");
    expect(stayEventLabel("unavailable_to_available")).toBe("Just freed up");
  });

  it("drops internal event names rather than showing jargon", () => {
    expect(stayEventLabel("multi_night_formed")).toBeNull();
    expect(stayEventLabel("")).toBeNull();
    expect(stayEventLabel(undefined)).toBeNull();
  });

  it("joins the meta line without a dangling separator", () => {
    expect(stayMetaLine(["Fr 8/21", "Sa 8/22"], "unavailable_to_available")).toBe(
      "Fr 8/21 · Sa 8/22 · Just freed up"
    );
    expect(stayMetaLine(["Fr 8/21", "Sa 8/22"], "better_ranked")).toBe(
      "Fr 8/21 · Sa 8/22"
    );
    expect(stayMetaLine([], "better_ranked")).toBe("");
  });
});

describe("ReserveAmerica alert verification", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks the backend to verify alerts from the provider account page", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, verified: 1 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.verifyReserveAmericaAlerts();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/official-alerts/reserve-america/verify",
      expect.objectContaining({ method: "POST" })
    );
  });
});

describe("best sites summary wording", () => {
  it("answers how many favourites are bookable in one line", () => {
    expect(bestSitesStatusLine(7, 120)).toBe("7 of 120 favourite sites open right now");
    expect(bestSitesStatusLine(0, 120)).toBe(
      "None of your 120 favourite sites are open right now"
    );
    expect(bestSitesStatusLine(0, 0)).toBe("No sites have been ranked yet");
  });

  it("counts a single park's open favourites without a bare number", () => {
    expect(bestParkOpenLabel(2, 5)).toBe("2 of 5 favourites open");
    expect(bestParkOpenLabel(0, 1)).toBe("0 of 1 favourite open");
    expect(bestParkOpenLabel(0, 0)).toBe("No ranked sites");
  });

  it("says when a closed favourite frees up, or admits it never does", () => {
    expect(bestSiteNextFreeLabel({ night: "2026-08-23", weekday: "Sun" })).toBe(
      "next free Sun 08-23"
    );
    expect(bestSiteNextFreeLabel(null)).toBe("no availability");
  });

  it("reads a stay as weekday-anchored dates, not raw ISO strings", () => {
    expect(
      bestStayLabel({ start_date: "2026-08-07", end_date: "2026-08-09", nights: 2 })
    ).toBe("Fri Aug 7 → Sun Aug 9 · 2 nights");
    expect(
      bestStayLabel({ start_date: "2026-08-07", end_date: "2026-08-08", nights: 1 })
    ).toBe("Fri Aug 7 → Sat Aug 8 · 1 night");
    expect(
      bestStayLabel({ start_date: "not-a-date", end_date: "2026-08-09", nights: 2 })
    ).toBe("not-a-date → 2026-08-09 · 2 nights");
  });
});

describe("live re-check before booking", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("confirms an open stay and keeps its Book link live", () => {
    const presentation = presentRecheckResult({
      checked: true,
      still_available: true,
      checked_at: "2026-08-02T21:30:00Z",
      booking_url: "https://example.test/fresh",
      detail: "Still available at the provider just now.",
    });

    expect(presentation.tone).toBe("confirmed");
    expect(presentation.message).toBe("Confirmed open just now");
    expect(presentation.stale).toBe(false);
    expect(presentation.bookingUrl).toBe("https://example.test/fresh");
  });

  it("marks a taken stay stale so the owner cannot tap a dead booking", () => {
    const presentation = presentRecheckResult({
      checked: true,
      still_available: false,
      detail: "The provider no longer shows this site open for these dates.",
    });

    expect(presentation.tone).toBe("gone");
    expect(presentation.message).toBe("Gone — no longer available");
    expect(presentation.stale).toBe(true);
  });

  it("never claims a site is gone when the scan could not run", () => {
    const presentation = presentRecheckResult({
      checked: false,
      reason: "a scan is already running; try again shortly",
    });

    expect(presentation.tone).toBe("unknown");
    expect(presentation.message).toMatch(/already running/i);
    expect(presentation.stale).toBe(false);
    expect(presentation.message).not.toMatch(/gone/i);
  });

  it("builds a re-check body from the provider's own site id", () => {
    expect(
      recheckTarget(
        "recreation_gov",
        "10067346",
        { campsite_id: "10067349", campsite_name: "Site 3" },
        { start_date: "2026-08-07", end_date: "2026-08-09" }
      )
    ).toEqual({
      provider: "recreation_gov",
      campground_external_id: "10067346",
      campsite_id: "10067349",
      campsite_name: "Site 3",
      start_date: "2026-08-07",
      end_date: "2026-08-09",
    });
  });

  it("refuses to build a request when the provider's site id is unknown", () => {
    const stay = { start_date: "2026-08-07", end_date: "2026-08-09" };
    expect(recheckTarget("recreation_gov", "10067346", null, stay)).toBeNull();
    expect(
      recheckTarget("recreation_gov", "10067346", { campsite_id: "", campsite_name: "" }, stay)
    ).toBeNull();
    expect(
      recheckTarget("recreation_gov", "", { campsite_id: "10067349", campsite_name: "Site 3" }, stay)
    ).toBeNull();
  });

  it("posts the re-check to the scoped-scan endpoint as JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ checked: true, still_available: true }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.recheckOpening({
      provider: "recreation_gov",
      campground_external_id: "10067346",
      campsite_id: "10067349",
      campsite_name: "Site 3",
      start_date: "2026-08-07",
      end_date: "2026-08-09",
    });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/openings/recheck");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toMatchObject({ campsite_id: "10067349" });
  });
});

describe("earliest availability fallback", () => {
  it("tells the owner when a park is next free even with no weekend match", () => {
    expect(
      parkInventorySummary({
        sites: [],
        next_available: { night: "2026-08-23", weekday: "Sun" },
      }).label
    ).toBe("No weekend match · next free Sun 08-23");
  });

  it("says no availability when the park has nothing at all", () => {
    expect(parkInventorySummary({ sites: [] }).label).toBe("No availability");
  });
});
