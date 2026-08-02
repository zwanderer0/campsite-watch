from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import Campground, CoverageMode, HumanAction
from backend.app.services.reserveamerica_alert_verifier import (
    ReserveAmericaVerificationError,
    apply_notification_evidence,
    parse_notification_cards,
    verify_reserveamerica_alerts,
)


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/ra-verifier.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _park(name: str, external_id: str, aliases: list[str]) -> Campground:
    return Campground(
        provider="reserve_america",
        external_id=external_id,
        park_name="East Bay Regional Parks",
        campground_name=name,
        coverage_mode=CoverageMode.OFFICIAL_ALERTS.value,
        official_alert_supported=True,
        attributes={"ra_alert_names": aliases},
    )


def test_parse_notification_cards_is_sanitized_and_deduplicated():
    raw = {
        "facility": " Anthony Chabot, CA ",
        "status": "Unavailable",
        "arrival": "Fri, Aug 07, 2026",
        "nights": "2 Night(s)",
        "notification_key": "notification-123",
    }
    rows = parse_notification_cards(
        [
            raw,
            dict(raw),
            {
                "facility": "Unrelated heading",
                "status": "",
                "arrival": "",
                "nights": "",
            },
        ]
    )

    assert len(rows) == 1
    assert rows[0].facility_name == "Anthony Chabot, CA"
    assert rows[0].status == "unavailable"
    assert rows[0].nights == 2
    assert rows[0].notification_key == "notification-123"


def test_provider_evidence_verifies_exact_parks_and_clears_missing(tmp_path):
    with Session(_engine(tmp_path)) as session:
        anthony = _park("Anthony Chabot", "anthony_chabot", ["Anthony Chabot"])
        del_valle = _park("Del Valle", "del_valle", ["Del Valle"])
        dumbarton = _park(
            "Dumbarton Quarry",
            "dumbarton_quarry",
            ["Dumbarton Quarry Campground on the Bay"],
        )
        dumbarton.official_alert_configured = True  # legacy self-assertion
        session.add_all([anthony, del_valle, dumbarton])
        session.commit()

        evidence = parse_notification_cards(
            [
                {
                    "facility": "Anthony Chabot, CA",
                    "status": "Unavailable",
                    "arrival": "Fri, Jul 31, 2026",
                    "nights": "2 Night(s)",
                    "notification_key": "notification-1",
                },
                {
                    "facility": "Anthony Chabot, CA",
                    "status": "Unavailable",
                    "arrival": "Fri, Aug 07, 2026",
                    "nights": "2 Night(s)",
                    "notification_key": "notification-2",
                },
                {
                    "facility": "Del Valle, CA",
                    "status": "Unavailable",
                    "arrival": "Fri, Sep 04, 2026",
                    "nights": "3 Night(s)",
                    "notification_key": "notification-3",
                },
            ]
        )
        checked_at = datetime(2026, 7, 27, 23, 45)
        result = apply_notification_evidence(
            session,
            evidence,
            checked_at=checked_at,
        )

        assert result["ok"] is True
        session.refresh(anthony)
        session.refresh(del_valle)
        session.refresh(dumbarton)
        assert anthony.official_alert_configured is True
        assert anthony.official_alert_match_count == 2
        assert anthony.official_alert_verified_at == checked_at
        assert del_valle.official_alert_configured is True
        assert del_valle.official_alert_match_count == 1
        assert dumbarton.official_alert_configured is False
        assert dumbarton.official_alert_match_count == 0
        assert dumbarton.official_alert_verified_at is None
        assert dumbarton.official_alert_last_checked_at == checked_at


@pytest.mark.asyncio
async def test_expired_session_creates_one_deduplicated_sign_in_action(tmp_path):
    with Session(_engine(tmp_path)) as session:
        session.add(_park("Anthony Chabot", "anthony_chabot", ["Anthony Chabot"]))
        session.commit()

        async def expired():
            raise ReserveAmericaVerificationError(
                "sign_in_required",
                "The session expired.",
            )

        first = await verify_reserveamerica_alerts(session, collector=expired)
        second = await verify_reserveamerica_alerts(session, collector=expired)

        assert first["ok"] is False
        assert first["requires_human"] is True
        assert second["human_action_id"] == first["human_action_id"]
        actions = list(session.exec(select(HumanAction)).all())
        assert len(actions) == 1
        assert actions[0].action_type == "sign_in"
        assert actions[0].status == "pending"
        assert actions[0].action_url.endswith("/signin")
