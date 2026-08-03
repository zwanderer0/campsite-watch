import { useState } from "react";
import type { Dispersed, DispersedArea, DispersedSite } from "./api/client";
import {
  dispersedHeadline,
  dispersedSiteKindLabel,
  driveTimeLabel,
  fireStatusTone,
  isLongFireDetail,
  showsExpectedLift,
  telHref,
} from "./lib/dispersed";

/** Drive radii the owner switches between; the backend filters on this. */
export const DRIVE_RADIUS_OPTIONS = [3, 3.5, 4, 4.5] as const;

function DispersedSiteRow({ site }: { site: DispersedSite }) {
  return (
    <li className="dispersed-site">
      <div className="dispersed-site__head">
        <strong>{site.name}</strong>
        <span className="dispersed-site__kind">{dispersedSiteKindLabel(site.kind)}</span>
        {site.car_ok && (
          <span className="dispersed-site__car">Car OK</span>
        )}
      </div>
      <p>{site.why}</p>
    </li>
  );
}

function DispersedAreaCard({ area }: { area: DispersedArea }) {
  const [detailOpen, setDetailOpen] = useState(false);
  const tone = fireStatusTone(area.fire_status);
  const longDetail = isLongFireDetail(area.fire_status_detail);
  const showLift = showsExpectedLift(area.fire_status, area.expected_lift);
  const phoneHref = telHref(area.district_phone);
  const signedOrderUrl = (area.signed_order_url || "").trim();
  const reservable = area.reservable_facilities || [];

  return (
    <article className={`dispersed-card dispersed-card--${tone}`}>
      <header className="dispersed-card__head">
        <div className="dispersed-card__identity">
          <h3>{area.display_name}</h3>
          <p>{area.agency}</p>
        </div>
        <span className="dispersed-card__drive">{driveTimeLabel(area.drive_hours)}</span>
      </header>

      <div className="dispersed-card__status">
        <span className={`fire-chip fire-chip--${tone}`}>{area.fire_status_label}</span>
        <span className="dispersed-card__verified">
          Verified {area.verified_on} · orders change without notice, so confirm your exact
          spot with the district before lighting anything.
        </span>
      </div>

      <p
        className={
          longDetail && !detailOpen
            ? "dispersed-card__detail dispersed-card__detail--clamped"
            : "dispersed-card__detail"
        }
      >
        {area.fire_status_detail}
      </p>
      {longDetail && (
        <button
          type="button"
          className="text-action"
          aria-expanded={detailOpen}
          onClick={() => setDetailOpen((open) => !open)}
        >
          {detailOpen ? "Show less" : "Read the full order summary"}
        </button>
      )}

      {showLift && (
        <p className="dispersed-card__lift">
          <strong>Expected to lift:</strong> {area.expected_lift}
        </p>
      )}

      {area.top_sites.length > 0 && (
        <ul className="dispersed-sites" aria-label={`Camping spots in ${area.display_name}`}>
          {area.top_sites.map((site) => (
            <DispersedSiteRow key={site.name} site={site} />
          ))}
        </ul>
      )}

      {reservable.length > 0 && (
        <p className="dispersed-card__reservable">
          Reservable nearby: {reservable.join(", ")}
        </p>
      )}

      <footer className="dispersed-card__links">
        {area.fire_order_url && (
          <a href={area.fire_order_url} target="_blank" rel="noreferrer">
            Official alerts ↗
          </a>
        )}
        {signedOrderUrl && (
          <a href={signedOrderUrl} target="_blank" rel="noreferrer">
            Signed order PDF ↗
          </a>
        )}
        {phoneHref && (
          <a className="dispersed-card__phone" href={phoneHref}>
            Call district · {area.district_phone}
          </a>
        )}
      </footer>
    </article>
  );
}

export function DispersedPanel({
  data,
  isLoading,
  isError,
  error,
  maxDriveHours,
  onChangeMaxDriveHours,
}: {
  data: Dispersed | undefined;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  maxDriveHours: number;
  onChangeMaxDriveHours: (hours: number) => void;
}) {
  const areas = data?.areas ?? [];

  return (
    <section
      id="dispersed-panel"
      role="tabpanel"
      aria-label="Dispersed camping"
      className="dispersed-page"
    >
      <div className="section-heading">
        <div>
          <p className="section-heading__eyebrow">NO RESERVATIONS · CAMPFIRE ORDERS ONLY</p>
          <h2>Dispersed</h2>
          <p>
            {data
              ? dispersedHeadline(data.fire_allowed_count, areas.length, maxDriveHours)
              : "Loading researched areas…"}
          </p>
        </div>
      </div>

      <div className="dispersed-toolbar">
        <div className="radius-control" role="group" aria-label="Maximum drive time">
          {DRIVE_RADIUS_OPTIONS.map((hours) => (
            <button
              key={hours}
              type="button"
              aria-pressed={maxDriveHours === hours}
              className={maxDriveHours === hours ? "radius-control__active" : ""}
              onClick={() => onChangeMaxDriveHours(hours)}
            >
              {hours} h
            </button>
          ))}
        </div>
        {data && <span className="dispersed-toolbar__verified">Verified {data.verified_on}</span>}
      </div>

      {data?.disclaimer && (
        <p className="dispersed-disclaimer">
          <strong>Planning aid, not permission.</strong> {data.disclaimer}
        </p>
      )}

      {isLoading ? (
        <div className="loading-state" role="status">Loading researched fire orders…</div>
      ) : isError ? (
        <div className="empty-result">
          The dispersed-area list could not be loaded.
          {error instanceof Error && <code>{error.message}</code>}
        </div>
      ) : areas.length === 0 ? (
        <div className="empty-result">
          No researched dispersed area sits within {maxDriveHours} hours. Widen the drive
          radius to see more.
        </div>
      ) : (
        <div className="dispersed-list">
          {areas.map((area) => (
            <DispersedAreaCard key={area.key} area={area} />
          ))}
        </div>
      )}
    </section>
  );
}
