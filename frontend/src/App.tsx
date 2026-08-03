import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from "react";
import {
  api,
  type ActionNeeded,
  type AlertRow,
  type BestSite,
  type BestSitePark,
  type Campground,
  type CommandCenter,
  type CommandCenterOpening,
  type CommandCenterWatcher,
  type CommandHumanAction,
  type Health,
  type HumanActionStartResult,
  type Opening,
  type OpeningRecheck,
  type OpeningRecheckBody,
  type OwnerPicks,
  type ParkInventory,
  type Preferences,
  type ReleaseCandidate,
  type VerificationBrowserFinish,
  type VerificationBrowserInput,
} from "./api/client";
import { DispersedPanel } from "./DispersedPanel";

type AppTab = "now" | "best" | "browse" | "dispersed" | "system";
type BrowseMode = "parks" | "soonest" | "ranked";

type AutomationStatus = {
  mode: string;
  ready: boolean;
  scan_in_progress: boolean;
  blockers: string[];
  warnings: string[];
  loop: {
    routine_scan_interval_seconds: number;
    active_opening_freshness_seconds: number;
    providers: string[];
    when_polling_disabled: string;
  };
};

type Activity = {
  scan_in_progress: boolean;
  current_park: string | null;
  current_index: number;
  current_total: number;
  active_parks?: string[];
  last_heartbeat_at?: string | null;
  last_scan_finished_at: string | null;
  last_scan_status: string | null;
  mode?: string | null;
  lines: Array<{ ts: string; level: string; message: string; park?: string }>;
};

type DateRailItem = {
  weekday: string;
  monthDay: string;
  status: "available" | "checkout";
};

export type VerificationDeepLink = {
  actionId: string;
  token: string;
};

function useSelectedPark(names: string[], preferred?: string) {
  const key = "cw_selected_park_v2";
  const [selected, setSelected] = useState<string>(() => {
    try {
      return localStorage.getItem(key) || "";
    } catch {
      return "";
    }
  });

  useEffect(() => {
    if (!names.length) return;
    if (selected && names.includes(selected)) return;
    const next = preferred && names.includes(preferred) ? preferred : names[0];
    setSelected(next);
    try {
      localStorage.setItem(key, next);
    } catch {
      // Storage is optional; selection still works for this session.
    }
  }, [names, selected, preferred]);

  const choose = (name: string) => {
    setSelected(name);
    try {
      localStorage.setItem(key, name);
    } catch {
      // Storage is optional; selection still works for this session.
    }
  };

  return [selected, choose] as const;
}

/** Phone-width layout switch; matches the 720px breakpoint in index.css. */
function useNarrowViewport(query = "(max-width: 720px)") {
  const [narrow, setNarrow] = useState(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const list = window.matchMedia(query);
    setNarrow(list.matches);
    const onChange = (event: MediaQueryListEvent) => setNarrow(event.matches);
    list.addEventListener("change", onChange);
    return () => list.removeEventListener("change", onChange);
  }, [query]);

  return narrow;
}

export function ageSeconds(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(iso) ? iso : `${iso}Z`;
  const timestamp = Date.parse(normalized);
  if (Number.isNaN(timestamp)) return null;
  return Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
}

export type OpeningFreshnessPresentation = {
  stale: boolean;
  title: string;
  notice: string | null;
  bookingLabel: string;
};

export function presentOpeningFreshness(
  opening: CommandCenterOpening,
  scanInProgress: boolean,
  nextCheckAt: string | null
): OpeningFreshnessPresentation {
  const verifiedAge = ageSeconds(opening.last_verified_at);
  const stale =
    opening.verification_overdue ||
    (verifiedAge != null && verifiedAge > 5 * 60);

  if (!stale) {
    return {
      stale: false,
      title: "SITE OPEN",
      notice: null,
      bookingLabel: "Book now",
    };
  }

  const verifiedCopy = `Last verified ${relativeAge(opening.last_verified_at)}.`;
  if (scanInProgress) {
    return {
      stale: true,
      title: "LAST SEEN OPEN — RECHECKING",
      notice: `${verifiedCopy} A live inventory scan is running now. The official booking page remains available.`,
      bookingLabel: "Book now",
    };
  }

  let nextCheckCopy = "The next check time is pending.";
  if (nextCheckAt) {
    const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(nextCheckAt)
      ? nextCheckAt
      : `${nextCheckAt}Z`;
    const nextCheckTime = Date.parse(normalized);
    if (!Number.isNaN(nextCheckTime)) {
      nextCheckCopy =
        nextCheckTime > Date.now()
          ? `Next automatic check in ${futureDistance(nextCheckAt, Date.now())}.`
          : "The next check is due; no scan is currently running.";
    }
  }
  return {
    stale: true,
    title: "LAST SEEN OPEN",
    notice: `${verifiedCopy} ${nextCheckCopy} Use Book now to check the official page immediately.`,
    bookingLabel: "Book now",
  };
}

export type OwnerPickBadge = {
  label: string;
  tone: "top" | "pick" | "avoid";
};

/** The owner's hand ranking for one site, or null when they never judged it. */
export function ownerPickBadge(
  rank: number | null | undefined,
  avoid: boolean | null | undefined
): OwnerPickBadge | null {
  if (avoid) return { label: "⚠ avoid", tone: "avoid" };
  if (rank == null || !Number.isFinite(rank) || rank < 1) return null;
  if (rank === 1) return { label: "⭐ #1 pick", tone: "top" };
  return { label: `#${rank} pick`, tone: "pick" };
}

/** Sites shown before the owner asks for the rest of a campground's list. */
export const SITE_PREVIEW_LIMIT = 3;

/**
 * The slice of a park's sites to render. The backend already sorts ranked picks
 * first, so the preview is the owner's own top choices.
 */
export function visibleSites<T>(
  sites: T[],
  expanded: boolean,
  limit: number = SITE_PREVIEW_LIMIT
): T[] {
  if (expanded || limit < 0) return sites;
  return sites.slice(0, limit);
}

export type ParkInventorySummary = {
  siteCount: number;
  stayCount: number;
  label: string;
};

/** One-line campground count for a collapsed park header. */
export function parkInventorySummary(park: {
  sites?: Array<{ stays?: unknown[] }>;
  site_count?: number;
  next_available?: { night: string; weekday: string } | null;
}): ParkInventorySummary {
  const sites = park.sites || [];
  const siteCount = sites.length || park.site_count || 0;
  const stayCount = sites.reduce((total, site) => total + (site.stays?.length || 0), 0);
  if (siteCount === 0) {
    // No weekend-shaped match, but say when the park is next free at all so
    // an empty row is never mysterious.
    const next = park.next_available;
    return {
      siteCount: 0,
      stayCount: 0,
      label: next
        ? `No weekend match · next free ${next.weekday} ${next.night.slice(5)}`
        : "No availability",
    };
  }
  const sitePart = `${siteCount} site${siteCount === 1 ? "" : "s"}`;
  if (stayCount === 0) return { siteCount, stayCount, label: sitePart };
  return {
    siteCount,
    stayCount,
    label: `${sitePart} · ${stayCount} stay${stayCount === 1 ? "" : "s"}`,
  };
}

export function stayCountLabel(count: number): string {
  if (count <= 0) return "no stays";
  return `${count} stay${count === 1 ? "" : "s"}`;
}

/** Pick order squeezed into a phone-width strip, e.g. "1 → 4 → 5 +2 more". */
export function compactPickOrder(
  picks: OwnerPicks | null | undefined,
  max = 4
): string | null {
  const order = (picks?.pick_order || []).filter(Boolean);
  if (!order.length) return null;
  if (order.length <= max) return order.join(" → ");
  return `${order.slice(0, max).join(" → ")} +${order.length - max} more`;
}

/** The one line at the top of Best Sites: how many favourites are bookable. */
export function bestSitesStatusLine(available: number, total: number): string {
  if (total <= 0) return "No sites have been ranked yet";
  if (available <= 0) return `None of your ${total} favourite sites are open right now`;
  return `${available} of ${total} favourite site${total === 1 ? "" : "s"} open right now`;
}

/** Compact per-park count for a Best Sites header, e.g. "2 of 5 favourites open". */
export function bestParkOpenLabel(available: number, total: number): string {
  if (total <= 0) return "No ranked sites";
  return `${available} of ${total} favourite${total === 1 ? "" : "s"} open`;
}

/** What a favourite says when it is not bookable, e.g. "next free Sun 08-23". */
export function bestSiteNextFreeLabel(
  next: { night: string; weekday: string } | null | undefined
): string {
  if (!next) return "no availability";
  return `next free ${next.weekday} ${next.night.slice(5)}`;
}

function shortStayDay(isoDate: string): string | null {
  const date = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(date.getTime())) return null;
  return date
    .toLocaleDateString("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
      timeZone: "UTC",
    })
    .replace(",", "");
}

/** Phone-width stay line, e.g. "Fri Aug 7 → Sun Aug 9 · 2 nights". */
export function bestStayLabel(stay: {
  start_date: string;
  end_date: string;
  nights: number;
}): string {
  const nights = `${stay.nights} night${stay.nights === 1 ? "" : "s"}`;
  const start = shortStayDay(stay.start_date);
  const end = shortStayDay(stay.end_date);
  if (!start || !end) return `${stay.start_date} → ${stay.end_date} · ${nights}`;
  return `${start} → ${end} · ${nights}`;
}

export type RecheckPresentation = {
  tone: "confirmed" | "gone" | "unknown";
  message: string;
  /** True when the owner must not tap through to this stay's booking page. */
  stale: boolean;
  /** A fresher provider link, when the re-check returned one. */
  bookingUrl: string | null;
};

/** How a live re-check reads to the owner standing over the Book button. */
export function presentRecheckResult(result: OpeningRecheck): RecheckPresentation {
  const bookingUrl = result.booking_url?.trim() || null;
  if (result.checked && result.still_available === true) {
    return {
      tone: "confirmed",
      message: "Confirmed open just now",
      stale: false,
      bookingUrl,
    };
  }
  if (result.checked && result.still_available === false) {
    return {
      tone: "gone",
      message: "Gone — no longer available",
      stale: true,
      bookingUrl,
    };
  }
  // Never claim a site is gone when the scan itself could not run.
  return {
    tone: "unknown",
    message:
      result.reason || result.detail || "The live check could not run just now.",
    stale: false,
    bookingUrl,
  };
}

const STAY_EVENT_LABELS: Record<string, string> = {
  new_opening: "New opening",
  unavailable_to_available: "Just freed up",
};

/** Plain wording for a detection event; null for internals the owner should not read. */
export function stayEventLabel(eventType: string | null | undefined): string | null {
  if (!eventType) return null;
  return STAY_EVENT_LABELS[eventType] ?? null;
}

export function stayMetaLine(
  dayLabels: string[] | null | undefined,
  eventType: string | null | undefined
): string {
  const parts = [...(dayLabels || [])];
  const event = stayEventLabel(eventType);
  if (event) parts.push(event);
  return parts.join(" · ");
}

export type CampgroundMonitoringPresentation = {
  monitoringLabel: string;
  monitoringDetail: string;
  accountLabel: string;
  accountDetail: string;
  lastActivityDetail: string;
  nextAction: "official_alert" | "private_check" | "none";
  nextActionLabel: string;
  telegramDetail: string;
  isLiveInventory: boolean;
};

export function presentCampgroundMonitoring(
  campground: Campground,
  providerAuth?: { ok: boolean; detail: string }
): CampgroundMonitoringPresentation {
  const isLiveInventory =
    campground.monitoring_state === "live_polling" ||
    campground.monitoring_state === "live" ||
    campground.monitoring_state === "polling";

  // Coverage mode describes the adapter's origins, while monitoring_state is
  // the current operational truth. ReserveAmerica can retain official-alert
  // support as a backup and still be a live Telegram inventory source.
  if (isLiveInventory) {
    const backupVerified = Boolean(campground.official_alert_verified_at);
    return {
      monitoringLabel: campground.monitoring_label || "Live inventory checks",
      monitoringDetail:
        campground.monitoring_detail ||
        "The watcher checks this inventory automatically.",
      accountLabel: backupVerified
        ? "Backup alert verified"
        : providerAuth?.ok
          ? "Session confirmed"
          : "Not required",
      accountDetail: backupVerified
        ? "A provider-side alert is also verified, but live watcher inventory is the primary signal."
        : providerAuth?.ok
          ? "The provider session was confirmed."
          : "No account action is currently required.",
      lastActivityDetail: campground.last_scan_at
        ? "Most recent live inventory scan"
        : "No live inventory scan reported yet",
      nextAction: "none",
      nextActionLabel: "No action needed",
      telegramDetail: campground.can_alert_telegram
        ? "Matching openings can alert Telegram."
        : "Telegram inventory alerts are not active for this park.",
      isLiveInventory: true,
    };
  }

  if (campground.coverage_mode === "official_alerts") {
    const verified = campground.monitoring_state === "official_alert_verified";
    const checked = Boolean(campground.official_alert_last_checked_at);
    return {
      monitoringLabel:
        campground.monitoring_label ||
        (verified
          ? "ReserveAmerica alert verified"
          : "ReserveAmerica verification required"),
      monitoringDetail:
        campground.monitoring_detail ||
        (verified
          ? "The watcher found this park's alert on your ReserveAmerica account page."
          : "Set the alert on the exact park page, then ask the watcher to verify it."),
      accountLabel: verified
        ? "Browser-verified"
        : checked
          ? "Alert not verified"
          : "Watcher check pending",
      accountDetail: verified
        ? "The watcher confirmed this alert on ReserveAmerica's account page."
        : checked
          ? "The latest account-page check did not find this park's alert."
          : "After setup, run the ReserveAmerica account check.",
      lastActivityDetail: verified
        ? "Most recent successful account-page verification"
        : checked
          ? "Most recent account-page check"
          : "No account-page check yet",
      nextAction: verified ? "none" : "official_alert",
      nextActionLabel: verified ? "Watcher verified" : "Check ReserveAmerica now",
      telegramDetail:
        "This provider alert is external and is not forwarded to Telegram.",
      isLiveInventory: false,
    };
  }

  if (
    campground.provider === "san_mateo" ||
    campground.provider === "santa_clara" ||
    campground.coverage_mode === "manual_check_required"
  ) {
    const santaClaraSignedIn =
      campground.provider === "santa_clara" && providerAuth?.ok === true;
    const isSanMateo = campground.provider === "san_mateo";
    return {
      monitoringLabel: "Human-assisted only",
      monitoringDetail:
        "Inventory is not monitored automatically. Open the official availability search and inspect it yourself.",
      accountLabel: santaClaraSignedIn
        ? "Signed in"
        : isSanMateo
          ? "No account login"
          : "Session not confirmed",
      accountDetail: santaClaraSignedIn
        ? "The saved Santa Clara County account session is confirmed."
        : isSanMateo
          ? "This portal may ask for a human CAPTCHA, but it does not require an account."
          : "Sign in only if the official page says the saved session expired.",
      lastActivityDetail: campground.last_scan_at
        ? "Most recent private page check"
        : "No private check completed",
      nextAction: "private_check",
      nextActionLabel: "Open availability search",
      telegramDetail:
        "Optional manual browsing only. This is not a login warning. There are no automatic inventory alerts.",
      isLiveInventory: false,
    };
  }

  return {
    monitoringLabel:
      campground.monitoring_label || (isLiveInventory ? "Live monitoring" : "Not monitored"),
    monitoringDetail:
      campground.monitoring_detail ||
      (isLiveInventory
        ? "The watcher checks this inventory automatically."
        : "Automatic inventory checks are not active."),
    accountLabel: providerAuth?.ok ? "Session confirmed" : "Not required",
    accountDetail: providerAuth?.ok
      ? "The provider session was confirmed."
      : "No account action is currently required.",
    lastActivityDetail: campground.last_scan_status || "No activity reported",
    nextAction: "none",
    nextActionLabel: isLiveInventory ? "No action needed" : "Coverage not enabled",
    telegramDetail: campground.can_alert_telegram
      ? "Matching openings can alert Telegram."
      : "Telegram inventory alerts are not active for this park.",
    isLiveInventory,
  };
}

