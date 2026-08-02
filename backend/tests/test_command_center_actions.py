from __future__ import annotations

from sqlmodel import Session, SQLModel, create_engine

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, CoverageMode, HumanAction
from backend.app.services.reserveamerica_alert_verifier import (
    apply_notification_evidence,
    parse_notification_cards,
)
from backend.app.services.command_center import command_center_snapshot
from backend.app.services.human_actions import (
    PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
    SANTA_CLARA_PRIVATE_INVENTORY_URL,
)


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/command-actions.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _official_alert_park(name: str, external_id: str) -> Campground:
    return Campground(
        provider="reserve_america",
        external_id=external_id,
        park_name="East Bay Regional Parks",
        campground_name=name,
        coverage_mode=CoverageMode.OFFICIAL_ALERTS.value,
        official_alert_supported=True,
        official_alert_configured=False,
        booking_url="https://www.reserveamerica.com/",
        attributes={"ra_query": name},
    )


def test_command_center_merges_active_human_and_pending_official_alert_actions(
    tmp_path,
):
    with Session(_engine(tmp_path)) as session:
        anthony = _official_alert_park("Anthony Chabot", "anthony_chabot")
        del_valle = _official_alert_park("Del Valle", "del_valle")
        already_set = _official_alert_park("Dumbarton Quarry", "dumbarton_quarry")
        already_set.official_alert_configured = True
        memorial = Campground(
            provider="san_mateo",
            external_id="azalea_flat",
            park_name="San Mateo County Memorial Park",
            campground_name="Azalea Flat",
            coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
            booking_url="https://secure.itinio.com/sanmateo/memorial-park",
        )
        session.add_all([anthony, del_valle, already_set, memorial])
        session.commit()
        for campground in (anthony, del_valle, already_set, memorial):
            session.refresh(campground)

        active = HumanAction(
            provider=memorial.provider,
            campground_external_id=memorial.external_id,
            campground_name=memorial.campground_name,
            action_type="human_verification",
            status="awaiting_verification",
            title="Complete the human check",
            action_url=memorial.booking_url,
        )
        resolved = HumanAction(
            provider=memorial.provider,
            campground_external_id=memorial.external_id,
            campground_name=memorial.campground_name,
            action_type="sign_in",
            status="verified",
            title="Old resolved sign-in",
            action_url=memorial.booking_url,
        )
        session.add_all([active, resolved])
        session.commit()
        session.refresh(active)

        result = command_center_snapshot(session)

        assert result["action_count"] == 3
        assert [item["kind"] for item in result["actions"]] == [
            "human_verification",
            "official_alert_setup",
            "official_alert_setup",
        ]
        assert result["human_action"]["id"] == active.id
        assert result["actions"][0]["campground_id"] == memorial.id
        setup_by_name = {
            item["campground_name"]: item
            for item in result["actions"]
            if item["kind"] == "official_alert_setup"
        }
        assert set(setup_by_name) == {"Anthony Chabot", "Del Valle"}
        assert setup_by_name["Anthony Chabot"]["id"] == (
            f"official-alert:{anthony.id}"
        )
        assert setup_by_name["Anthony Chabot"]["campground_id"] == anthony.id
        assert setup_by_name["Anthony Chabot"]["provider"] == "reserve_america"
        assert setup_by_name["Anthony Chabot"]["park_name"] == (
            "East Bay Regional Parks"
        )
        assert setup_by_name["Anthony Chabot"]["action_url"].startswith(
            "https://www.reserveamerica.com/"
        )
        assert setup_by_name["Anthony Chabot"]["status"] == "pending"


def test_provider_evidence_removes_only_verified_park_action(tmp_path):
    with Session(_engine(tmp_path)) as session:
        anthony = _official_alert_park("Anthony Chabot", "anthony_chabot")
        del_valle = _official_alert_park("Del Valle", "del_valle")
        session.add_all([anthony, del_valle])
        session.commit()
        session.refresh(anthony)
        session.refresh(del_valle)

        before = command_center_snapshot(session)
        assert {
            item["campground_id"]
            for item in before["actions"]
            if item["kind"] == "official_alert_setup"
        } == {anthony.id, del_valle.id}

        response = apply_notification_evidence(
            session,
            parse_notification_cards(
                [
                    {
                        "facility": "Anthony Chabot, CA",
                        "status": "Unavailable",
                        "arrival": "Fri, Aug 07, 2026",
                        "nights": "2 Night(s)",
                        "notification_key": "notification-1",
                    }
                ]
            ),
        )
        assert response["ok"] is True

        after = command_center_snapshot(session)
        assert after["action_count"] == 1
        assert after["actions"][0]["id"] == f"official-alert:{del_valle.id}"
        session.refresh(anthony)
        session.refresh(del_valle)
        assert anthony.official_alert_configured is True
        assert del_valle.official_alert_configured is False


