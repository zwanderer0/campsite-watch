"""Supported campgrounds near Mountain View (ZIP 94041).

Drive times are approximate peak-free estimates from Mountain View.
Coverage modes are truthful — see coverage_notes for each.
"""
from __future__ import annotations

from backend.app.models.schemas import CoverageMode, ProviderKey

CATALOG: list[dict] = [
    # ---- Santa Clara County – Go Outside and Play ----
    {
        "provider": ProviderKey.SANTA_CLARA.value,
        "external_id": "sanborn",
        "park_name": "Santa Clara County Parks",
        "campground_name": "Sanborn",
        "booking_url": "https://gooutsideandplay.org/",
        "drive_minutes_from_94041": 25,
        "coverage_mode": CoverageMode.LOCAL_POLLING.value,
        "coverage_notes": (
            "Go Outside and Play's camping search is public (verified "
            "2026-07-28): a form POST returns every reservable site for the "
            "requested night or an explicit no-availability notice, so "
            "per-site/per-night inventory is scanned automatically. Login is "
            "only needed to book."
        ),
        "official_alert_supported": False,
        "attributes": {
            "system": "gooutsideandplay",
            "facility_hint": "Sanborn",
            "inventory_adapter_ready": True,
        },
    },
    {
        "provider": ProviderKey.SANTA_CLARA.value,
        "external_id": "uvas_canyon",
        "park_name": "Santa Clara County Parks",
        "campground_name": "Uvas Canyon",
        "booking_url": "https://gooutsideandplay.org/",
        "drive_minutes_from_94041": 40,
        "coverage_mode": CoverageMode.LOCAL_POLLING.value,
        "coverage_notes": (
            "Go Outside and Play's camping search is public (verified "
            "2026-07-28): a form POST returns every reservable site for the "
            "requested night or an explicit no-availability notice, so "
            "per-site/per-night inventory is scanned automatically. Login is "
            "only needed to book."
        ),
        "official_alert_supported": False,
        "attributes": {
            "system": "gooutsideandplay",
            "facility_hint": "Uvas Canyon",
            "inventory_adapter_ready": True,
        },
    },
    {
        "provider": ProviderKey.SANTA_CLARA.value,
        "external_id": "mount_madonna",
        "park_name": "Santa Clara County Parks",
        "campground_name": "Mount Madonna",
        "booking_url": "https://gooutsideandplay.org/",
        "drive_minutes_from_94041": 45,
        "coverage_mode": CoverageMode.LOCAL_POLLING.value,
        "coverage_notes": (
            "Go Outside and Play's camping search is public (verified "
            "2026-07-28): a form POST returns every reservable site for the "
            "requested night or an explicit no-availability notice, so "
            "per-site/per-night inventory is scanned automatically. Login is "
            "only needed to book."
        ),
        "official_alert_supported": False,
        "attributes": {
            "system": "gooutsideandplay",
            "facility_hint": "Mount Madonna",
            "inventory_adapter_ready": True,
        },
    },
    {
        "provider": ProviderKey.SANTA_CLARA.value,
        "external_id": "coyote_lake",
        "park_name": "Santa Clara County Parks",
        "campground_name": "Coyote Lake",
        "booking_url": "https://gooutsideandplay.org/",
        "drive_minutes_from_94041": 40,
        "coverage_mode": CoverageMode.LOCAL_POLLING.value,
        "coverage_notes": (
            "Go Outside and Play's camping search is public (verified "
            "2026-07-28): a form POST returns every reservable site for the "
            "requested night or an explicit no-availability notice, so "
            "per-site/per-night inventory is scanned automatically. Login is "
            "only needed to book."
        ),
        "official_alert_supported": False,
        "attributes": {
            "system": "gooutsideandplay",
            "facility_hint": "Coyote Lake",
            "inventory_adapter_ready": True,
        },
    },
    {
        "provider": ProviderKey.SANTA_CLARA.value,
        "external_id": "joseph_d_grant",
        "park_name": "Santa Clara County Parks",
        "campground_name": "Joseph D. Grant",
        "booking_url": "https://gooutsideandplay.org/",
        "drive_minutes_from_94041": 35,
        "coverage_mode": CoverageMode.LOCAL_POLLING.value,
        "coverage_notes": (
            "Go Outside and Play's camping search is public (verified "
            "2026-07-28): a form POST returns every reservable site for the "
            "requested night or an explicit no-availability notice, so "
            "per-site/per-night inventory is scanned automatically. Login is "
            "only needed to book."
        ),
        "official_alert_supported": False,
        "attributes": {
            "system": "gooutsideandplay",
            "facility_hint": "Joseph D. Grant",
            "inventory_adapter_ready": True,
        },
    },
    # ---- ReserveCalifornia / California State Parks public availability ----
    # Place/facility IDs remain only for official booking links and UI context.
    # The live adapter does not call Tyler/RDR.
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:695",
        "park_name": "California State Parks",
        "campground_name": "Portola Redwoods",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 45,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "No Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 695,
            "public_availability_page_id": 539,
            # All Portola facilities: family loops + walk-in + group (625)
            "facility_ids": [628, 629, 626, 625],
            "place": "Portola Redwoods SP",
        },
    },
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:655",
        "park_name": "California State Parks",
        "campground_name": "Henry Cowell",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 50,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "No Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 655,
            "public_availability_page_id": 546,
            "facility_ids": [504, 505],
            "place": "Henry Cowell Redwoods SP",
        },
    },
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:685",
        "park_name": "California State Parks",
        "campground_name": "New Brighton",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 55,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "Family, walk-in, and group inventory may be considered; no "
            "Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 685,
            "public_availability_page_id": 542,
            "facility_ids": [597, 598, 596],
            "place": "New Brighton SB",
        },
    },
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:652",
        "park_name": "California State Parks",
        "campground_name": "Half Moon Bay",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 40,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "Family and group inventory may be considered; no Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 652,
            "public_availability_page_id": 531,
            "facility_ids": [498, 500],
            "place": "Half Moon Bay SB",
        },
    },
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:726",
        "park_name": "California State Parks",
        "campground_name": "Sunset",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 55,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "Family and group inventory may be considered; no Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 726,
            "public_availability_page_id": 544,
            "facility_ids": [734, 737, 735],
            "place": "Sunset SB",
        },
    },
    {
        "provider": ProviderKey.RESERVE_CALIFORNIA.value,
        "external_id": "rca:672",
        "park_name": "California State Parks",
        "campground_name": "Manresa Uplands",
        "booking_url": "https://www.reservecalifornia.com/",
        "drive_minutes_from_94041": 60,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "California State Parks public AvailabilityInfo is checked every "
            "15 minutes when polling is enabled. Exact single-night rows are "
            "combined into useful stays and retain official booking links. "
            "Family, walk-in, and group inventory may be considered; no "
            "Tyler/RDR calls."
        ),
        "official_alert_supported": True,
        "attributes": {
            "place_id": 672,
            "public_availability_page_id": 545,
            "facility_ids": [564, 565],
            "place": "Manresa SB",
        },
    },
    # ---- ReserveAmerica (East Bay Regional Parks etc.) ----
    {
        "provider": ProviderKey.RESERVE_AMERICA.value,
        "external_id": "anthony_chabot",
        "park_name": "East Bay Regional Parks",
        "campground_name": "Anthony Chabot",
        "booking_url": (
            "https://a1.reserveamerica.com/explore/"
            "anthony-chabot/EB/110004/overview"
        ),
        "drive_minutes_from_94041": 50,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Normal-browser monitoring reads every page of ReserveAmerica's public "
            "14-day campsite calendar when ReserveAmerica is on the runtime polling "
            "allowlist. A scan is accepted only when facility, dates, page ranges, "
            "site rows, and all status cells are complete; browser challenges create "
            "a human-verification action. Official provider alerts remain available."
        ),
        "official_alert_supported": True,
        "attributes": {
            "ra_query": "Anthony Chabot",
            "ra_facility_id": "110004",
            "ra_contract_code": "EB",
            "ra_slug": "anthony-chabot",
            "ra_alert_names": ["Anthony Chabot"],
            "permit_recurring_poll": True,
        },
    },
    {
        "provider": ProviderKey.RESERVE_AMERICA.value,
        "external_id": "del_valle",
        "park_name": "East Bay Regional Parks",
        "campground_name": "Del Valle",
        "booking_url": (
            "https://a1.reserveamerica.com/explore/"
            "del-valle/EB/110003/overview"
        ),
        "drive_minutes_from_94041": 55,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Normal-browser monitoring reads every page of ReserveAmerica's public "
            "14-day campsite calendar when ReserveAmerica is on the runtime polling "
            "allowlist. A scan is accepted only when facility, dates, page ranges, "
            "site rows, and all status cells are complete; browser challenges create "
            "a human-verification action. Official provider alerts remain available."
        ),
        "official_alert_supported": True,
        "attributes": {
            "ra_query": "Del Valle",
            "ra_facility_id": "110003",
            "ra_contract_code": "EB",
            "ra_slug": "del-valle",
            "ra_alert_names": ["Del Valle"],
            "permit_recurring_poll": True,
        },
    },
    {
        "provider": ProviderKey.RESERVE_AMERICA.value,
        "external_id": "dumbarton_quarry",
        "park_name": "East Bay Regional Parks",
        "campground_name": "Dumbarton Quarry",
        "booking_url": (
            "https://a1.reserveamerica.com/explore/"
            "dumbarton-quarry-campground-on-the-bay/EB/110750/overview"
        ),
        "drive_minutes_from_94041": 25,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Normal-browser monitoring reads every page of ReserveAmerica's public "
            "14-day campsite calendar when ReserveAmerica is on the runtime polling "
            "allowlist. A scan is accepted only when facility, dates, page ranges, "
            "site rows, and all status cells are complete; browser challenges create "
            "a human-verification action. Official provider alerts remain available."
        ),
        "official_alert_supported": True,
        "attributes": {
            "ra_query": "Dumbarton Quarry",
            "ra_facility_id": "110750",
            "ra_contract_code": "EB",
            "ra_slug": "dumbarton-quarry-campground-on-the-bay",
            "ra_alert_names": [
                "Dumbarton Quarry",
                "Dumbarton Quarry Campground on the Bay",
            ],
            "permit_recurring_poll": True,
        },
    },
    # ---- Recreation.gov (GGNRA Marin Headlands) — IDs verified via search API ----
    {
        "provider": ProviderKey.RECREATION_GOV.value,
        "external_id": "232491",
        "park_name": "Golden Gate National Recreation Area",
        "campground_name": "Kirby Cove",
        "booking_url": "https://www.recreation.gov/camping/campgrounds/232491",
        "drive_minutes_from_94041": 70,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Uses recreation.gov public camps availability API (same source Camply uses). "
            "Official Recreation.gov availability alerts supported. If reCAPTCHA blocks "
            "alert setup, use the user-assisted setup action — never bypass CAPTCHA."
        ),
        "official_alert_supported": True,
        "attributes": {"facility_id": "232491"},
    },
    {
        "provider": ProviderKey.RECREATION_GOV.value,
        "external_id": "272229",
        "park_name": "Golden Gate National Recreation Area",
        "campground_name": "Bicentennial",
        "booking_url": "https://www.recreation.gov/camping/campgrounds/272229",
        "drive_minutes_from_94041": 70,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Uses recreation.gov public camps availability API. Official alerts "
            "supported; CAPTCHA setup is user-assisted if blocked."
        ),
        "official_alert_supported": True,
        "attributes": {"facility_id": "272229"},
    },
    {
        "provider": ProviderKey.RECREATION_GOV.value,
        "external_id": "10067346",
        "park_name": "Golden Gate National Recreation Area",
        "campground_name": "Haypress",
        "booking_url": "https://www.recreation.gov/camping/campgrounds/10067346",
        "drive_minutes_from_94041": 75,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Uses recreation.gov public camps availability API. Official alerts "
            "supported; CAPTCHA setup is user-assisted if blocked. Hike-to sites."
        ),
        "official_alert_supported": True,
        "attributes": {"facility_id": "10067346"},
    },
    {
        "provider": ProviderKey.RECREATION_GOV.value,
        "external_id": "258815",
        "park_name": "Golden Gate National Recreation Area",
        "campground_name": "Hawk",
        "booking_url": "https://www.recreation.gov/camping/campgrounds/258815",
        "drive_minutes_from_94041": 75,
        "coverage_mode": CoverageMode.HYBRID.value,
        "coverage_notes": (
            "Uses recreation.gov public camps availability API. Official alerts "
            "supported; CAPTCHA setup is user-assisted if blocked. Hike-to sites."
        ),
        "official_alert_supported": True,
        "attributes": {"facility_id": "258815"},
    },
    # ---- San Mateo County Memorial Park ----
    {
        "provider": ProviderKey.SAN_MATEO.value,
        "external_id": "azalea_flat",
        "park_name": "San Mateo County Memorial Park",
        "campground_name": "Azalea Flat",
        "booking_url": "https://secure.itinio.com/sanmateo/memorial-park",
        "drive_minutes_from_94041": 45,
        "coverage_mode": CoverageMode.MANUAL_CAPTCHA.value,
        "coverage_notes": (
            "Itinio + AWS WAF human verification. The dashboard provides the official "
            "link and records the owner handoff; no CAPTCHA solver is used. Never "
            "invents inventory; never books."
        ),
        "official_alert_supported": False,
        "attributes": {
            "area": "Azalea Flat",
            "itinio_url": "https://secure.itinio.com/sanmateo/memorial-park",
        },
    },
    {
        "provider": ProviderKey.SAN_MATEO.value,
        "external_id": "sequoia_flat",
        "park_name": "San Mateo County Memorial Park",
        "campground_name": "Sequoia Flat",
        "booking_url": "https://secure.itinio.com/sanmateo/memorial-park",
        "drive_minutes_from_94041": 45,
        "coverage_mode": CoverageMode.MANUAL_CAPTCHA.value,
        "coverage_notes": (
            "Itinio + AWS WAF human verification. Dashboard/Telegram offer an official "
            "human-action link. No fake availability; no auto-booking."
        ),
        "official_alert_supported": False,
        "attributes": {
            "area": "Sequoia Flat",
            "itinio_url": "https://secure.itinio.com/sanmateo/memorial-park",
        },
    },
]


def seed_campgrounds() -> list[dict]:
    return list(CATALOG)