export function systemLastActivityIso(
  campground: Campground,
  presentation: CampgroundMonitoringPresentation
): string | null {
  if (presentation.isLiveInventory) {
    return campground.last_scan_at;
  }
  if (campground.coverage_mode === "official_alerts") {
    return (
      campground.official_alert_verified_at ||
      campground.official_alert_last_checked_at ||
      null
    );
  }
  if (campground.monitoring_state === "not_scheduled") {
    return null;
  }
  return campground.last_scan_at;
}

export function parseVerificationDeepLink(search: string): VerificationDeepLink | null {
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const actionId = params.get("verify_action")?.trim();
  const token = params.get("token")?.trim();
  if (!actionId || !token) return null;
  return { actionId, token };
}

export function resolveVerificationToken(result: HumanActionStartResult): string | null {
  const direct = result.action_token || result.token;
  if (typeof direct === "string" && direct.trim()) return direct.trim();

  for (const candidate of [
    result.dashboard_action_url,
    result.browser_url,
    result.action_url,
  ]) {
    if (typeof candidate !== "string" || !candidate.trim()) continue;
    try {
      const parsed = new URL(candidate, "http://campsite-watch.local");
      const token = parsed.searchParams.get("token")?.trim();
      if (token) return token;
    } catch {
      // Ignore malformed optional URLs and continue to the next source.
    }
  }
  return null;
}

export function presentVerificationFinish(result: VerificationBrowserFinish): {
  verified: boolean;
  closeBrowser: true;
  message: string;
} {
  const verified =
    result.verified === true ||
    result.healthy === true ||
    String(result.status || "").toLowerCase() === "verified";
  const validationDetail =
    typeof (result as { validation?: { detail?: string } }).validation
      ?.detail === "string"
      ? (result as { validation?: { detail?: string } }).validation?.detail
      : undefined;
  return {
    verified,
    // The backend always closes a live browser as part of a successful finish
    // request, even when the independent check remains blocked.
    closeBrowser: true,
    message: verified
      ? "✅ Verified — the signed-in session was saved. This action will clear from the list."
      : result.error ||
        validationDetail ||
        result.note ||
        "The provider is not verified yet. Reopen the secure browser and try again.",
  };
}

export function presentVerificationFinishError(error: unknown): {
  closeBrowser: boolean;
  resetToken: boolean;
  message: string;
} {
  const raw =
    error instanceof Error ? error.message : "The recovery check could not finish.";
  const tokenExpired =
    /\b401\b|token expired|invalid token|token action mismatch/i.test(raw);
  const sessionEnded =
    /verification browser session is not running|private browser (?:page )?ended/i.test(
      raw
    );
  return {
    closeBrowser: sessionEnded || tokenExpired,
    resetToken: tokenExpired,
    message: tokenExpired
      ? "The secure link expired, but your private browser is still open. Reopen it to continue with a fresh link."
      : sessionEnded
      ? "The secure browser was already closed. Reopen it to continue this private check."
      : raw,
  };
}

export function mapFramePoint(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number }
): { x: number; y: number } {
  if (rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 };
  const x = Math.round(((clientX - rect.left) / rect.width) * 1280);
  const y = Math.round(((clientY - rect.top) / rect.height) * 900);
  return {
    x: Math.max(0, Math.min(1279, x)),
    y: Math.max(0, Math.min(899, y)),
  };
}

function readBoolean(
  attributes: Record<string, unknown>,
  keys: string[],
  fallback: boolean | null = null
): boolean | null {
  for (const key of keys) {
    const value = attributes[key];
    if (typeof value === "boolean") return value;
    if (typeof value === "string") {
      if (["yes", "true", "allowed", "available"].includes(value.toLowerCase())) return true;
      if (["no", "false", "not allowed", "unavailable"].includes(value.toLowerCase())) return false;
    }
  }
  return fallback;
}

export function openingToCommandOpening(opening: Opening): CommandCenterOpening {
  const attributes = opening.site_attributes || {};
  const score = Number.isFinite(opening.rank_score) ? opening.rank_score : 0;
  const reasons = (opening.rank_reason || "")
    .split(/[·;,]/)
    .map((item) => item.trim())
    .filter(Boolean);

  return {
    opening_id: opening.id,
    episode_number: 1,
    fingerprint: opening.fingerprint || String(opening.id),
    provider: opening.provider,
    park_name: opening.park_name,
    campground_name: opening.campground_name,
    campsite_id: opening.campsite_id,
    campsite_name: opening.campsite_name,
    start_date: opening.start_date,
    end_date: opening.end_date,
    nights: opening.nights,
    booking_url: opening.booking_url,
    link_quality: "provider_page",
    match_level: score >= 70 ? "Excellent" : score >= 40 ? "Good" : "Possible",
    match_reasons: reasons.slice(0, 4),
    tradeoffs: [],
    drive_minutes: opening.drive_minutes_from_94041 ?? null,
    tent_suitable: readBoolean(attributes, ["tent_suitable", "tent", "allows_tent"]),
    fire_ring: opening.has_fire_ring ?? readBoolean(attributes, ["fire_ring", "has_fire_ring"]),
    access_type: opening.access ?? (typeof attributes.access === "string" ? attributes.access : null),
    detected_at: opening.first_seen_at,
    last_verified_at: opening.last_seen_at ?? opening.first_seen_at,
    verification_overdue: opening.live_verified !== true,
  };
}

export function deriveFallbackCommandCenter(
  health: Health | undefined,
  automation: AutomationStatus | undefined,
  actions: ActionNeeded[],
  ranked: Opening[],
  alerts: AlertRow[] = []
): CommandCenter {
  const livePolling = automation?.mode === "permitted_polling";
  const databaseDown = health?.db_ok === false;
  const hasAction = actions.length > 0;
  const state = databaseDown
    ? "down"
    : hasAction
      ? "action_needed"
      : livePolling && health?.status === "ok"
        ? "watching"
        : "limited";
  const primary = ranked.length > 0 ? openingToCommandOpening(ranked[0]) : null;
  if (primary && livePolling && ranked[0].live_verified === true) {
    primary.verification_overdue = false;
  }
  const action = actions[0];
  const projectedAction: CommandHumanAction | null = action
    ? {
        id: `${action.provider}:${action.campground_name}`,
        provider: action.provider,
        park_name: action.park_name,
        campground_name: action.campground_name,
        kind: action.action_needed,
        action_type: action.action_needed,
        title: action.action_needed === "solve_captcha" ? "Human check required" : "Action needed",
        label: action.label,
        detail: action.last_error,
        action_url: action.solve_url || action.recovery_url || action.booking_url,
        solve_url: action.solve_url,
        booking_url: action.booking_url,
        legacy: true,
      }
    : null;

  return {
    watcher: {
      state,
      label:
        state === "down"
          ? "Watcher down"
          : state === "action_needed"
            ? "Action needed"
            : state === "watching"
              ? "Watcher working"
              : "Limited monitoring",
      last_success_at: health?.inventory_last_verified_at ?? health?.last_scan_at ?? null,
      next_check_at: null,
      cadence_mode: automation?.mode ?? "loading",
      telegram_ready: alerts.some((alert) => alert.channel === "telegram" && alert.success),
      detail: databaseDown
        ? "The watcher cannot reach its database."
        : hasAction
          ? action.label || action.last_error || "A provider needs your attention."
          : livePolling
            ? "Compatibility view: health comes from the existing monitoring endpoints."
            : "Live provider polling is not enabled. Availability below is saved data.",
    },
    primary_opening: primary,
    other_match_count: Math.max(0, ranked.length - 1),
    release_candidate: null,
    actions: projectedAction ? [projectedAction] : [],
    action_count: projectedAction ? 1 : 0,
    human_action: projectedAction,
  };
}

export function buildDateRail(startDate: string, endDate: string): DateRailItem[] {
  const start = new Date(`${startDate}T12:00:00Z`);
  const end = new Date(`${endDate}T12:00:00Z`);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) return [];

  const items: DateRailItem[] = [];
  const cursor = new Date(start);
  while (cursor <= end && items.length < 6) {
    const checkout = cursor.getTime() === end.getTime();
    items.push({
      weekday: cursor.toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" }),
      monthDay: cursor
        .toLocaleDateString("en-US", {
          month: "short",
          day: "numeric",
          timeZone: "UTC",
        })
        .toUpperCase(),
      status: checkout ? "checkout" : "available",
    });
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return items;
}

