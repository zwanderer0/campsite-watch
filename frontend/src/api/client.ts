const BASE = "/api";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers: initHeaders, ...requestInit } = init || {};
  const res = await fetch(`${BASE}${path}`, {
    ...requestInit,
    headers: { "Content-Type": "application/json", ...(initHeaders || {}) },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

async function reqBlob(path: string, init?: RequestInit): Promise<Blob> {
  const res = await fetch(`${BASE}${path}`, {
    cache: "no-store",
    ...init,
    headers: {
      Accept: "image/png",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.blob();
}

export type Health = {
  status: string;
  app: string;
  timezone: string;
  origin: string;
  owner_email: string;
  db_ok: boolean;
  last_scan_at: string | null;
  inventory_last_verified_at?: string | null;
  openings_available: number;
  alerts_total: number;
  connections_up?: number;
  connections_down?: number;
  connections_degraded?: number;
  connections_manual?: number;
  live_data_only?: boolean;
  authenticity_note?: string;
  connections?: ConnectionStatus[];
};

export type ConnectionStatus = {
  provider: string;
  campground_name: string;
  connection_state: string;
  last_scan_status: string;
  last_scan_at: string | null;
  last_success_at: string | null;
  last_failure_at: string | null;
  last_recovery_at: string | null;
  consecutive_failures: number;
  consecutive_successes: number;
  next_retry_at: string | null;
  last_error: string | null;
  coverage_mode: string;
};

export type Preferences = {
  id: number;
  adults: number;
  vehicles: number;
  equipment: string;
  site_type: string;
  max_drive_minutes: number;
  prefer_saturday_night: boolean;
  prefer_fri_sun: boolean;
  prefer_drive_in: boolean;
  walk_in_allowed: boolean;
  prefer_fire_ring: boolean;
  exclude_group: boolean;
  exclude_horse: boolean;
  exclude_bike_only: boolean;
  exclude_rv_only: boolean;
  exclude_accessible_only: boolean;
  exclude_cabin: boolean;
  exclude_yurt: boolean;
  monitor_1_night: boolean;
  monitor_2_night: boolean;
  monitor_3_night: boolean;
  monitor_anytime_booking: boolean;
  alert_on_new_opening: boolean;
  alert_on_connection_break: boolean;
  prefer_redwoods?: boolean;
  prefer_shaded?: boolean;
  origin_zip: string;
  origin_label?: string;
  owner_email: string;
};

export type Campground = {
  id: number | null;
  provider: string;
  external_id: string;
  campground_name: string;
  park_name: string;
  enabled: boolean;
  coverage_mode: string;
  coverage_notes: string;
  official_alert_supported: boolean;
  official_alert_configured: boolean;
  official_alert_verified_at?: string | null;
  official_alert_last_checked_at?: string | null;
  official_alert_match_count?: number;
  last_scan_at: string | null;
  last_scan_status: string;
  last_error: string | null;
  drive_minutes_from_94041: number | null;
  booking_url: string;
  connection_state?: string;
  consecutive_failures?: number;
  last_success_at?: string | null;
  last_recovery_at?: string | null;
  next_retry_at?: string | null;
  solve_url?: string | null;
  recovery_url?: string | null;
  action_needed?: string | null;
  monitoring_state: string;
  monitoring_label: string;
  monitoring_detail: string;
  alert_setup_url: string | null;
  can_alert_telegram: boolean;
};

export type ActionNeeded = {
  campground_name: string;
  park_name: string;
  provider: string;
  action_needed: string;
  connection_state: string;
  last_error: string | null;
  solve_url: string | null;
  recovery_url: string | null;
  booking_url: string;
  label?: string;
};

export type CommandCenterWatcher = {
  state: string;
  label: string;
  last_success_at: string | null;
  next_check_at: string | null;
  cadence_mode: string;
  telegram_ready: boolean;
  detail: string;
};

export type CommandCenterOpening = {
  opening_id: number;
  episode_number: number;
  fingerprint: string;
  provider: string;
  park_name: string;
  campground_name: string;
  campsite_id: string;
  campsite_name: string;
  start_date: string;
  end_date: string;
  nights: number;
  booking_url: string;
  link_quality: string;
  match_level: string;
  match_reasons: string[];
  tradeoffs: string[];
  drive_minutes: number | null;
  tent_suitable: boolean | null;
  fire_ring: boolean | null;
  access_type: string | null;
  detected_at: string;
  last_verified_at: string | null;
  verification_overdue: boolean;
};

export type ReleaseCandidate = {
  id?: string | number;
  provider: string;
  park_name: string;
  campground_name?: string | null;
  campsite_id?: string | null;
  campsite_name?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  expected_release_at: string;
  status?: string | null;
  booking_url?: string | null;
  preparation_url?: string | null;
  detail?: string | null;
};

export type NextAvailable = {
  night: string;
  weekday: string;
  campsite_name?: string | null;
};

export type CommandHumanAction = {
  id: string | number;
  /** Live view of the watcher machine's browser (same dashboard login). */
  live_view_url?: string | null;
  campground_id?: number | null;
  provider: string;
  park_name: string;
  campground_external_id?: string | null;
  campground_name?: string | null;
  kind?: string | null;
  action_type?: string | null;
  status?: string | null;
  title?: string | null;
  label?: string | null;
  detail?: string | null;
  action_url?: string | null;
  solve_url?: string | null;
  booking_url?: string | null;
  created_at?: string | null;
  legacy?: boolean;
};

export type HumanActionStartResult = {
  id?: string | number;
  action_token?: string | null;
  token?: string | null;
  dashboard_action_url?: string | null;
  browser_url?: string | null;
  action_url?: string | null;
  expires_at?: string | null;
  note?: string | null;
  [key: string]: unknown;
};

export type HumanActionCreateBody = {
  provider: string;
  campground_external_id: string;
  campground_name: string;
  action_type: "human_verification" | "private_inventory_check";
  title: string;
  detail: string;
  action_url: string;
};

export type VerificationBrowserSession = {
  status?: string;
  width?: number;
  height?: number;
  note?: string | null;
  [key: string]: unknown;
};

export type NativeVerificationBrowserResult = {
  opened?: boolean;
  verified?: boolean;
  status?: string;
  action_needed?: boolean;
  note?: string | null;
  error?: string | null;
  validation?: {
    status?: string;
    detail?: string;
  };
  [key: string]: unknown;
};

export type VerificationBrowserInput =
  | { kind: "click"; x: number; y: number }
  | { kind: "scroll"; delta_y: number }
  | { kind: "text"; text: string }
  | {
      kind: "key";
      key: "Enter" | "Tab" | "Backspace" | "ArrowUp" | "ArrowDown";
    }
  | { kind: "reload" };

export type VerificationBrowserFinish = {
  verified?: boolean;
  healthy?: boolean;
  status?: string;
  note?: string | null;
  error?: string | null;
  [key: string]: unknown;
};

export type CommandCenter = {
  watcher: CommandCenterWatcher;
  primary_opening: CommandCenterOpening | null;
  other_match_count: number;
  release_candidate: ReleaseCandidate | null;
  actions: CommandHumanAction[];
  action_count: number;
  human_action: CommandHumanAction | null;
  private_checks?: CommandHumanAction[];
  private_check_count?: number;
};

export type Opening = {
  id: number;
  fingerprint: string;
  provider: string;
  campground_external_id?: string;
  park_name: string;
  campground_name: string;
  catalog_campground_name?: string | null;
  facility_name?: string | null;
  campsite_id: string;
  campsite_name: string;
  start_date: string;
  end_date: string;
  nights: number;
  price_total: number | null;
  site_attributes: Record<string, unknown>;
  booking_url: string;
  rank_score: number;
  rank_reason: string;
  event_type: string;
  first_seen_at: string;
  last_seen_at?: string;
  alerted: boolean;
  dismissed: boolean;
  drive_minutes_from_94041?: number | null;
  origin_label?: string;
  has_fire_ring?: boolean | null;
  access?: string | null;
  live_verified?: boolean;
};

export type AlertRow = {
  id: number;
  opening_fingerprint: string;
  channel: string;
  recipient: string;
  subject: string;
  success: boolean;
  error: string | null;
  created_at: string;
  receipt: string | null;
};

export type OwnerPicks = {
  /** Site tokens in booking priority order, e.g. ["1", "4", "5"]. */
  pick_order: string[];
  avoid: string[];
  summary: string;
};

export type ParkInventory = {
  provider: string;
  campground_external_id?: string;
  park_name: string;
  campground_name: string;
  drive_minutes_from_94041?: number | null;
  origin_label?: string;
  booking_url: string;
  connection_state?: string;
  coverage_mode?: string;
  last_scan_status?: string;
  last_error?: string | null;
  has_availability: boolean;
  site_count: number;
  solve_url?: string | null;
  action_needed?: string | null;
  owner_picks?: OwnerPicks | null;
  sites: Array<{
    campsite_id: string;
    campsite_name: string;
    facility_id?: string | null;
    facility_name?: string | null;
    access?: string | null;
    has_fire_ring?: boolean | null;
    tags?: string[];
    /** 1 = grab this one first; null when the owner has not ranked the site. */
    owner_rank?: number | null;
    owner_avoid?: boolean;
    available_days?: string[];
    available_day_labels?: string[];
    stays: Array<{
      start_date: string;
      end_date: string;
      nights: number;
      stay_label?: string;
      day_labels?: string[];
      event_type: string;
      rank_score: number;
      price_total: number | null;
      alerted: boolean;
      booking_url: string;
      booking_note?: string;
    }>;
  }>;
};

export type BestSiteStay = {
  start_date: string;
  end_date: string;
  nights: number;
  booking_url: string;
  rank_score: number;
};

export type BestSite = {
  /** 1 = the owner's first choice in this campground. */
  rank: number;
  /** Site token as the owner writes it, e.g. "19". */
  site: string;
  available: boolean;
  stays: BestSiteStay[];
  /** Only present when the site is not currently bookable. */
  next_available: NextAvailable | null;
};

export type BestSitePark = {
  provider: string;
  campground_external_id: string;
  campground_name: string;
  park_name: string;
  drive_minutes: number | null;
  connection_state?: string;
  /** The owner's own note about which sites are worth taking. */
  summary: string;
  avoid: string[];
  available_count: number;
  sites: BestSite[];
};

export type BestSites = {
  /** Pre-sorted: most available ranked sites first, then by drive time. */
  parks: BestSitePark[];
  total_ranked_sites: number;
  available_ranked_sites: number;
};

/** Campfire order vocabulary, least restricted first. */
export type DispersedFireStatus =
  | "wood_fire_allowed_dispersed"
  | "conditional"
  | "ring_only_developed_sites"
  | "all_fires_prohibited"
  | "unknown";

export type DispersedSite = {
  name: string;
  /** "developed_ring_campground" | "primitive_campground" | "dispersed_clearing". */
  kind: string;
  why: string;
  /** True when you can park beside the tent rather than carrying gear in. */
  car_ok: boolean;
};

export type DispersedArea = {
  key: string;
  display_name: string;
  agency: string;
  drive_hours: number;
  latitude: number;
  longitude: number;
  fire_status: DispersedFireStatus;
  fire_status_label: string;
  fire_status_detail: string;
  /** When the agency usually eases the order; "" or "N/A …" when not applicable. */
  expected_lift?: string;
  fire_order_url: string;
  /** The signed order itself, which governs when it contradicts the summary page. */
  signed_order_url?: string;
  district_phone: string;
  verified_on: string;
  top_sites: DispersedSite[];
  /** Nearby campgrounds that do take bookings; nothing in this area does. */
  reservable_facilities: string[];
};

export type Dispersed = {
  /** Pre-sorted: fire-permitted areas first, then by drive time. */
  areas: DispersedArea[];
  verified_on: string;
  fire_allowed_count: number;
  disclaimer: string;
};

export type OpeningRecheckBody = {
  provider: string;
  campground_external_id: string;
  /** The provider's own site id — not the owner's shorthand token. */
  campsite_id: string;
  campsite_name: string;
  /** "YYYY-MM-DD". */
  start_date: string;
  end_date: string;
};

export type OpeningRecheck = {
  /** False when the scan could not run at all; `reason` says why. */
  checked: boolean;
  still_available?: boolean;
  scan_status?: string;
  checked_at?: string;
  booking_url?: string;
  detail?: string;
  reason?: string;
};

export const api = {
  health: () => req<Health>("/health"),
  commandCenter: () => req<CommandCenter>("/command-center"),
  preferences: () => req<Preferences>("/preferences"),
  savePreferences: (body: Partial<Preferences>) =>
    req<Preferences>("/preferences", { method: "PUT", body: JSON.stringify(body) }),
  campgrounds: () => req<Campground[]>("/campgrounds"),
  verifyReserveAmericaAlerts: () =>
    req<Record<string, unknown>>("/official-alerts/reserve-america/verify", {
      method: "POST",
    }),
  openings: (sort: "rank" | "soonest" = "rank") =>
    req<Opening[]>(`/openings?limit=80&sort=${sort}`),
  recommendations: () =>
    req<{
      engine: string;
      note: string;
      ranked: Opening[];
      soonest: Opening[];
      counts: { ranked: number; soonest: number };
    }>("/recommendations?limit=40"),
  inventoryByPark: () => req<ParkInventory[]>("/inventory/by-park"),
  bestSites: () => req<BestSites>("/best-sites"),
  /** First-come and dispersed areas, ranked by how free their campfire order is. */
  dispersed: (maxDriveHours = 4.5) =>
    req<Dispersed>(`/dispersed?max_drive_hours=${maxDriveHours}`),
  /** Live re-scan of one site's exact nights. Can take 10-60 seconds. */
  recheckOpening: (body: OpeningRecheckBody) =>
    req<OpeningRecheck>("/openings/recheck", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  actionNeeded: () => req<{ items: ActionNeeded[] }>("/action-needed"),
  alerts: () => req<AlertRow[]>("/alerts"),
  scan: (provider?: string) =>
    req<Record<string, unknown>>(`/scan${provider ? `?provider=${provider}` : ""}`, {
      method: "POST",
    }),
  testAlert: () => req<Record<string, unknown>>("/alerts/test", { method: "POST" }),
  dismiss: (id: number) => req(`/openings/${id}/dismiss`, { method: "POST" }),
  dismissEpisode: (id: number, episode: number) =>
    req(`/openings/${id}/episodes/${episode}/dismiss`, { method: "POST" }),
  startHumanAction: (id: string | number) =>
    req<HumanActionStartResult>(`/human-actions/${encodeURIComponent(id)}/start`, {
      method: "POST",
    }),
  createHumanAction: (body: HumanActionCreateBody) =>
    req<HumanActionStartResult>("/human-actions/start", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  completeHumanAction: (id: string | number) =>
    req<Record<string, unknown>>(`/human-actions/${encodeURIComponent(id)}/complete`, {
      method: "POST",
    }),
  startVerificationBrowser: (id: string | number, token: string) =>
    req<VerificationBrowserSession>(
      `/human-actions/${encodeURIComponent(id)}/browser/start`,
      {
        method: "POST",
        headers: { "X-Action-Token": token },
      }
    ),
  verificationBrowserFrame: (id: string | number, token: string) =>
    reqBlob(
      `/human-actions/${encodeURIComponent(id)}/browser/frame`,
      { headers: { "X-Action-Token": token } }
    ),
  sendVerificationBrowserInput: (
    id: string | number,
    token: string,
    event: VerificationBrowserInput
  ) =>
    req<VerificationBrowserSession>(
      `/human-actions/${encodeURIComponent(id)}/browser/input`,
      {
        method: "POST",
        body: JSON.stringify(event),
        headers: { "X-Action-Token": token },
      }
    ),
  finishVerificationBrowser: (id: string | number, token: string) =>
    req<VerificationBrowserFinish>(
      `/human-actions/${encodeURIComponent(id)}/browser/finish`,
      {
        method: "POST",
        headers: { "X-Action-Token": token },
      }
    ),
  startNativeVerificationBrowser: (id: string | number, token: string) =>
    req<NativeVerificationBrowserResult>(
      `/human-actions/${encodeURIComponent(id)}/native-browser/start`,
      {
        method: "POST",
        headers: { "X-Action-Token": token },
      }
    ),
  finishNativeVerificationBrowser: (id: string | number, token: string) =>
    req<NativeVerificationBrowserResult>(
      `/human-actions/${encodeURIComponent(id)}/native-browser/finish`,
      {
        method: "POST",
        headers: { "X-Action-Token": token },
      }
    ),
  windows: () =>
    req<Array<{ start: string; end: string; nights: number; label: string }>>("/search-windows"),
  authRefresh: () => req<Record<string, unknown>>("/auth/refresh", { method: "POST" }),
  authStatus: () => req<{ providers: Record<string, { ok: boolean; detail: string }> }>("/auth/status"),
  automation: () =>
    req<{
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
    }>("/automation"),
  chatStatus: () =>
    req<{
      configured: boolean;
      model: string;
      daily_digest: boolean;
      daily_digest_hour: number;
      note: string;
    }>("/chat/status"),
  chat: (message: string, history?: Array<{ role: string; content: string }>) =>
    req<{
      ok: boolean;
      reply: string;
      error?: string;
      model?: string;
      usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number };
    }>("/chat", {
      method: "POST",
      body: JSON.stringify({ message, history: history || [] }),
    }),
  digestNow: () => req<Record<string, unknown>>("/digest/run", { method: "POST" }),
};