def test_live_inventory_watcher_makes_provider_alert_optional(tmp_path):
    settings = get_settings()
    original = {
        "enable_network_polling": settings.enable_network_polling,
        "permitted_polling_providers": settings.permitted_polling_providers,
        "permitted_polling_campgrounds": settings.permitted_polling_campgrounds,
    }
    settings.enable_network_polling = True
    settings.permitted_polling_providers = "reserve_america"
    settings.permitted_polling_campgrounds = "dumbarton_quarry"
    try:
        with Session(_engine(tmp_path)) as session:
            dumbarton = _official_alert_park(
                "Dumbarton Quarry",
                "dumbarton_quarry",
            )
            dumbarton.attributes = {
                **(dumbarton.attributes or {}),
                "permit_recurring_poll": True,
            }
            session.add(dumbarton)
            session.commit()

            result = command_center_snapshot(session)

            assert result["action_count"] == 0
            assert result["actions"] == []
    finally:
        for key, value in original.items():
            setattr(settings, key, value)


def test_private_county_checks_are_separate_from_blocking_actions_without_migration(
    tmp_path,
    monkeypatch,
):
    # This scenario is the NOT-live-polled county era; the developer's real
    # .env may allowlist county polling, which would correctly turn these
    # legacy browsing rows into blockers. Pin polling off for the test.
    settings = get_settings()
    monkeypatch.setattr(settings, "enable_network_polling", False)
    monkeypatch.setattr(settings, "permitted_polling_providers", "")
    private_detail = (
        "Open the private official page, complete any human verification, "
        "and inspect availability yourself. This does not enable automatic "
        "inventory or Telegram alerts."
    )
    with Session(_engine(tmp_path)) as session:
        uvas = Campground(
            provider="santa_clara",
            external_id="uvas_canyon",
            park_name="Uvas Canyon County Park",
            campground_name="Uvas Canyon",
            coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
            booking_url="https://gooutsideandplay.org/",
        )
        session.add(uvas)
        session.commit()
        session.refresh(uvas)

        legacy_private = HumanAction(
            provider=uvas.provider,
            campground_external_id=uvas.external_id,
            campground_name=uvas.campground_name,
            action_type="human_verification",
            status="pending",
            title="Check Uvas Canyon",
            detail=private_detail,
            action_url=uvas.booking_url,
        )
        explicit_private = HumanAction(
            provider=uvas.provider,
            campground_external_id=uvas.external_id,
            campground_name=uvas.campground_name,
            action_type=PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
            status="awaiting_verification",
            title="Browse Uvas Canyon inventory",
            action_url=uvas.booking_url,
        )
        provider_failure = HumanAction(
            provider=uvas.provider,
            campground_external_id=uvas.external_id,
            campground_name=uvas.campground_name,
            action_type="human_verification",
            status="pending",
            title="Human verification required",
            detail="The provider returned a human verification challenge.",
            action_url=uvas.booking_url,
        )
        sign_in = HumanAction(
            provider=uvas.provider,
            campground_external_id=uvas.external_id,
            campground_name="Santa Clara County account",
            action_type="sign_in",
            status="pending",
            title="Complete Santa Clara County sign-in",
            action_url="https://gooutsideandplay.org/reservations/MyAccount.asp",
        )
        session.add_all(
            [legacy_private, explicit_private, provider_failure, sign_in]
        )
        session.commit()

        result = command_center_snapshot(session)

        assert result["action_count"] == 2
        assert {item["id"] for item in result["actions"]} == {
            provider_failure.id,
            sign_in.id,
        }
        assert result["human_action"]["id"] == sign_in.id
        assert result["private_check_count"] == 2
        assert {item["id"] for item in result["private_checks"]} == {
            legacy_private.id,
            explicit_private.id,
        }
        assert {
            item["action_type"] for item in result["private_checks"]
        } == {PRIVATE_INVENTORY_CHECK_ACTION_TYPE}
        assert {
            item["action_url"] for item in result["private_checks"]
        } == {SANTA_CLARA_PRIVATE_INVENTORY_URL}

        # Classification is a projection: current legacy rows do not require
        # a destructive migration merely to stop blocking the owner.
        session.refresh(legacy_private)
        assert legacy_private.action_type == "human_verification"