function relativeAge(iso: string | null | undefined): string {
  const seconds = ageSeconds(iso);
  if (seconds == null) return "unknown";
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function futureDistance(iso: string | null | undefined, now: number): string {
  if (!iso) return "not scheduled";
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(iso) ? iso : `${iso}Z`;
  const timestamp = Date.parse(normalized);
  if (Number.isNaN(timestamp)) return "time unavailable";
  const seconds = Math.max(0, Math.floor((timestamp - now) / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

function displayMoment(iso: string | null | undefined): string {
  if (!iso) return "Not scheduled";
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(iso) ? iso : `${iso}Z`;
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  });
}

function openingKey(opening: CommandCenterOpening): string {
  return `${opening.fingerprint}:${opening.episode_number}`;
}

function watcherTone(state: string): "good" | "warn" | "bad" | "neutral" {
  const normalized = state.toLowerCase();
  if (normalized.includes("down") || normalized.includes("error")) return "bad";
  if (normalized.includes("action")) return "warn";
  if (
    normalized.includes("watch") ||
    normalized.includes("healthy") ||
    normalized === "up" ||
    normalized === "ok"
  ) {
    return "good";
  }
  return "neutral";
}

function factLabel(value: boolean | null, yes: string, no: string): string {
  if (value === true) return yes;
  if (value === false) return no;
  return "Unknown";
}

function linkQualityLabel(value: string): string {
  const quality = value.toLowerCase();
  if (quality === "site_only") return "Exact campsite page";
  if (quality.includes("exact")) return "Exact site and dates";
  if (quality.includes("date")) return "Dates prefilled";
  return "Official provider page";
}

function legacyActionExternalId(action: CommandHumanAction): string {
  const name = (action.campground_name || "").toLowerCase();
  if (name.includes("sequoia")) return "sequoia_flat";
  if (name.includes("azalea")) return "azalea_flat";
  return action.campground_name || action.park_name;
}

function WatcherBar({
  watcher,
  sourceIsFallback,
}: {
  watcher: CommandCenterWatcher;
  sourceIsFallback: boolean;
}) {
  const tone = watcherTone(watcher.state);
  return (
    <div className={`watcher-bar watcher-bar--${tone}`} role="status" aria-live="polite">
      <div className="watcher-bar__primary">
        <span className="watcher-dot" aria-hidden="true" />
        <strong>{watcher.label}</strong>
      </div>
      <div className="watcher-bar__facts">
        <span>Last success {relativeAge(watcher.last_success_at)}</span>
        <span>Next check {watcher.next_check_at ? `in ${futureDistance(watcher.next_check_at, Date.now())}` : "pending"}</span>
        <span>{watcher.telegram_ready ? "Telegram ready" : "Telegram not confirmed"}</span>
        {sourceIsFallback && <span className="watcher-bar__compat">Compatibility mode</span>}
      </div>
    </div>
  );
}

function OpeningHero({
  opening,
  otherCount,
  scanInProgress,
  nextCheckAt,
  onBrowse,
  onDismiss,
  dismissing,
}: {
  opening: CommandCenterOpening;
  otherCount: number;
  scanInProgress: boolean;
  nextCheckAt: string | null;
  onBrowse: () => void;
  onDismiss: () => void;
  dismissing: boolean;
}) {
  const dates = buildDateRail(opening.start_date, opening.end_date);
  const freshness = presentOpeningFreshness(
    opening,
    scanInProgress,
    nextCheckAt
  );
  const stale = freshness.stale;
  const campsite = opening.campsite_name || `Site ${opening.campsite_id}`;

  return (
    <article
      className={`opening-ticket ${stale ? "opening-ticket--stale" : ""}`}
      aria-labelledby="opening-title"
      aria-live="assertive"
    >
      <div className="opening-ticket__topline">
        <h2 id="opening-title">{freshness.title}</h2>
        <span className="match-badge">{opening.match_level || "Possible"} match</span>
      </div>

      {freshness.notice && (
        <div className="stale-notice">
          {freshness.notice}
        </div>
      )}

      <div className="opening-ticket__identity">
        <p>{opening.park_name}</p>
        <h3>{campsite}</h3>
        {opening.campground_name && opening.campground_name !== opening.park_name && (
          <span>{opening.campground_name}</span>
        )}
      </div>

      <div className="date-rail" aria-label={`${opening.start_date} through ${opening.end_date}`}>
        {dates.map((date, index) => (
          <div
            className={`date-rail__day ${date.status === "checkout" ? "date-rail__day--checkout" : ""}`}
            key={`${date.weekday}-${date.monthDay}-${index}`}
          >
            <span>{date.weekday}</span>
            <strong>{date.monthDay}</strong>
            <small>{date.status}</small>
          </div>
        ))}
      </div>

      <dl className="opening-facts">
        <div>
          <dt>Drive</dt>
          <dd>
            {opening.drive_minutes != null
              ? `${opening.drive_minutes} min from Mountain View`
              : "Drive time unknown"}
          </dd>
        </div>
        <div>
          <dt>Tent</dt>
          <dd>{factLabel(opening.tent_suitable, "Suitable", "Not suitable")}</dd>
        </div>
        <div>
          <dt>Fire ring</dt>
          <dd>{factLabel(opening.fire_ring, "Yes", "No")}</dd>
        </div>
        <div>
          <dt>Access</dt>
          <dd>{opening.access_type || "Unknown"}</dd>
        </div>
      </dl>

      {(opening.match_reasons.length > 0 || opening.tradeoffs.length > 0) && (
        <div className="match-explanation">
          {opening.match_reasons.length > 0 && (
            <p>
              <strong>Why it fits:</strong> {opening.match_reasons.join(" · ")}
            </p>
          )}
          {opening.tradeoffs.length > 0 && (
            <p className="match-explanation__tradeoff">
              <strong>Check:</strong> {opening.tradeoffs.join(" · ")}
            </p>
          )}
        </div>
      )}

      <div className="opening-ticket__freshness">
        <span>Detected {relativeAge(opening.detected_at)}</span>
        <span>Verified {relativeAge(opening.last_verified_at)}</span>
        <span>{linkQualityLabel(opening.link_quality)}</span>
      </div>

      <a
        className="book-now"
        href={opening.booking_url}
        target="_blank"
        rel="noreferrer"
        aria-label={`${freshness.bookingLabel} for ${opening.park_name}, ${campsite}`}
      >
        {freshness.bookingLabel}
        <span aria-hidden="true">↗</span>
      </a>

      <div className="opening-ticket__secondary">
        <button type="button" className="text-action" onClick={onDismiss} disabled={dismissing}>
          {dismissing ? "Dismissing…" : "Dismiss this opening"}
        </button>
        {otherCount > 0 && (
          <button type="button" className="text-action" onClick={onBrowse}>
            See {otherCount} more match{otherCount === 1 ? "" : "es"}
          </button>
        )}
      </div>
    </article>
  );
}

function HumanActionCard({
  action,
  onStart,
  onComplete,
  completing,
  inlineBrowser = false,
  verificationToken,
  onBrowserFinished,
}: {
  action: CommandHumanAction;
  onStart: () => void;
  onComplete: () => void;
  completing: boolean;
  inlineBrowser?: boolean;
  verificationToken?: string | null;
  onBrowserFinished?: (result: VerificationBrowserFinish) => void;
}) {
  const url = action.action_url || action.solve_url || action.booking_url || "#";
  const isCaptcha = (action.kind || "").toLowerCase().includes("captcha");
  const isPrivateCheck =
    action.action_type === "private_inventory_check" ||
    action.kind === "private_inventory_check";
  return (
    <article
      className={`action-card ${inlineBrowser ? "action-card--browser" : ""} ${
        isPrivateCheck ? "action-card--private" : ""
      }`}
      aria-live={isPrivateCheck ? "polite" : "assertive"}
    >
      <div className="action-card__eyebrow">
        {isPrivateCheck
          ? "PRIVATE INVENTORY CHECK — NOT AN ACCOUNT ALERT"
          : "YOUR ACTION IS NEEDED"}
      </div>
      <h2>{action.title || (isCaptcha ? "Complete the human check" : "Provider needs attention")}</h2>
      <p className="action-card__place">
        {action.park_name}
        {action.campground_name ? ` · ${action.campground_name}` : ""}
      </p>
      <p>
        {isPrivateCheck
          ? action.provider === "san_mateo"
            ? "Optional manual availability inspection. This portal has no account login and may ask you to solve a CAPTCHA."
            : "Optional manual availability inspection. The saved county session is reused; this is not a login failure."
          : action.detail ||
            action.label ||
            "Open the private provider session, complete the requested step, then ask the watcher to verify it."}
      </p>
      {inlineBrowser ? (
        <HumanVerificationPanel
          key={String(action.id)}
          action={action}
          officialUrl={url}
          initialToken={verificationToken}
          onFinished={onBrowserFinished}
        />
      ) : (
        <>
          <div
            className="action-card__steps"
            aria-label={isPrivateCheck ? "Manual availability steps" : "Recovery steps"}
          >
            <span><strong>1</strong> Open availability search</span>
            <span>
              <strong>2</strong>
              {isPrivateCheck ? "Inspect official inventory" : "Solve or sign in yourself"}
            </span>
            <span>
              <strong>3</strong>
              {isPrivateCheck ? "Finish the private check" : "Verify recovery"}
            </span>
          </div>
          <div className="action-card__buttons">
            <a
              className="primary-action"
              href={url}
              target="_blank"
              rel="noreferrer"
              onClick={onStart}
            >
              {isPrivateCheck ? "Open availability search ↗" : "Open official page ↗"}
            </a>
            <button
              type="button"
              className="secondary-action"
              onClick={onComplete}
              disabled={completing}
            >
              {completing
                ? "Finishing…"
                : isPrivateCheck
                  ? "Finish private check"
                  : "I solved it — verify"}
            </button>
          </div>
          <small>
            {isPrivateCheck
              ? "This optional browser is separate from system health. Sign in only if the official provider says the saved session expired."
              : "The provider is only marked healthy after a successful verification check. CAPTCHA solving is always manual."}
          </small>
        </>
      )}
    </article>
  );
}

function OfficialAlertActionCard({
  action,
  position,
  total,
  onVerify,
  verifying,
  verificationError,
}: {
  action: CommandHumanAction;
  position: number;
  total: number;
  onVerify: () => void;
  verifying: boolean;
  verificationError?: string | null;
}) {
  const setupUrl = action.action_url || action.booking_url;
  return (
    <article className="action-card setup-card" aria-live="polite">
      <div className="action-card__eyebrow">
        SETUP NEEDED · {position} OF {total}
      </div>
      <h2>{action.title || `Set up the official alert for ${action.campground_name}`}</h2>
      <p className="action-card__place">
        {action.park_name}
        {action.campground_name && action.campground_name !== action.park_name
          ? ` · ${action.campground_name}`
          : ""}
      </p>
      <p>
        {action.detail ||
          "Open the official provider page, choose the park and dates you want, and create its availability alert."}
      </p>
      <div className="action-card__steps" aria-label="Official alert setup steps">
        <span><strong>1</strong> Open the provider page</span>
        <span><strong>2</strong> Create this park’s date alert</span>
        <span><strong>3</strong> Run the watcher check</span>
      </div>
      <div className="action-card__buttons">
        {setupUrl ? (
          <a
            className="primary-action"
            href={setupUrl}
            target="_blank"
            rel="noreferrer"
          >
            Open exact ReserveAmerica setup ↗
          </a>
        ) : (
          <span className="operation-error" role="alert">
            Exact setup link unavailable
          </span>
        )}
        <button
          type="button"
          className="secondary-action"
          onClick={onVerify}
          disabled={verifying}
        >
          {verifying ? "Checking ReserveAmerica…" : "Check ReserveAmerica now"}
        </button>
      </div>
      <small>
        This task clears only after the watcher verifies the alert on your ReserveAmerica account
        page. If it remains after a check, the alert was not verified.
      </small>
      {verificationError && (
        <p className="operation-error" role="alert">
          ReserveAmerica check failed: {verificationError}
        </p>
      )}
    </article>
  );
}

function HumanVerificationPanel({
  action,
  officialUrl,
  initialToken,
  onFinished,
}: {
  action: CommandHumanAction;
  officialUrl: string;
  initialToken?: string | null;
  onFinished?: (result: VerificationBrowserFinish) => void;
}) {
  const queryClient = useQueryClient();
  const [token, setToken] = useState(initialToken || "");
  const [browserOpen, setBrowserOpen] = useState(false);
  const [frameUrl, setFrameUrl] = useState("");
  const [textInput, setTextInput] = useState("");
  const isPrivateCheck =
    action.action_type === "private_inventory_check" ||
    action.kind === "private_inventory_check";
  const privateCheckHasAccount =
    isPrivateCheck && action.provider === "santa_clara";
  const [panelMessage, setPanelMessage] = useState(
    initialToken
      ? isPrivateCheck
        ? "Private availability link ready."
        : "Telegram verification link ready."
      : ""
  );
  const nativeChromePreferred =
    action.provider === "recreation_gov" ||
    action.provider === "reserve_california" ||
    action.provider === "san_mateo";
  const [liveViewUrl, setLiveViewUrl] = useState<string>(
    // The live view exists whenever the watcher machine has one configured;
    // surface it immediately instead of only after "Open normal Chrome".
    typeof (action as { live_view_url?: string | null }).live_view_url === "string"
      ? String((action as { live_view_url?: string | null }).live_view_url)
      : ""
  );

  const mintToken = async (): Promise<string> => {
    const started = await api.startHumanAction(action.id);
    const freshToken = resolveVerificationToken(started);
    if (!freshToken) {
      throw new Error("The watcher did not return a verification token.");
    }
    return freshToken;
  };

  const withFreshActionToken = async <T,>(
    request: (activeToken: string) => Promise<T>
  ): Promise<{ result: T; token: string }> => {
    let activeToken = token;
    if (!activeToken) activeToken = await mintToken();
    try {
      return { result: await request(activeToken), token: activeToken };
    } catch (error) {
      const expired =
        error instanceof Error &&
        /(?:\b401\b|expired|invalid token|token action mismatch)/i.test(
          error.message
        );
      if (!expired) throw error;
      const refreshedToken = await mintToken();
      return {
        result: await request(refreshedToken),
        token: refreshedToken,
      };
    }
  };

  const browserStart = useMutation({
    mutationFn: () =>
      withFreshActionToken((activeToken) =>
        api.startVerificationBrowser(action.id, activeToken)
      ),
    onSuccess: ({ token: activeToken }) => {
      setToken(activeToken);
      setBrowserOpen(true);
      setPanelMessage(
        isPrivateCheck
          ? "Official availability page ready. Tap the image to browse."
          : "Private browser ready. Tap the image to interact."
      );
    },
    onError: (error) => {
      setPanelMessage(
        error instanceof Error ? error.message : "Could not open the private browser."
      );
    },
  });

  const nativeBrowserStart = useMutation({
    mutationFn: () =>
      withFreshActionToken((activeToken) =>
        api.startNativeVerificationBrowser(action.id, activeToken)
      ),
    onSuccess: ({ result, token: activeToken }) => {
      setToken(activeToken);
      const liveView =
        typeof (result as { live_view_url?: string | null }).live_view_url ===
        "string"
          ? String((result as { live_view_url?: string | null }).live_view_url)
          : "";
      if (liveView) setLiveViewUrl(liveView);
      setPanelMessage(
        result.note ||
          "Normal Chrome is open. Complete the sign-in there, leave it open, then verify here."
      );
    },
    onError: (error) => {
      const presentation = presentVerificationFinishError(error);
      if (presentation.resetToken) setToken("");
      setPanelMessage(presentation.message);
    },
  });

  const nativeBrowserFinish = useMutation({
    mutationFn: () =>
      withFreshActionToken((activeToken) =>
        api.finishNativeVerificationBrowser(action.id, activeToken)
      ),
    onSuccess: ({ result, token: activeToken }) => {
      setToken(activeToken);
      const liveView =
        typeof (result as { live_view_url?: string | null }).live_view_url ===
        "string"
          ? String((result as { live_view_url?: string | null }).live_view_url)
          : "";
      if (liveView) setLiveViewUrl(liveView);
      const presentation = presentVerificationFinish(result);
      setPanelMessage(presentation.message);
      void queryClient.invalidateQueries();
      onFinished?.(result);
    },
    onError: (error) => {
      const presentation = presentVerificationFinishError(error);
      if (presentation.resetToken) setToken("");
      setPanelMessage(presentation.message);
    },
  });

  const frame = useQuery({
    queryKey: ["verificationFrame", String(action.id), token],
    queryFn: () => api.verificationBrowserFrame(action.id, token),
    enabled: browserOpen && Boolean(token),
    refetchInterval: browserOpen ? 1_250 : false,
    retry: 1,
    gcTime: 0,
  });

  useEffect(() => {
    if (!browserOpen || !frame.isError) return;
    const presentation = presentVerificationFinishError(frame.error);
    if (!presentation.closeBrowser) return;
    setBrowserOpen(false);
    setFrameUrl("");
    if (presentation.resetToken) setToken("");
    setPanelMessage(presentation.message);
  }, [browserOpen, frame.error, frame.isError]);

  useEffect(() => {
    if (!browserOpen || !frame.data) {
      setFrameUrl("");
      return;
    }
    const nextUrl = URL.createObjectURL(frame.data);
    setFrameUrl(nextUrl);
    return () => URL.revokeObjectURL(nextUrl);
  }, [browserOpen, frame.data]);

  const browserInput = useMutation({
    mutationFn: (event: VerificationBrowserInput) => {
      if (!token) throw new Error("Verification token is missing.");
      return api.sendVerificationBrowserInput(action.id, token, event);
    },
    onSuccess: () => {
      setPanelMessage("Input sent.");
      void frame.refetch();
    },
    onError: (error) => {
      const presentation = presentVerificationFinishError(error);
      setPanelMessage(
        error instanceof Error
          ? presentation.message
          : "The browser did not accept that input."
      );
      if (presentation.closeBrowser) setBrowserOpen(false);
      if (presentation.resetToken) setToken("");
    },
  });

  const finishBrowser = useMutation({
    mutationFn: () => {
      if (!token) throw new Error("Verification token is missing.");
      return api.finishVerificationBrowser(action.id, token);
    },
    onSuccess: (result) => {
      const presentation = presentVerificationFinish(result);
      setPanelMessage(presentation.message);
      if (presentation.closeBrowser) setBrowserOpen(false);
      void queryClient.invalidateQueries();
      onFinished?.(result);
    },
    onError: (error) => {
      const presentation = presentVerificationFinishError(error);
      setPanelMessage(presentation.message);
      if (presentation.closeBrowser) setBrowserOpen(false);
      if (presentation.resetToken) setToken("");
    },
  });

  const sendKey = (
    key: "Enter" | "Tab" | "Backspace" | "ArrowUp" | "ArrowDown"
  ) => {
    browserInput.mutate({ kind: "key", key });
  };

  const handleFrameClick = (event: ReactMouseEvent<HTMLImageElement>) => {
    const point = mapFramePoint(event.clientX, event.clientY, event.currentTarget.getBoundingClientRect());
    browserInput.mutate({ kind: "click", ...point });
  };

  const handleFrameKey = (event: ReactKeyboardEvent<HTMLImageElement>) => {
    if (event.key !== "Enter" && event.key !== "Backspace") return;
    event.preventDefault();
    sendKey(event.key);
  };

  const sendText = () => {
    if (!textInput || browserInput.isPending) return;
    const value = textInput;
    setTextInput("");
    browserInput.mutate({ kind: "text", text: value });
  };

  return (
    <section
      className="verification-panel"
      aria-label={
        isPrivateCheck
          ? "Private official availability browser"
          : "Private human verification browser"
      }
    >
      {nativeChromePreferred && (
        <div className="verification-native">
          <div>
            <strong>Do this in 3 steps</strong>
            <span>
              The browser runs on the watcher machine, not on this phone.
              <b> 1.</b> Start it · <b>2.</b> Open the live view and sign in or
              solve the challenge there · <b>3.</b> Come back and confirm.
            </span>
          </div>
          <div className="verification-native__actions">
            <button
              type="button"
              className="primary-action"
              onClick={() => nativeBrowserStart.mutate()}
              disabled={nativeBrowserStart.isPending || nativeBrowserFinish.isPending}
            >
              {nativeBrowserStart.isPending ? "Starting…" : "1 · Start browser"}
            </button>
            {liveViewUrl && (
              <a
                className="primary-action"
                href={liveViewUrl}
                target="_blank"
                rel="noreferrer"
              >
                2 · Open live view &amp; sign in →
              </a>
            )}
            <button
              type="button"
              className="secondary-action"
              onClick={() => nativeBrowserFinish.mutate()}
              disabled={nativeBrowserStart.isPending || nativeBrowserFinish.isPending}
            >
              {nativeBrowserFinish.isPending
                ? "Checking…"
                : "3 · Done — confirm"}
            </button>
          </div>
        </div>
      )}
      {nativeChromePreferred && (
        <div className="verification-fallback-label">
          Advanced: embedded browser fallback (only if step 1 fails)
        </div>
      )}
      {!browserOpen ? (
        <div className="verification-panel__launch">
          <div>
            <strong>
              {isPrivateCheck
                ? privateCheckHasAccount
                  ? "Open the signed-in availability page"
                  : "Open the official availability page"
                : "Use the monitor’s private browser"}
            </strong>
            <span>
              {isPrivateCheck
                ? privateCheckHasAccount
                  ? "Uses the saved county session · sign in only if the official site says it expired"
                  : "No account login · solve a CAPTCHA only if the official site asks"
                : "This is the only browser whose cookies the watcher can save · token expires after 15 minutes"}
            </span>
          </div>
          <button
            type="button"
            className="primary-action"
            onClick={() => browserStart.mutate()}
            disabled={browserStart.isPending}
          >
            {browserStart.isPending
              ? "Opening browser…"
              : initialToken
                ? isPrivateCheck
                  ? "Continue availability search"
                  : "Continue secure browser"
                : isPrivateCheck
                  ? "Open availability search"
                  : "Open secure browser"}
          </button>
        </div>
      ) : (
        <>
          <div className="verification-panel__heading">
            <div>
              <strong>
                {isPrivateCheck ? "Live official availability page" : "Live provider browser"}
              </strong>
              <span>Tap or click exactly where you want the browser to click.</span>
            </div>
            <span className="verification-panel__live">
              <i aria-hidden="true" />
              {isPrivateCheck ? "Inventory session" : "Private session"}
            </span>
          </div>

          <div className="verification-frame">
            {frameUrl ? (
              <img
                src={frameUrl}
                alt={
                  isPrivateCheck
                    ? "Live official availability browser. Tap or click controls directly."
                    : "Live provider verification browser. Tap or click controls directly."
                }
                draggable={false}
                tabIndex={0}
                role="button"
                onClick={handleFrameClick}
                onKeyDown={handleFrameKey}
              />
            ) : (
              <div className="verification-frame__loading" role="status">
                {frame.isError ? "The browser frame is unavailable. Reload or use the official page." : "Loading private browser…"}
              </div>
            )}
            {(frame.isFetching || browserInput.isPending) && (
              <span className="verification-frame__working" aria-hidden="true">Updating…</span>
            )}
          </div>

          <form
            className="verification-text"
            onSubmit={(event) => {
              event.preventDefault();
              sendText();
            }}
          >
            <label htmlFor={`verification-text-${action.id}`}>
              Text to type
              <span>Sent only to this private browser</span>
            </label>
            <div>
              <input
                id={`verification-text-${action.id}`}
                value={textInput}
                onChange={(event) => setTextInput(event.target.value)}
                autoComplete="off"
                spellCheck={false}
                placeholder={
                  isPrivateCheck
                    ? "Type into the official availability page"
                    : "Type username, password, or CAPTCHA text"
                }
              />
              <button type="submit" className="secondary-action" disabled={!textInput || browserInput.isPending}>
                Type
              </button>
            </div>
          </form>

          <div className="verification-keys" aria-label="Browser keys">
            {(
              [
                ["Enter", "Enter"],
                ["Tab", "Tab"],
                ["Backspace", "Backspace"],
              ] as const
            ).map(([key, label]) => (
              <button
                type="button"
                className="verification-key"
                key={key}
                onClick={() => sendKey(key)}
                disabled={browserInput.isPending}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              className="verification-key"
              onClick={() =>
                browserInput.mutate({ kind: "scroll", delta_y: -720 })
              }
              disabled={browserInput.isPending}
            >
              Scroll ↑
            </button>
            <button
              type="button"
              className="verification-key"
              onClick={() =>
                browserInput.mutate({ kind: "scroll", delta_y: 720 })
              }
              disabled={browserInput.isPending}
            >
              Scroll ↓
            </button>
            <button
              type="button"
              className="verification-key"
              onClick={() => browserInput.mutate({ kind: "reload" })}
              disabled={browserInput.isPending}
            >
              Reload
            </button>
          </div>

          <button
            type="button"
            className="verification-finish"
            onClick={() => finishBrowser.mutate()}
            disabled={finishBrowser.isPending || browserInput.isPending}
          >
            {finishBrowser.isPending
              ? "Checking provider…"
              : isPrivateCheck
                ? "Finish private check"
                : "Finish & verify"}
          </button>
        </>
      )}

      <div className="verification-panel__footer">
        <p role="status" aria-live="polite">
          {panelMessage ||
            (isPrivateCheck
              ? privateCheckHasAccount
                ? "Manual browsing only. Your saved sign-in is reused automatically."
                : "Manual browsing only. This portal has no account login."
              : "You solve the human check; the watcher only relays your input.")}
        </p>
        <a href={officialUrl} target="_blank" rel="noreferrer">
          {isPrivateCheck
            ? "Open official availability page separately ↗"
            : "Open official site separately (does not repair watcher) ↗"}
        </a>
      </div>
    </section>
  );
}

function ReleaseCard({ release, now }: { release: ReleaseCandidate; now: number }) {
  const prepUrl = release.preparation_url || release.booking_url;
  return (
    <article className="release-card" aria-live="polite">
      <div className="release-card__eyebrow">EXPECTED RELEASE</div>
      <div className="release-card__countdown">
        <span>Booking window in</span>
        <strong>{futureDistance(release.expected_release_at, now)}</strong>
      </div>
      <h2>{release.park_name}</h2>
      <p>
        {release.campsite_name || (release.campsite_id ? `Site ${release.campsite_id}` : "Matching inventory")}
        {release.start_date && release.end_date
          ? ` · ${release.start_date} to ${release.end_date}`
          : ""}
      </p>
      <dl className="release-card__facts">
        <div>
          <dt>Expected</dt>
          <dd>{displayMoment(release.expected_release_at)}</dd>
        </div>
        <div>
          <dt>Watcher</dt>
          <dd>{release.detail || "The check rate increases around release time."}</dd>
        </div>
      </dl>
      {prepUrl && (
        <a className="primary-action" href={prepUrl} target="_blank" rel="noreferrer">
          Open preparation page ↗
        </a>
      )}
    </article>
  );
}

function CalmWatcher({
  watcher,
  scanning,
  onBrowse,
}: {
  watcher: CommandCenterWatcher;
  scanning: boolean;
  onBrowse: () => void;
}) {
  const tone = watcherTone(watcher.state);
  return (
    <article className={`calm-state calm-state--${tone}`} aria-live="polite">
      <div className="calm-state__signal" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
      <p className="calm-state__eyebrow">{scanning ? "CHECK IN PROGRESS" : "NO SUITABLE SITE NOW"}</p>
      <h2>{watcher.label}</h2>
      <p>{watcher.detail}</p>
      <dl>
        <div>
          <dt>Last successful check</dt>
          <dd>{watcher.last_success_at ? `${relativeAge(watcher.last_success_at)} · ${displayMoment(watcher.last_success_at)}` : "Waiting for first success"}</dd>
        </div>
        <div>
          <dt>Next check</dt>
          <dd>{watcher.next_check_at ? displayMoment(watcher.next_check_at) : "Scheduler decides by provider cadence"}</dd>
        </div>
      </dl>
      <button type="button" className="secondary-action" onClick={onBrowse}>
        Browse monitored parks
      </button>
    </article>
  );
}

export default function App() {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<AppTab>("now");
  const [verificationDeepLink] = useState<VerificationDeepLink | null>(() =>
    typeof window === "undefined" ? null : parseVerificationDeepLink(window.location.search)
  );
  const [viewMode, setViewMode] = useState<BrowseMode>("parks");
  const [dispersedRadius, setDispersedRadius] = useState(4.5);
  const [availableOnly, setAvailableOnly] = useState(false);
  const narrowLayout = useNarrowViewport();
  // On a phone every campground starts collapsed; one opens at a time.
  const [openParkName, setOpenParkName] = useState("");
  const [showCriteria, setShowCriteria] = useState(false);
  const [showChat, setShowChat] = useState(false);
  const [draft, setDraft] = useState<Partial<Preferences> | null>(null);
  const [chatInput, setChatInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [chatMessages, setChatMessages] = useState<
    Array<{ role: "user" | "assistant"; content: string }>
  >([]);
  const [chatMeta, setChatMeta] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const [pinnedOpening, setPinnedOpening] = useState<CommandCenterOpening | null>(null);
  const [locallyDismissedKey, setLocallyDismissedKey] = useState<string | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const chatEndRef = useRef<HTMLDivElement>(null);

  const commandCenter = useQuery({
    queryKey: ["commandCenter"],
    queryFn: api.commandCenter,
    refetchInterval: 5_000,
    retry: false,
  });
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 8_000 });
  const automation = useQuery({
    queryKey: ["automation"],
    queryFn: api.automation,
    refetchInterval: 15_000,
  });
  const preferences = useQuery({ queryKey: ["preferences"], queryFn: api.preferences });
  const campgrounds = useQuery({
    queryKey: ["campgrounds"],
    queryFn: api.campgrounds,
    enabled: activeTab === "system",
    refetchInterval: 15_000,
  });
  const inventory = useQuery({
    queryKey: ["inventory"],
    queryFn: api.inventoryByPark,
    refetchInterval: 8_000,
  });
  const bestSites = useQuery({
    queryKey: ["bestSites"],
    queryFn: api.bestSites,
    refetchInterval: 8_000,
  });
  // Fire orders change on an agency's schedule, not a scan's, so this is
  // fetched once per radius and kept fresh enough for the tab badge.
  const dispersed = useQuery({
    queryKey: ["dispersed", dispersedRadius],
    queryFn: () => api.dispersed(dispersedRadius),
    staleTime: 5 * 60_000,
  });
  const actionNeeded = useQuery({
    queryKey: ["actionNeeded"],
    queryFn: api.actionNeeded,
    refetchInterval: 10_000,
  });
  const activity = useQuery({
    queryKey: ["activity"],
    queryFn: async () => {
      const response = await fetch("/api/activity?limit=200");
      if (!response.ok) throw new Error(await response.text());
      return response.json() as Promise<Activity>;
    },
    refetchInterval: (query) => (query.state.data?.scan_in_progress ? 1_500 : 5_000),
  });
  const alerts = useQuery({ queryKey: ["alerts"], queryFn: api.alerts, refetchInterval: 15_000 });
  const recommendations = useQuery({
    queryKey: ["recommendations"],
    queryFn: api.recommendations,
    refetchInterval: 10_000,
  });
  const chatStatus = useQuery({
    queryKey: ["chatStatus"],
    queryFn: api.chatStatus,
    staleTime: 60_000,
  });
  const authStatus = useQuery({
    queryKey: ["authStatus"],
    queryFn: api.authStatus,
    enabled: activeTab === "system",
    staleTime: 15_000,
  });

  useEffect(() => {
    if (!verificationDeepLink || typeof window === "undefined") return;
    setActiveTab("now");
    const url = new URL(window.location.href);
    url.searchParams.delete("verify_action");
    url.searchParams.delete("token");
    window.history.replaceState(
      {},
      "",
      `${url.pathname}${url.searchParams.size ? `?${url.searchParams.toString()}` : ""}${url.hash}`
    );
  }, [verificationDeepLink]);

  const parks = inventory.data ?? [];
  const ranked = recommendations.data?.ranked ?? [];
  const soonest = recommendations.data?.soonest ?? [];
  const actions = actionNeeded.data?.items ?? [];
  const livePolling = automation.data?.mode === "permitted_polling";
  const form = draft ?? preferences.data ?? null;
  const lines = activity.data?.lines ?? [];
  const scanning = Boolean(activity.data?.scan_in_progress);
  const activeParks = activity.data?.active_parks ?? [];
  const lastLine = lines[lines.length - 1];
  const heartbeatAge = ageSeconds(activity.data?.last_heartbeat_at || lastLine?.ts);
  const stuck = scanning && heartbeatAge != null && heartbeatAge > 90;
  const providerRows = campgrounds.data ?? [];
  const liveParkCount = providerRows.filter(
    (campground) => campground.monitoring_state === "live_polling"
  ).length;
  const alertSetupCount = providerRows.filter(
    (campground) => campground.monitoring_state === "setup_required"
  ).length;
  const humanOnlyCount = providerRows.filter((campground) =>
    ["human_assisted", "human_action_required"].includes(campground.monitoring_state)
  ).length;
  const progress =
    activity.data?.current_total && activity.data.current_total > 0
      ? Math.round(
          (100 * (activity.data.current_index || 0)) / activity.data.current_total
        )
      : 0;

  const fallbackCenter = useMemo(
    () =>
      deriveFallbackCommandCenter(
        health.data,
        automation.data as AutomationStatus | undefined,
        actions,
        ranked,
        alerts.data ?? []
      ),
    [health.data, automation.data, actions, ranked, alerts.data]
  );
  const center = commandCenter.data ?? fallbackCenter;
  const sourceIsFallback = !commandCenter.data;
  const commandActions =
    center.actions?.length
      ? center.actions
      : center.human_action
        ? [center.human_action]
        : [];
  const privateChecks = center.private_checks ?? [];
  const humanActions = commandActions.filter(
    (action) => action.kind !== "official_alert_setup"
  );
  const officialAlertActions = commandActions.filter(
    (action) => action.kind === "official_alert_setup"
  );
  const deepLinkedHumanAction = verificationDeepLink
    ? humanActions.find(
        (action) => String(action.id) === verificationDeepLink.actionId
      ) ?? null
    : null;
  const primaryHumanAction = deepLinkedHumanAction ?? humanActions[0] ?? null;
  const primaryOfficialAlertAction = officialAlertActions[0] ?? null;
  const commandActionCount = center.action_count ?? commandActions.length;

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), activeTab === "now" ? 1_000 : 30_000);
    return () => window.clearInterval(timer);
  }, [activeTab]);

  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") {
        void queryClient.invalidateQueries();
      }
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [queryClient]);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [lines.length, scanning]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [chatMessages.length, chatBusy]);

  useEffect(() => {
    const candidate = center.primary_opening;
    if (!candidate) {
      setPinnedOpening(null);
      setLocallyDismissedKey(null);
      return;
    }

    setPinnedOpening((previous) => {
      if (!previous) return candidate;
      if (openingKey(previous) === openingKey(candidate)) return candidate;

      const stillListed = ranked.find(
        (opening) => opening.fingerprint === previous.fingerprint && opening.id === previous.opening_id
      );
      if (stillListed) {
        return { ...previous, ...openingToCommandOpening(stillListed) };
      }
      return candidate;
    });
    if (locallyDismissedKey && locallyDismissedKey !== openingKey(candidate)) {
      setLocallyDismissedKey(null);
    }
  }, [center.primary_opening, ranked, locallyDismissedKey]);

  const visibleOpening =
    pinnedOpening && openingKey(pinnedOpening) !== locallyDismissedKey ? pinnedOpening : null;

  const withOpenings = useMemo(
    () => parks.filter((park) => park.has_availability && park.site_count > 0),
    [parks]
  );
  const totalOpenSites = useMemo(
    () => withOpenings.reduce((total, park) => total + (park.site_count || 0), 0),
    [withOpenings]
  );
  const parkNames = useMemo(
    () => (availableOnly ? withOpenings : parks).map((park) => park.campground_name),
    [availableOnly, withOpenings, parks]
  );
  const [selectedPark, setSelectedPark] = useSelectedPark(
    parkNames,
    withOpenings[0]?.campground_name
  );
  const parkView = parks.find((park) => park.campground_name === selectedPark);
  const listParks: ParkInventory[] = useMemo(() => {
    const base = availableOnly ? withOpenings : parks;
    if (availableOnly) return base;
    return [...base].sort((left, right) => {
      const availabilityOrder =
        Number(!left.has_availability) - Number(!right.has_availability);
      if (availabilityOrder !== 0) return availabilityOrder;
      return (
        (left.drive_minutes_from_94041 ?? 999) -
        (right.drive_minutes_from_94041 ?? 999)
      );
    });
  }, [availableOnly, withOpenings, parks]);

  const savePreferences = useMutation({
    mutationFn: (body: Partial<Preferences>) => api.savePreferences(body),
    onSuccess: () => {
      setDraft(null);
      void queryClient.invalidateQueries({ queryKey: ["preferences"] });
      void queryClient.invalidateQueries({ queryKey: ["inventory"] });
      void queryClient.invalidateQueries({ queryKey: ["recommendations"] });
      void queryClient.invalidateQueries({ queryKey: ["commandCenter"] });
    },
  });
  const scan = useMutation({
    mutationFn: () => api.scan(),
    onSuccess: () => void queryClient.invalidateQueries(),
  });
  const refreshAuth = useMutation({
    mutationFn: api.authRefresh,
    onSuccess: () => void queryClient.invalidateQueries(),
  });
  const verifyReserveAmericaAlerts = useMutation({
    mutationFn: api.verifyReserveAmericaAlerts,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["campgrounds"] });
      void queryClient.invalidateQueries({ queryKey: ["commandCenter"] });
    },
  });
  const createPrivateCheck = useMutation({
    mutationFn: (campground: Campground) =>
      api.createHumanAction({
        provider: campground.provider,
        campground_external_id: campground.external_id,
        campground_name: campground.campground_name,
        action_type: "private_inventory_check",
        title: `Inspect ${campground.campground_name} availability`,
        detail:
          "Open the signed-in official availability page and inspect inventory yourself. Sign in only if the provider says the saved session expired. This is a manual check, not an account warning.",
        action_url:
          campground.solve_url || campground.recovery_url || campground.booking_url,
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries();
      window.requestAnimationFrame(() => {
        document.getElementById("system-private-check-card")?.scrollIntoView({
          behavior: "smooth",
          block: "center",
        });
      });
    },
  });
  const sendTestAlert = useMutation({ mutationFn: api.testAlert });
  const runDigest = useMutation({ mutationFn: api.digestNow });
  const dismissOpening = useMutation({
    mutationFn: async (opening: CommandCenterOpening) => {
      try {
        return await api.dismissEpisode(opening.opening_id, opening.episode_number);
      } catch {
        return api.dismiss(opening.opening_id);
      }
    },
    onMutate: (opening) => setLocallyDismissedKey(openingKey(opening)),
    onSuccess: () => void queryClient.invalidateQueries(),
    onError: () => setLocallyDismissedKey(null),
  });
  const completeAction = useMutation({
    mutationFn: async (action: CommandHumanAction) => {
      if (!action.legacy) return api.completeHumanAction(action.id);
      const externalId = legacyActionExternalId(action);
      const response = await fetch(
        `/api/action-needed/${encodeURIComponent(action.provider)}/${encodeURIComponent(externalId)}/mark-solved`,
        { method: "POST" }
      );
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },
    onSuccess: () => void queryClient.invalidateQueries(),
  });

  const setPreference = <Key extends keyof Preferences>(
    key: Key,
    value: Preferences[Key]
  ) => {
    setDraft((current) => ({ ...(current ?? preferences.data ?? {}), [key]: value }));
  };

  const sendChat = async () => {
    const question = chatInput.trim();
    if (!question || chatBusy) return;
    setChatInput("");
    const history = [...chatMessages, { role: "user" as const, content: question }];
    setChatMessages(history);
    setChatBusy(true);
    setChatMeta("");
    try {
      const result = await api.chat(
        question,
        history.slice(-6).map((message) => ({
          role: message.role,
          content: message.content,
        }))
      );
      setChatMessages((messages) => [
        ...messages,
        { role: "assistant", content: result.reply || result.error || "No answer returned." },
      ]);
      if (result.usage?.total_tokens != null) {
        setChatMeta(
          `${result.model || "model"} · ${result.usage.total_tokens} tokens${result.ok ? "" : " · error"}`
        );
      } else if (!result.ok) {
        setChatMeta(result.error || "Chat error");
      }
    } catch (error) {
      setChatMessages((messages) => [
        ...messages,
        {
          role: "assistant",
          content: `Chat failed: ${error instanceof Error ? error.message : String(error)}`,
        },
      ]);
    } finally {
      setChatBusy(false);
    }
  };

  const goBrowseRanked = () => {
    setViewMode("ranked");
    setActiveTab("browse");
  };

  const startAction = (action: CommandHumanAction) => {
    if (!action.legacy) {
      void api.startHumanAction(action.id).catch(() => undefined);
    }
  };

  const bestParks = bestSites.data?.parks ?? [];
  const bestAvailableCount = bestSites.data?.available_ranked_sites ?? 0;
  const bestTotalCount = bestSites.data?.total_ranked_sites ?? 0;

  // Best Sites knows the owner's rank for a site; Browse inventory knows the
  // provider's campsite id. Both derive rank from the same backend preference
  // table, so rank is the join that recovers the id a re-check needs.
  const bestSiteIdentities = useMemo(() => {
    const byRank = new Map<string, SiteIdentity>();
    for (const park of parks) {
      const externalId = park.campground_external_id;
      if (!externalId) continue;
      for (const site of park.sites) {
        if (site.owner_rank == null || !site.campsite_id) continue;
        const key = siteIdentityKey(park.provider, externalId, site.owner_rank);
        if (byRank.has(key)) continue;
        byRank.set(key, {
          campsite_id: site.campsite_id,
          campsite_name: site.campsite_name || site.campsite_id,
        });
      }
    }
    return byRank;
  }, [parks]);

  const tabItems: Array<{ id: AppTab; label: string; count?: number }> = [
    { id: "now", label: "Now" },
    { id: "best", label: "Best Sites", count: bestAvailableCount || undefined },
    { id: "browse", label: "Browse", count: totalOpenSites || undefined },
    // Zero is worth showing here: it means no area in range permits a fire.
    { id: "dispersed", label: "Dispersed", count: dispersed.data?.fire_allowed_count },
    { id: "system", label: "System", count: commandActionCount || undefined },
  ];
  const verificationTokenForAction =
    primaryHumanAction &&
    verificationDeepLink &&
    String(primaryHumanAction.id) === verificationDeepLink.actionId
      ? verificationDeepLink.token
      : null;
  const openCurrentStatus = () => {
    setActiveTab("now");
    setNow(Date.now());
    window.scrollTo({ top: 0, behavior: "smooth" });
    void queryClient.invalidateQueries({ queryKey: ["commandCenter"] });
    void queryClient.invalidateQueries({ queryKey: ["health"] });
  };

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-header__inner">
          <div className="brand">
            <button
              type="button"
              className="brand__mark"
              aria-label="Open current campsite status"
              title="Open current status"
              onClick={openCurrentStatus}
            >
              CW
            </button>
            <div>
              <h1>Campsite Watch</h1>
              <p>Mountain View · fast cancellation decisions</p>
            </div>
          </div>
          <nav className="app-tabs" role="tablist" aria-label="Dashboard sections">
            {tabItems.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.id}
                aria-controls={`${tab.id}-panel`}
                className={activeTab === tab.id ? "app-tab app-tab--active" : "app-tab"}
                onClick={() => setActiveTab(tab.id)}
              >
                {tab.label}
                {tab.count != null && <span>{tab.count}</span>}
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="app-main">
        {activeTab === "now" && (
          <section id="now-panel" role="tabpanel" aria-label="Current status" className="now-page">
            <WatcherBar watcher={center.watcher} sourceIsFallback={sourceIsFallback} />
            <div className="now-page__stage">
              {commandCenter.isLoading && health.isLoading && !visibleOpening ? (
                <div className="loading-state" role="status">Checking watcher and availability…</div>
              ) : visibleOpening ? (
                <OpeningHero
                  opening={visibleOpening}
                  otherCount={center.other_match_count}
                  scanInProgress={scanning}
                  nextCheckAt={center.watcher.next_check_at}
                  onBrowse={goBrowseRanked}
                  onDismiss={() => dismissOpening.mutate(visibleOpening)}
                  dismissing={dismissOpening.isPending}
                />
              ) : primaryHumanAction ? (
                <HumanActionCard
                  action={primaryHumanAction}
                  onStart={() => startAction(primaryHumanAction)}
                  onComplete={() => completeAction.mutate(primaryHumanAction)}
                  completing={completeAction.isPending}
                  inlineBrowser={!primaryHumanAction.legacy}
                  verificationToken={verificationTokenForAction}
                  onBrowserFinished={() => void queryClient.invalidateQueries()}
                />
              ) : center.release_candidate ? (
                <ReleaseCard release={center.release_candidate} now={now} />
              ) : primaryOfficialAlertAction ? (
                <OfficialAlertActionCard
                  action={primaryOfficialAlertAction}
                  position={1}
                  total={officialAlertActions.length}
                  verifying={verifyReserveAmericaAlerts.isPending}
                  verificationError={
                    verifyReserveAmericaAlerts.error instanceof Error
                      ? verifyReserveAmericaAlerts.error.message
                      : null
                  }
                  onVerify={() => verifyReserveAmericaAlerts.mutate()}
                />
              ) : (
                <CalmWatcher
                  watcher={center.watcher}
                  scanning={scanning}
                  onBrowse={() => setActiveTab("browse")}
                />
              )}
            </div>

            {visibleOpening && commandActionCount > 0 && (
              <button
                type="button"
                className="now-page__action-strip"
                onClick={() => {
                  setActiveTab("system");
                }}
              >
                <span>Also needs attention</span>
                <strong>
                  {commandActionCount} action{commandActionCount === 1 ? "" : "s"} waiting
                </strong>
                <span aria-hidden="true">View →</span>
              </button>
            )}
          </section>
        )}

        {activeTab === "best" && (
          <section
            id="best-panel"
            role="tabpanel"
            aria-label="Best sites"
            className="best-page"
          >
            <div className="section-heading">
              <div>
                <p className="section-heading__eyebrow">HAND-RANKED SITES</p>
                <h2>Best sites</h2>
                <p>{bestSitesStatusLine(bestAvailableCount, bestTotalCount)}</p>
              </div>
            </div>

            {bestSites.isLoading ? (
              <div className="loading-state" role="status">Checking your ranked sites…</div>
            ) : bestSites.isError ? (
              <div className="empty-result">
                The ranked-site list could not be loaded.
                {bestSites.error instanceof Error && <code>{bestSites.error.message}</code>}
              </div>
            ) : bestParks.length === 0 ? (
              <div className="empty-result">
                No monitored campground has ranked sites yet.
              </div>
            ) : (
              <div className="best-park-list">
                {bestParks.map((park) => (
                  <BestParkCard
                    key={`${park.provider}-${park.campground_external_id}`}
                    park={park}
                    identities={bestSiteIdentities}
                  />
                ))}
              </div>
            )}
          </section>
        )}

        {activeTab === "browse" && (
          <section id="browse-panel" role="tabpanel" aria-label="Browse campsites" className="browse-page">
            <div className="section-heading">
              <div>
                <p className="section-heading__eyebrow">
                  {livePolling ? "CURRENT INVENTORY" : "SAVED INVENTORY"}
                </p>
                <h2>Browse every monitored park</h2>
                <p>
                  {withOpenings.length} park{withOpenings.length === 1 ? "" : "s"} with{" "}
                  {totalOpenSites} matching site{totalOpenSites === 1 ? "" : "s"}.
                </p>
              </div>
              <button
                type="button"
                className="secondary-action"
                onClick={() => setShowChat((shown) => !shown)}
              >
                {showChat ? "Close campsite assistant" : "Ask about these sites"}
              </button>
            </div>

            {showChat && (
              <section className="chat-panel" aria-label="Campsite assistant">
                <div className="chat-panel__heading">
                  <div>
                    <strong>Ask over {livePolling ? "current" : "saved"} inventory</strong>
                    <span>
                      {chatStatus.data?.configured
                        ? chatStatus.data.model
                        : "OpenAI is not configured"}
                    </span>
                  </div>
                  <div className="chat-suggestions" aria-label="Example questions">
                    {[
                      "Redwoods Fri–Sun under 60 min?",
                      "Soonest Saturday night?",
                      "Which sites have fire rings?",
                    ].map((example) => (
                      <button key={example} type="button" onClick={() => setChatInput(example)}>
                        {example}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="chat-messages">
                  {chatMessages.length === 0 && (
                    <p>Ask a direct question. Answers use dashboard inventory and never book for you.</p>
                  )}
                  {chatMessages.map((message, index) => (
                    <div
                      key={`${message.role}-${index}`}
                      className={`chat-message chat-message--${message.role}`}
                    >
                      {message.content}
                    </div>
                  ))}
                  {chatBusy && <div className="chat-message">Checking inventory…</div>}
                  <div ref={chatEndRef} />
                </div>
                <form
                  className="chat-form"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void sendChat();
                  }}
                >
                  <label className="sr-only" htmlFor="chat-question">Question</label>
                  <input
                    id="chat-question"
                    value={chatInput}
                    onChange={(event) => setChatInput(event.target.value)}
                    placeholder="Ask about dates, drive time, sites, or fire rings"
                    disabled={chatBusy || chatStatus.data?.configured === false}
                  />
                  <button
                    type="submit"
                    className="primary-action"
                    disabled={
                      chatBusy || !chatInput.trim() || chatStatus.data?.configured === false
                    }
                  >
                    Ask
                  </button>
                </form>
                {chatMeta && <div className="chat-meta">{chatMeta}</div>}
              </section>
            )}

            <div className="browse-toolbar">
              <div className="segmented-control" aria-label="Browse mode">
                {[
                  ["parks", "By park"],
                  ["soonest", "Soonest dates"],
                  ["ranked", "Recommended"],
                ].map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    className={viewMode === id ? "segmented-control__active" : ""}
                    onClick={() => setViewMode(id as BrowseMode)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <label className="check-control">
                <input
                  type="checkbox"
                  checked={availableOnly}
                  onChange={(event) => setAvailableOnly(event.target.checked)}
                />
                Parks with matches only
              </label>
            </div>

            {form && (
              <section className="filter-panel" aria-label="Trip filters">
                <div className="filter-panel__quick">
                  {[
                    ["monitor_1_night", "1 night"],
                    ["monitor_2_night", "2 nights"],
                    ["monitor_3_night", "3 nights"],
                    ["prefer_redwoods", "Redwoods"],
                    ["prefer_shaded", "Shaded"],
                    ["prefer_fire_ring", "Fire ring"],
                  ].map(([key, label]) => (
                    <label key={key} className="check-control">
                      <input
                        type="checkbox"
                        checked={Boolean(form[key as keyof Preferences])}
                        onChange={(event) =>
                          setPreference(
                            key as keyof Preferences,
                            event.target.checked as never
                          )
                        }
                      />
                      {label}
                    </label>
                  ))}
                  <label className="number-control">
                    <span>Max drive</span>
                    <input
                      type="number"
                      min={1}
                      value={form.max_drive_minutes ?? 90}
                      onChange={(event) =>
                        setPreference("max_drive_minutes", Number(event.target.value))
                      }
                    />
                    <span>min</span>
                  </label>
                </div>
                <div className="filter-panel__actions">
                  <button
                    type="button"
                    className="secondary-action"
                    onClick={() => setShowCriteria((shown) => !shown)}
                  >
                    {showCriteria ? "Hide detailed criteria" : "Detailed criteria"}
                  </button>
                  <button
                    type="button"
                    className="primary-action"
                    onClick={() => savePreferences.mutate(form)}
                    disabled={savePreferences.isPending}
                  >
                    {savePreferences.isPending ? "Saving…" : "Save filters"}
                  </button>
                </div>
                {showCriteria && (
                  <div className="filter-panel__details">
                    {[
                      "prefer_saturday_night",
                      "prefer_fri_sun",
                      "prefer_drive_in",
                      "walk_in_allowed",
                      "exclude_group",
                      "exclude_bike_only",
                      "exclude_rv_only",
                      "exclude_cabin",
                      "alert_on_new_opening",
                      "alert_on_connection_break",
                      "monitor_anytime_booking",
                    ].map((key) => (
                      <label key={key} className="check-control">
                        <input
                          type="checkbox"
                          checked={Boolean(form[key as keyof Preferences])}
                          onChange={(event) =>
                            setPreference(
                              key as keyof Preferences,
                              event.target.checked as never
                            )
                          }
                        />
                        {key.replaceAll("_", " ")}
                      </label>
                    ))}
                  </div>
                )}
              </section>
            )}

            <label className="mobile-park-select">
              <span>Jump to park</span>
              <select
                value={selectedPark}
                onChange={(event) => {
                  setSelectedPark(event.target.value);
                  setOpenParkName(event.target.value);
                  setViewMode("parks");
                }}
              >
                {listParks.map((park) => (
                  <option value={park.campground_name} key={`${park.provider}-${park.campground_name}`}>
                    {park.campground_name}
                    {park.has_availability ? ` — ${park.site_count} matching` : ""}
                  </option>
                ))}
              </select>
            </label>

            <div className="browse-workspace">
              <aside className="park-list" aria-label="Monitored parks">
                <div className="park-list__heading">Open parks first</div>
                {listParks.map((park) => {
                  const active = park.campground_name === selectedPark;
                  const hasAvailability = park.has_availability && park.site_count > 0;
                  const scanningPark =
                    scanning &&
                    (activity.data?.current_park === park.campground_name ||
                      activeParks.includes(park.campground_name));
                  const state = scanningPark
                    ? "scanning"
                    : park.action_needed
                      ? "action"
                      : park.connection_state || "unknown";
                  return (
                    <button
                      key={`${park.provider}-${park.campground_name}`}
                      type="button"
                      className={`park-list__item ${active ? "park-list__item--active" : ""}`}
                      onClick={() => {
                        setViewMode("parks");
                        setSelectedPark(park.campground_name);
                        setOpenParkName(park.campground_name);
                      }}
                    >
                      <span className={`park-state park-state--${state}`} aria-hidden="true" />
                      <span>
                        <strong>{park.campground_name}</strong>
                        <small>
                          {park.drive_minutes_from_94041 ?? "?"} min ·{" "}
                          {hasAvailability
                            ? `${park.site_count} ${livePolling ? "open" : "recorded"}`
                            : "no match"}
                        </small>
                      </span>
                    </button>
                  );
                })}
              </aside>

              <div className="browse-results">
                {(viewMode === "soonest" || viewMode === "ranked") && (
                  <OpeningList
                    title={viewMode === "soonest" ? "Soonest availability" : "Recommended stays"}
                    note={
                      recommendations.data?.note ||
                      (viewMode === "soonest"
                        ? "Closest arrival first."
                        : "Best fit for saved preferences first.")
                    }
                    openings={viewMode === "soonest" ? soonest : ranked}
                    livePolling={livePolling}
                    onPark={(name) => {
                      setSelectedPark(name);
                      setOpenParkName(name);
                      setViewMode("parks");
                    }}
                  />
                )}

                {viewMode === "parks" &&
                  (narrowLayout ? (
                    <div className="park-block-list" aria-label="Campgrounds">
                      {listParks.length === 0 ? (
                        <div className="empty-result">No monitored parks to show yet.</div>
                      ) : (
                        listParks.map((park) => (
                          <ParkBlock
                            key={`${park.provider}-${park.campground_name}`}
                            park={park}
                            livePolling={livePolling}
                            compact
                            expanded={openParkName === park.campground_name}
                            onToggle={() => {
                              setSelectedPark(park.campground_name);
                              setOpenParkName((current) =>
                                current === park.campground_name ? "" : park.campground_name
                              );
                            }}
                            alternative={withOpenings[0]}
                            onAlternative={(name) => {
                              setSelectedPark(name);
                              setOpenParkName(name);
                            }}
                          />
                        ))
                      )}
                    </div>
                  ) : (
                    <ParkDetail
                      park={parkView}
                      livePolling={livePolling}
                      alternative={withOpenings[0]}
                      onAlternative={(name) => setSelectedPark(name)}
                    />
                  ))}
              </div>
            </div>
          </section>
        )}

        {activeTab === "dispersed" && (
          <DispersedPanel
            data={dispersed.data}
            isLoading={dispersed.isLoading}
            isError={dispersed.isError}
            error={dispersed.error}
            maxDriveHours={dispersedRadius}
            onChangeMaxDriveHours={setDispersedRadius}
          />
        )}

        {activeTab === "system" && (
          <section id="system-panel" role="tabpanel" aria-label="System operations" className="system-page">
            <div className="section-heading">
              <div>
                <p className="section-heading__eyebrow">OPERATIONS</p>
                <h2>Trust, recovery, and diagnostics</h2>
                <p>Technical detail lives here so the booking screen stays fast.</p>
              </div>
            </div>

            <div className="system-summary">
              <SystemStat
                label="Watcher"
                value={center.watcher.label}
                detail={`Last success ${relativeAge(center.watcher.last_success_at)}`}
                tone={watcherTone(center.watcher.state)}
              />
              <SystemStat
                label="Coverage"
                value={campgrounds.data ? `${liveParkCount} parks live` : "Loading"}
                detail={`${alertSetupCount} alert setup · ${humanOnlyCount} human-only`}
                tone={liveParkCount > 0 ? "good" : "warn"}
              />
              <SystemStat
                label="Telegram"
                value={center.watcher.telegram_ready ? "Ready" : "Not confirmed"}
                detail={`${health.data?.alerts_total ?? alerts.data?.length ?? 0} alert records`}
                tone={center.watcher.telegram_ready ? "good" : "neutral"}
              />
              <SystemStat
                label="Schedule"
                value={center.watcher.cadence_mode || "Loading"}
                detail={
                  center.watcher.next_check_at
                    ? `Next ${displayMoment(center.watcher.next_check_at)}`
                    : "No next check reported"
                }
                tone="neutral"
              />
            </div>

            {commandActions.length > 0 && (
              <section className="system-section" id="system-action-card" tabIndex={-1}>
                <div className="system-section__heading">
                  <div>
                    <p>ACTION NEEDED</p>
                    <h3>
                      {commandActions.length} owner action
                      {commandActions.length === 1 ? "" : "s"}
                    </h3>
                  </div>
                </div>
                <div className="system-action-queue">
                  {humanActions.map((action) => (
                    <HumanActionCard
                      key={String(action.id)}
                      action={action}
                      onStart={() => startAction(action)}
                      onComplete={() => completeAction.mutate(action)}
                      completing={
                        completeAction.isPending &&
                        String(completeAction.variables?.id) === String(action.id)
                      }
                      inlineBrowser={!action.legacy}
                      verificationToken={
                        verificationDeepLink &&
                        String(action.id) === verificationDeepLink.actionId
                          ? verificationDeepLink.token
                          : null
                      }
                      onBrowserFinished={() => void queryClient.invalidateQueries()}
                    />
                  ))}
                  {officialAlertActions.map((action, index) => (
                    <OfficialAlertActionCard
                      key={String(action.id)}
                      action={action}
                      position={index + 1}
                      total={officialAlertActions.length}
                      verifying={verifyReserveAmericaAlerts.isPending}
                      verificationError={
                        verifyReserveAmericaAlerts.error instanceof Error
                          ? verifyReserveAmericaAlerts.error.message
                          : null
                      }
                      onVerify={() => verifyReserveAmericaAlerts.mutate()}
                    />
                  ))}
                </div>
              </section>
            )}

            {privateChecks.length > 0 && (
              <section
                className="system-section"
                id="system-private-check-card"
                tabIndex={-1}
              >
                <div className="system-section__heading">
                  <div>
                    <p>PRIVATE CHECKS — OPTIONAL</p>
                    <h3>
                      {privateChecks.length} manual inspection
                      {privateChecks.length === 1 ? "" : "s"} you opened
                    </h3>
                  </div>
                  <span>Not login failures</span>
                </div>
                <div className="system-action-queue">
                  {privateChecks.map((action) => (
                    <HumanActionCard
                      key={String(action.id)}
                      action={action}
                      onStart={() => startAction(action)}
                      onComplete={() => completeAction.mutate(action)}
                      completing={
                        completeAction.isPending &&
                        String(completeAction.variables?.id) === String(action.id)
                      }
                      inlineBrowser={!action.legacy}
                      verificationToken={null}
                      onBrowserFinished={() => void queryClient.invalidateQueries()}
                    />
                  ))}
                </div>
              </section>
            )}

            <section className="system-section">
              <div className="system-section__heading">
                <div>
                  <p>MANUAL CONTROLS</p>
                  <h3>Run an operation</h3>
                </div>
              </div>
              <div className="operation-buttons">
                <button
                  type="button"
                  className="primary-action"
                  onClick={() => scan.mutate()}
                  disabled={scan.isPending || scanning || !livePolling}
                  title={
                    livePolling
                      ? "Start a full provider scan"
                      : "Live polling is not enabled for permitted providers."
                  }
                >
                  {scan.isPending || scanning ? `Scanning ${progress}%…` : "Scan now"}
                </button>
                <button
                  type="button"
                  className="secondary-action"
                  onClick={() => refreshAuth.mutate()}
                  disabled={refreshAuth.isPending}
                >
                  {refreshAuth.isPending ? "Checking sign-ins…" : "Check sign-ins"}
                </button>
                <button
                  type="button"
                  className="secondary-action"
                  onClick={() => sendTestAlert.mutate()}
                  disabled={sendTestAlert.isPending}
                >
                  {sendTestAlert.isPending ? "Sending…" : "Send Telegram test"}
                </button>
                <button
                  type="button"
                  className="secondary-action"
                  onClick={() => runDigest.mutate()}
                  disabled={runDigest.isPending}
                >
                  {runDigest.isPending ? "Preparing…" : "Send digest now"}
                </button>
              </div>
              {!livePolling && (
                <p className="operation-note">
                  Manual scan is disabled because no permitted live provider feed is enabled.
                </p>
              )}
              {(scan.isError || refreshAuth.isError || sendTestAlert.isError || runDigest.isError) && (
                <p className="operation-error" role="alert">
                  The last operation failed. See the activity log below for the provider response.
                </p>
              )}
            </section>

            <section className="system-section">
              <div className="system-section__heading">
                <div>
                  <p>PROVIDERS</p>
                  <h3>What is monitored and what you need to do</h3>
                </div>
                <span>{campgrounds.data?.length ?? 0} parks</span>
              </div>
              <ProviderTable
                campgrounds={campgrounds.data ?? []}
                auth={authStatus.data?.providers}
                onVerifyReserveAmerica={() => verifyReserveAmericaAlerts.mutate()}
                onStartPrivateCheck={(campground) => createPrivateCheck.mutate(campground)}
                officialAlertBusy={verifyReserveAmericaAlerts.isPending}
                privateCheckBusyId={
                  createPrivateCheck.isPending
                    ? createPrivateCheck.variables?.external_id ?? null
                    : null
                }
                error={
                  verifyReserveAmericaAlerts.error ||
                  createPrivateCheck.error ||
                  (campgrounds.error instanceof Error ? campgrounds.error : null)
                }
              />
            </section>

            <section className="system-grid">
              <div className="system-section system-section--log">
                <div className="system-section__heading system-section__heading--dark">
                  <div>
                    <p>LIVE ACTIVITY</p>
                    <h3>{scanning ? (stuck ? "Possible stalled scan" : "Scan working") : "Watcher log"}</h3>
                  </div>
                  <span>{scanning ? `${progress}%` : "idle"}</span>
                </div>
                <div className="activity-log" ref={logRef}>
                  {lines.length === 0 && (
                    <p>// No activity yet. Wait for the scheduler or run a permitted scan.</p>
                  )}
                  {lines.map((line, index) => (
                    <div className={`activity-line activity-line--${line.level}`} key={`${line.ts}-${index}`}>
                      <time>{(line.ts || "").slice(11, 19)}</time>
                      <span>{line.message}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="system-section">
                <div className="system-section__heading">
                  <div>
                    <p>DELIVERY</p>
                    <h3>Recent alerts</h3>
                  </div>
                </div>
                <div className="alert-list">
                  {(alerts.data ?? []).length === 0 ? (
                    <p>No alerts recorded yet.</p>
                  ) : (
                    (alerts.data ?? []).slice(0, 12).map((alert) => (
                      <div className="alert-list__item" key={alert.id}>
                        <span className={alert.success ? "delivery delivery--ok" : "delivery delivery--failed"}>
                          {alert.success ? "sent" : "failed"}
                        </span>
                        <div>
                          <strong>{alert.subject}</strong>
                          <small>{alert.channel} · {displayMoment(alert.created_at)}</small>
                          {alert.error && <small className="alert-list__error">{alert.error}</small>}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </section>

            {commandCenter.isError && (
              <div className="compatibility-note">
                The new command-center endpoint is unavailable, so this screen is using existing
                health, recommendation, and action endpoints. Browse still works; release countdowns
                and episode-aware state need the command-center API.
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}

function OpeningList({
  title,
  note,
  openings,
  livePolling,
  onPark,
}: {
  title: string;
  note: string;
  openings: Opening[];
  livePolling: boolean;
  onPark: (name: string) => void;
}) {
  return (
    <section aria-labelledby="opening-list-title">
      <div className="results-heading">
        <div>
          <h3 id="opening-list-title">{title}</h3>
          <p>{note}</p>
        </div>
        <span>{openings.length} result{openings.length === 1 ? "" : "s"}</span>
      </div>
      {openings.length === 0 ? (
        <div className="empty-result">
          {livePolling
            ? "No matching opening is available in this view."
            : "No saved opening matches this view. Live polling is not enabled."}
        </div>
      ) : (
        <div className="opening-list">
          {openings.map((opening) => (
            <article className="opening-row" key={opening.fingerprint || opening.id}>
              <div>
                <p>{opening.park_name}</p>
                <h4>
                  {opening.catalog_campground_name || opening.campground_name} ·{" "}
                  {opening.campsite_name}
                </h4>
                {opening.facility_name &&
                  opening.facility_name !==
                    (opening.catalog_campground_name || opening.campground_name) && (
                    <small>{opening.facility_name}</small>
                  )}
                <div className="opening-row__facts">
                  <span>{opening.start_date} → {opening.end_date}</span>
                  <span>{opening.nights} night{opening.nights === 1 ? "" : "s"}</span>
                  <span>{opening.drive_minutes_from_94041 ?? "?"} min</span>
                  <span>Score {Math.round(opening.rank_score)}</span>
                </div>
                {opening.rank_reason && <small>{opening.rank_reason}</small>}
              </div>
              <div className="opening-row__actions">
                <button
                  type="button"
                  className="text-action"
                  onClick={() =>
                    onPark(opening.catalog_campground_name || opening.campground_name)
                  }
                >
                  View park
                </button>
                <a className="primary-action" href={opening.booking_url} target="_blank" rel="noreferrer">
                  Book ↗
                </a>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

/** A site as the provider identifies it, which is what /openings/recheck matches on. */
export type SiteIdentity = {
  campsite_id: string;
  campsite_name: string;
};

export function siteIdentityKey(
  provider: string,
  campgroundExternalId: string,
  rank: number
): string {
  return `${provider}|${campgroundExternalId}|${rank}`;
}

/**
 * Build a re-check request, or null when the provider's site id is unknown.
 *
 * The Best Sites payload carries only the owner's shorthand token ("3"), while
 * the endpoint fingerprints on the provider's id ("10067349"). Sending the
 * token would match no opening and come back as a confident "gone", so a stay
 * with no resolved identity simply gets no re-check button.
 */
export function recheckTarget(
  provider: string,
  campgroundExternalId: string,
  identity: SiteIdentity | null | undefined,
  stay: { start_date: string; end_date: string }
): OpeningRecheckBody | null {
  if (!provider || !campgroundExternalId) return null;
  const campsiteId = identity?.campsite_id?.trim();
  const campsiteName = identity?.campsite_name?.trim();
  if (!campsiteId && !campsiteName) return null;
  return {
    provider,
    campground_external_id: campgroundExternalId,
    campsite_id: campsiteId || "",
    campsite_name: campsiteName || campsiteId || "",
    start_date: stay.start_date,
    end_date: stay.end_date,
  };
}

/**
 * One stay's Book link plus a live re-check, for both Browse and Best Sites.
 *
 * Cancellation inventory turns over between scans, so the owner can ask the
 * provider about this exact site and these exact nights before tapping Book.
 * `target` is null when the provider's own campsite id is unknown; the endpoint
 * matches on that id, so a guess would report a real opening as gone.
 */
function StayBooking({
  target,
  bookingUrl,
  bookClassName,
  bookTitle,
  bookAriaLabel,
  layout,
}: {
  target: OpeningRecheckBody | null;
  bookingUrl: string;
  bookClassName: string;
  bookTitle?: string;
  bookAriaLabel?: string;
  layout: "row" | "stacked";
}) {
  const recheck = useMutation({
    mutationFn: (body: OpeningRecheckBody) => api.recheckOpening(body),
  });

  const presentation = recheck.data ? presentRecheckResult(recheck.data) : null;
  const stale = presentation?.stale === true;
  const href = presentation?.bookingUrl || bookingUrl;
  const note = recheck.isPending
    ? { tone: "pending", message: "Checking the provider · up to a minute" }
    : recheck.isError
      ? {
          tone: "unknown",
          message:
            recheck.error instanceof Error
              ? recheck.error.message
              : "The live check could not run just now.",
        }
      : presentation
        ? { tone: presentation.tone, message: presentation.message }
        : null;

  return (
    <div className={`stay-actions stay-actions--${layout}`}>
      <div className="stay-actions__buttons">
        <a
          className={`${bookClassName}${stale ? " stay-book--stale" : ""}`}
          href={href}
          target="_blank"
          rel="noreferrer"
          title={
            stale
              ? "The last live check found this stay gone. Confirm on the provider page."
              : bookTitle
          }
          aria-label={bookAriaLabel}
        >
          Book ↗
        </a>
        {target && (
          <button
            type="button"
            className="stay-check"
            onClick={() => recheck.mutate(target)}
            disabled={recheck.isPending}
            aria-label={`Re-check ${target.campsite_name} for ${target.start_date} to ${target.end_date}`}
          >
            {recheck.isPending ? "Checking…" : "↻ Check"}
          </button>
        )}
      </div>
      {note && (
        <p
          className={`stay-check__result stay-check__result--${note.tone}`}
          role="status"
          aria-live="polite"
        >
          {note.message}
        </p>
      )}
    </div>
  );
}

function BestSiteRow({
  site,
  provider,
  campgroundExternalId,
  identity,
}: {
  site: BestSite;
  provider: string;
  campgroundExternalId: string;
  identity: SiteIdentity | null;
}) {
  const badge = ownerPickBadge(site.rank, false);

  if (!site.available) {
    return (
      <div className="best-site best-site--closed">
        {badge && (
          <span className={`owner-badge owner-badge--${badge.tone}`}>{badge.label}</span>
        )}
        <span className="best-site__name">Site {site.site}</span>
        <span className="best-site__next">{bestSiteNextFreeLabel(site.next_available)}</span>
      </div>
    );
  }

  return (
    <article className="best-site best-site--available">
      <div className="best-site__heading">
        {badge && (
          <span className={`owner-badge owner-badge--${badge.tone}`}>{badge.label}</span>
        )}
        <h4>Site {site.site}</h4>
      </div>
      <div className="best-site__stays">
        {site.stays.map((stay, index) => (
          <div className="best-stay" key={`${stay.start_date}-${stay.end_date}-${index}`}>
            <strong>{bestStayLabel(stay)}</strong>
            <StayBooking
              layout="stacked"
              target={recheckTarget(provider, campgroundExternalId, identity, stay)}
              bookingUrl={stay.booking_url}
              bookClassName={index === 0 ? "primary-action" : "secondary-action"}
              bookAriaLabel={`Book site ${site.site}, ${bestStayLabel(stay)}`}
            />
          </div>
        ))}
      </div>
    </article>
  );
}

function BestParkCard({
  park,
  identities,
}: {
  park: BestSitePark;
  identities: Map<string, SiteIdentity>;
}) {
  const hasAvailability = park.available_count > 0;
  // A park with nothing open stays folded away; one that opens up unfolds itself.
  const [expanded, setExpanded] = useState(hasAvailability);

  useEffect(() => {
    setExpanded(hasAvailability);
  }, [hasAvailability]);

  const panelId = `best-park-${park.provider}-${park.campground_external_id}`;
  const connectionWarning =
    park.connection_state && park.connection_state !== "up"
      ? `Watcher connection ${park.connection_state} · this list may be out of date`
      : null;

  return (
    <section className={`best-park${hasAvailability ? " best-park--open" : ""}`}>
      <button
        type="button"
        className="best-park__summary"
        aria-expanded={expanded}
        aria-controls={panelId}
        onClick={() => setExpanded((shown) => !shown)}
      >
        <span className="best-park__summary-main">
          <strong>{park.campground_name}</strong>
          <small>
            {park.drive_minutes ?? "?"} min ·{" "}
            {bestParkOpenLabel(park.available_count, park.sites.length)}
          </small>
        </span>
        <span className="best-park__chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
      </button>

      {park.summary && <p className="best-park__note">{park.summary}</p>}
      {park.avoid.length > 0 && (
        <p className="best-park__warn">Avoid: {park.avoid.join(", ")}</p>
      )}
      {connectionWarning && <p className="best-park__warn">{connectionWarning}</p>}

      {expanded && (
        <div className="best-site-list" id={panelId}>
          {park.sites.map((site) => (
            <BestSiteRow
              key={`${site.rank}-${site.site}`}
              site={site}
              provider={park.provider}
              campgroundExternalId={park.campground_external_id}
              identity={
                identities.get(
                  siteIdentityKey(park.provider, park.campground_external_id, site.rank)
                ) ?? null
              }
            />
          ))}
        </div>
      )}
    </section>
  );
}

function OwnerPickStrip({ picks }: { picks: OwnerPicks }) {
  const order = picks.pick_order || [];
  const avoid = picks.avoid || [];
  const summary = picks.summary || "";
  if (!order.length && !avoid.length && !summary) return null;

  return (
    <div className="owner-picks">
      {order.length > 0 && (
        <p className="owner-picks__order">
          <span className="owner-picks__label">📌 Pick order</span>
          <span className="owner-picks__sequence">{order.join(" → ")}</span>
        </p>
      )}
      {summary && <p className="owner-picks__summary">{summary}</p>}
      {avoid.length > 0 && (
        <p className="owner-picks__avoid">Avoid: {avoid.join(", ")}</p>
      )}
    </div>
  );
}

type ParkSite = ParkInventory["sites"][number];

function SiteCard({
  site,
  parkBookingUrl,
  parkCampgroundName,
  parkProvider,
  parkExternalId,
  compact,
  defaultStaysOpen,
}: {
  site: ParkSite;
  parkBookingUrl: string;
  parkCampgroundName: string;
  parkProvider: string;
  parkExternalId: string;
  compact: boolean;
  defaultStaysOpen: boolean;
}) {
  const badge = ownerPickBadge(site.owner_rank, site.owner_avoid);
  const [staysOpen, setStaysOpen] = useState(defaultStaysOpen);

  useEffect(() => {
    setStaysOpen(defaultStaysOpen);
  }, [defaultStaysOpen]);

  const open = !compact || staysOpen;
  const days = site.available_day_labels || site.available_days || [];
  const tags = site.tags || [];
  const accessLine = `${site.access || "Access unknown"}${
    site.has_fire_ring === true
      ? " · fire ring"
      : site.has_fire_ring === false
        ? " · no fire ring"
        : " · fire ring unknown"
  }`;
  const facility =
    site.facility_name && site.facility_name !== parkCampgroundName ? site.facility_name : null;

  const details = (
    <>
      {compact && (
        <>
          <p className="site-card__facts">
            {facility ? `${facility} · ${accessLine}` : accessLine}
          </p>
          {tags.length > 0 && (
            <div className="site-tags">
              {tags.map((tag) => <span key={tag}>{tag}</span>)}
            </div>
          )}
        </>
      )}
      {days.length > 0 && (
        <div className="available-days" aria-label="Available nights">
          {days.map((day) => <span key={day}>{day}</span>)}
        </div>
      )}
      <div className="stay-list">
        {site.stays.map((stay, index) => {
          const meta = stayMetaLine(stay.day_labels, stay.event_type);
          return (
            <div
              className={`stay-row${index === 0 ? " stay-row--first" : ""}`}
              key={`${stay.start_date}-${stay.end_date}-${index}`}
            >
              <div>
                <strong>
                  {stay.stay_label || `${stay.start_date} → ${stay.end_date} (${stay.nights}n)`}
                </strong>
                {meta && <span>{meta}</span>}
              </div>
              <StayBooking
                layout="row"
                target={recheckTarget(
                  parkProvider,
                  parkExternalId,
                  { campsite_id: site.campsite_id, campsite_name: site.campsite_name },
                  stay
                )}
                bookingUrl={stay.booking_url || parkBookingUrl}
                bookClassName={`stay-row__book ${
                  index === 0 ? "primary-action" : "secondary-action"
                }`}
                bookTitle={stay.booking_note || "Official booking"}
              />
            </div>
          );
        })}
      </div>
    </>
  );

  return (
    <article
      className={`site-card${badge ? ` site-card--${badge.tone}` : ""}${
        compact ? " site-card--compact" : ""
      }`}
    >
      {compact ? (
        <button
          type="button"
          className="site-card__summary"
          aria-expanded={staysOpen}
          onClick={() => setStaysOpen((shown) => !shown)}
        >
          <span className="site-card__summary-name">{site.campsite_name}</span>
          {badge && (
            <span className={`owner-badge owner-badge--${badge.tone}`}>{badge.label}</span>
          )}
          <span className="site-card__summary-count">{stayCountLabel(site.stays.length)}</span>
          <span className="site-card__chevron" aria-hidden="true">
            {staysOpen ? "▾" : "▸"}
          </span>
        </button>
      ) : (
        <div className="site-card__heading">
          <div>
            <h4>{site.campsite_name}</h4>
            {facility && <p>{facility}</p>}
            <p>{accessLine}</p>
          </div>
          <div className="site-tags">
            {badge && (
              <span className={`owner-badge owner-badge--${badge.tone}`}>{badge.label}</span>
            )}
            {tags.map((tag) => <span key={tag}>{tag}</span>)}
          </div>
        </div>
      )}

      {open && (compact ? <div className="site-card__body">{details}</div> : details)}
    </article>
  );
}

function ParkBlock({
  park,
  livePolling,
  compact,
  expanded,
  onToggle,
  alternative,
  onAlternative,
}: {
  park: ParkInventory;
  livePolling: boolean;
  compact: boolean;
  expanded: boolean;
  onToggle?: () => void;
  alternative: ParkInventory | undefined;
  onAlternative: (name: string) => void;
}) {
  const [showAllSites, setShowAllSites] = useState(!compact);

  useEffect(() => {
    setShowAllSites(!compact);
  }, [compact]);

  const summary = parkInventorySummary(park);
  const pickOrder = compactPickOrder(park.owner_picks);
  const shownSites = visibleSites(park.sites, showAllSites);
  const alternativeName =
    alternative && alternative.campground_name !== park.campground_name
      ? alternative.campground_name
      : null;

  const body = (
    <>
      {compact ? (
        <div className="park-block__actions">
          <a className="secondary-action" href={park.booking_url} target="_blank" rel="noreferrer">
            Official park page ↗
          </a>
          <small>
            {park.has_availability
              ? livePolling
                ? "Matching now"
                : "Last recorded as matching"
              : "No matching sites here."}
          </small>
          {!park.has_availability && alternativeName && (
            <button
              type="button"
              className="text-action"
              onClick={() => onAlternative(alternativeName)}
            >
              Try {alternativeName}
            </button>
          )}
        </div>
      ) : (
        <div className="park-detail__heading">
          <div>
            <p>{park.park_name}</p>
            <h3>{park.campground_name}</h3>
            <div>
              {park.drive_minutes_from_94041 ?? "?"} min from Mountain View ·{" "}
              {park.connection_state || "status unknown"} · last scan {park.last_scan_status || "—"}
            </div>
            {park.has_availability ? (
              <strong>
                {park.site_count} site{park.site_count === 1 ? "" : "s"}{" "}
                {livePolling ? "matching now" : "last recorded as matching"}
              </strong>
            ) : (
              <span>
                No matching sites here.
                {alternativeName && (
                  <>
                    {" "}
                    <button
                      type="button"
                      className="text-action"
                      onClick={() => onAlternative(alternativeName)}
                    >
                      Try {alternativeName}
                    </button>
                  </>
                )}
              </span>
            )}
          </div>
          <a className="secondary-action" href={park.booking_url} target="_blank" rel="noreferrer">
            Official park page ↗
          </a>
        </div>
      )}

      {park.owner_picks && <OwnerPickStrip picks={park.owner_picks} />}

      {!park.has_availability && (
        <div className="empty-result">
          {livePolling
            ? "This park remains monitored. A matching cancellation will appear on Now and Telegram."
            : "Live polling is not enabled; this is saved provider data."}
          {park.last_error && <code>{park.last_error}</code>}
        </div>
      )}

      <div className="site-list">
        {shownSites.map((site) => (
          <SiteCard
            key={site.campsite_id}
            site={site}
            parkBookingUrl={park.booking_url}
            parkCampgroundName={park.campground_name}
            parkProvider={park.provider}
            parkExternalId={park.campground_external_id || ""}
            compact={compact}
            defaultStaysOpen={
              !compact || ownerPickBadge(site.owner_rank, site.owner_avoid)?.tone === "top"
            }
          />
        ))}
      </div>

      {park.sites.length > SITE_PREVIEW_LIMIT && (
        <button
          type="button"
          className="secondary-action site-list__more"
          aria-expanded={showAllSites}
          onClick={() => setShowAllSites((shown) => !shown)}
        >
          {showAllSites
            ? `Show top ${SITE_PREVIEW_LIMIT} only`
            : `Show all ${park.sites.length} sites`}
        </button>
      )}
    </>
  );

  if (!compact) {
    return <section aria-label={park.campground_name}>{body}</section>;
  }

  return (
    <section className={`park-block${expanded ? " park-block--open" : ""}`}>
      <button
        type="button"
        className="park-block__summary"
        aria-expanded={expanded}
        onClick={onToggle}
      >
        <span className="park-block__summary-main">
          <strong>{park.campground_name}</strong>
          <small>
            {park.drive_minutes_from_94041 ?? "?"} min · {summary.label}
          </small>
          {pickOrder && <small className="park-block__picks">📌 {pickOrder}</small>}
        </span>
        <span className="park-block__chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
      </button>
      {expanded && <div className="park-block__body">{body}</div>}
    </section>
  );
}

function ParkDetail({
  park,
  livePolling,
  alternative,
  onAlternative,
}: {
  park: ParkInventory | undefined;
  livePolling: boolean;
  alternative: ParkInventory | undefined;
  onAlternative: (name: string) => void;
}) {
  if (!park) {
    return <div className="empty-result">Choose a park to see sites, nights, and booking links.</div>;
  }

  return (
    <ParkBlock
      park={park}
      livePolling={livePolling}
      compact={false}
      expanded
      alternative={alternative}
      onAlternative={onAlternative}
    />
  );
}

function SystemStat({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  value: string;
  detail: string;
  tone: "good" | "warn" | "bad" | "neutral";
}) {
  return (
    <div className={`system-stat system-stat--${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      <small>{detail}</small>
    </div>
  );
}

function ProviderTable({
  campgrounds,
  auth,
  onVerifyReserveAmerica,
  onStartPrivateCheck,
  officialAlertBusy,
  privateCheckBusyId,
  error,
}: {
  campgrounds: Campground[];
  auth?: Record<string, { ok: boolean; detail: string }>;
  onVerifyReserveAmerica: () => void;
  onStartPrivateCheck: (campground: Campground) => void;
  officialAlertBusy: boolean;
  privateCheckBusyId: string | null;
  error?: Error | null;
}) {
  if (campgrounds.length === 0) {
    return (
      <div className="empty-result">
        {error ? "Campground monitoring status could not be loaded." : "Loading campground status…"}
      </div>
    );
  }

  return (
    <div className="provider-table-wrap">
      {error && (
        <p className="operation-error" role="alert">
          {error.message}
        </p>
      )}
      <table className="provider-table">
        <thead>
          <tr>
            <th>Park</th>
            <th>Monitoring</th>
            <th>Last activity</th>
            <th>Account</th>
            <th>Next action</th>
          </tr>
        </thead>
        <tbody>
          {campgrounds.map((campground) => {
            const status = presentCampgroundMonitoring(
              campground,
              auth?.[campground.provider]
            );
            const privateCheckBusy = privateCheckBusyId === campground.external_id;
            const alertSetupUrl = campground.alert_setup_url;
            const badgeLabel = status.isLiveInventory
              ? "Live"
              : campground.coverage_mode === "official_alerts"
                ? "External"
                : campground.provider === "san_mateo" ||
                    campground.coverage_mode === "manual_check_required"
                  ? "Human"
                  : campground.monitoring_state === "disabled"
                    ? "Off"
                    : "Not live";
            const lastActivityAt = systemLastActivityIso(campground, status);
            const lastActivityValue = lastActivityAt
              ? relativeAge(lastActivityAt)
              : campground.monitoring_state === "not_scheduled"
                ? "Not scheduled"
                : campground.coverage_mode === "official_alerts" &&
                    !status.isLiveInventory
                  ? "Not checked"
                  : "None yet";
            return (
              <tr key={campground.id ?? `${campground.provider}-${campground.external_id}`}>
                <td>
                  <strong>{campground.campground_name}</strong>
                  <small>{campground.provider}</small>
                </td>
                <td className="provider-table__status">
                  <span
                    className={`connection-pill connection-pill--${
                      status.isLiveInventory ? "up" : "manual"
                    }`}
                  >
                    {badgeLabel}
                  </span>
                  <strong>{status.monitoringLabel}</strong>
                  <small>{status.monitoringDetail}</small>
                </td>
                <td>
                  <strong>{lastActivityValue}</strong>
                  <small>{status.lastActivityDetail}</small>
                </td>
                <td>
                  <strong>{status.accountLabel}</strong>
                  <small>{status.accountDetail}</small>
                </td>
                <td className="provider-table__action">
                  {status.nextAction === "official_alert" && (
                    <>
                      <div className="provider-table__actions">
                        {alertSetupUrl ? (
                          <a
                            className="secondary-action provider-table__button"
                            href={alertSetupUrl}
                            target="_blank"
                            rel="noreferrer"
                          >
                            {campground.provider === "reserve_america"
                              ? "Open exact ReserveAmerica setup ↗"
                              : "Open exact official alert setup ↗"}
                          </a>
                        ) : (
                          <span className="operation-error" role="alert">
                            Exact setup link unavailable
                          </span>
                        )}
                        <button
                          type="button"
                          className="text-action provider-table__confirm"
                          disabled={officialAlertBusy}
                          onClick={onVerifyReserveAmerica}
                        >
                          {officialAlertBusy
                            ? "Checking ReserveAmerica…"
                            : "Check ReserveAmerica now"}
                        </button>
                      </div>
                      <small className="provider-table__notice">{status.telegramDetail}</small>
                    </>
                  )}
                  {status.nextAction === "private_check" && (
                    <>
                      <button
                        type="button"
                        className="secondary-action provider-table__button"
                        disabled={privateCheckBusy}
                        onClick={() => onStartPrivateCheck(campground)}
                      >
                        {privateCheckBusy ? "Starting private check…" : status.nextActionLabel}
                      </button>
                      <small className="provider-table__notice">{status.telegramDetail}</small>
                    </>
                  )}
                  {status.nextAction === "none" && (
                    <>
                      <strong>{status.nextActionLabel}</strong>
                      <small>{status.telegramDetail}</small>
                    </>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
