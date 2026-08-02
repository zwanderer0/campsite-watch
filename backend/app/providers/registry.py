"""Provider registry."""
from __future__ import annotations

from backend.app.models.schemas import ProviderKey
from backend.app.providers.base import BaseProvider
from backend.app.providers.recreation_gov import RecreationGovProvider
from backend.app.providers.reserve_america import ReserveAmericaProvider
from backend.app.providers.reserve_california import ReserveCaliforniaProvider
from backend.app.providers.san_mateo import SanMateoProvider
from backend.app.providers.santa_clara import SantaClaraProvider

_PROVIDERS: dict[str, BaseProvider] = {
    ProviderKey.SANTA_CLARA.value: SantaClaraProvider(),
    ProviderKey.RESERVE_CALIFORNIA.value: ReserveCaliforniaProvider(),
    ProviderKey.RESERVE_AMERICA.value: ReserveAmericaProvider(),
    ProviderKey.RECREATION_GOV.value: RecreationGovProvider(),
    ProviderKey.SAN_MATEO.value: SanMateoProvider(),
}


def get_provider(key: str) -> BaseProvider:
    if key not in _PROVIDERS:
        raise KeyError(f"Unknown provider: {key}")
    return _PROVIDERS[key]


def all_providers() -> dict[str, BaseProvider]:
    return dict(_PROVIDERS)
