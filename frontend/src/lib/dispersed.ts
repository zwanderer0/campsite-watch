/**
 * Presentation helpers for dispersed / first-come areas.
 *
 * These places take no reservations, so nothing here describes availability.
 * Every helper is about the campfire order, and none of them may turn a status
 * into permission: the wording always stays the agency's own label plus the
 * verification date.
 */

/** Colour family for a campfire status. */
export type FireTone = "allowed" | "conditional" | "ring" | "prohibited" | "unknown";

export function fireStatusTone(status: string): FireTone {
  switch (status) {
    case "wood_fire_allowed_dispersed":
      return "allowed";
    case "conditional":
      return "conditional";
    case "ring_only_developed_sites":
      return "ring";
    case "all_fires_prohibited":
      return "prohibited";
    default:
      return "unknown";
  }
}

const SITE_KIND_LABELS: Record<string, string> = {
  developed_ring_campground: "Ring campground",
  primitive_campground: "Primitive",
  dispersed_clearing: "Dispersed clearing",
};

/** Short badge for a site's kind; unknown kinds fall back to their raw words. */
export function dispersedSiteKindLabel(kind: string): string {
  const known = SITE_KIND_LABELS[kind];
  if (known) return known;
  const words = kind.replace(/[_-]+/g, " ").trim();
  if (!words) return "Site";
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Drive time as the owner reads it, e.g. "3.7 h from Mountain View". */
export function driveTimeLabel(hours: number): string {
  if (!Number.isFinite(hours) || hours <= 0) return "Drive time unknown";
  const rounded = Math.round(hours * 10) / 10;
  return `${rounded} h from Mountain View`;
}

/** The one line under the Dispersed heading. Never promises a fire is legal. */
export function dispersedHeadline(
  fireAllowedCount: number,
  areaCount: number,
  maxDriveHours: number
): string {
  const radius = `within ${maxDriveHours} h`;
  if (areaCount <= 0) return `No researched areas ${radius}`;
  const areas = `${areaCount} area${areaCount === 1 ? "" : "s"} ${radius}`;
  if (fireAllowedCount <= 0) {
    return `${areas} · none currently permit a wood fire`;
  }
  return `${areas} · ${fireAllowedCount} currently permit${
    fireAllowedCount === 1 ? "s" : ""
  } a wood fire`;
}

/**
 * Whether "Expected to lift" belongs on a card. Only a restricted area can
 * lift, and the catalog writes "N/A …" where the question does not apply.
 */
export function showsExpectedLift(
  status: string,
  expectedLift: string | null | undefined
): boolean {
  const tone = fireStatusTone(status);
  if (tone !== "prohibited" && tone !== "ring") return false;
  const text = (expectedLift || "").trim();
  if (!text) return false;
  return !/^n\/?a\b/i.test(text);
}

/** Long fire-order paragraphs get a "read more" toggle instead of a clamp only. */
export const DETAIL_CLAMP_CHARS = 220;

export function isLongFireDetail(detail: string | null | undefined): boolean {
  return (detail || "").trim().length > DETAIL_CLAMP_CHARS;
}

/** tel: href for a district office number; null when there is nothing to dial. */
export function telHref(phone: string | null | undefined): string | null {
  const digits = (phone || "").replace(/[^0-9+]/g, "");
  if (digits.replace(/\D/g, "").length < 7) return null;
  return `tel:${digits}`;
}
