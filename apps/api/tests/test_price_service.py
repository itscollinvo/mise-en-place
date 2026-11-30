import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from mise.config import Settings
from mise.db.prices import EstimateRow, OverrideRow
from mise.llm.client import FIXTURE_DIR, LLMClient
from mise.llm.errors import LLMBudgetExceeded, LLMFixtureMissing
from mise.pricing.llm_provider import (
    LLM_CONFIDENCE_CAP,
    LLM_PRICE_TTL,
    MAX_PACKAGE_PRICE_CENTS,
    LLMPriceProvider,
)
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.pricing.service import PriceService, UnknownIngredientError
from price_fakes import NOW, OTHER, USER, FakePriceRepo, FakeProvider, ing

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def est(
    info: IngredientInfo, region: str, cents: int, expires: Any = NOW + timedelta(days=5)
) -> EstimateRow:
    return EstimateRow(info.id, region, info.package_unit, cents, 0.4, expires)


def service(repo: FakePriceRepo, provider: Any) -> PriceService:
    return PriceService(repo, provider, clock=lambda: NOW)


# --- resolution order ---


async def test_override_beats_cache_beats_seed_beats_llm() -> None:
    a, b, c, d = ing(1), ing(2), ing(3), ing(4)
    repo = FakePriceRepo([a, b, c, d])
    repo.overrides[USER, a.id] = OverrideRow(a.id, 111, None, None, None, NOW)
    repo.estimates += [
        est(a, "941", 222),
        est(a, "000", 333),
        est(b, "941", 444),
        est(b, "000", 555),
        est(c, "000", 666),
    ]
    provider = FakeProvider(cents=777)
    quotes = await service(repo, provider).quote(USER, [a.id, b.id, c.id, d.id], "941")
    got = {q.ingredient_id: (q.source, q.package_price_cents) for q in quotes}
    assert got == {
        a.id: ("user", 111),
        b.id: ("llm", 444),
        c.id: ("seed", 666),
        d.id: ("llm", 777),
    }
    # Only the ingredient with no price at all reached the provider.
    assert [[i.id for i in call] for call in provider.calls] == [[d.id]]


async def test_expired_cache_falls_through_to_seed() -> None:
    a = ing(1)
    repo = FakePriceRepo([a])
    repo.estimates += [est(a, "941", 222, expires=NOW - timedelta(seconds=1)), est(a, "000", 333)]
    provider = FakeProvider()
    (q,) = await service(repo, provider).quote(USER, [a.id], "941")
    assert (q.source, q.package_price_cents) == ("seed", 333)
    assert provider.calls == []


async def test_other_users_override_is_ignored() -> None:
    a = ing(1)
    repo = FakePriceRepo([a])
    repo.overrides[OTHER, a.id] = OverrideRow(a.id, 1, None, None, None, NOW)
    repo.estimates.append(est(a, "000", 333))
    (q,) = await service(repo, FakeProvider()).quote(USER, [a.id], "941")
    assert q.source == "seed"


async def test_override_with_own_package_uses_it() -> None:
    a = ing(1)
    repo = FakePriceRepo([a])
    repo.overrides[USER, a.id] = OverrideRow(a.id, 500, Decimal(2), "lb", "Costco", NOW)
    (q,) = await service(repo, FakeProvider()).quote(USER, [a.id], "941")
    assert (q.package_size, q.package_unit, q.confidence) == (Decimal(2), "lb", 1.0)


async def test_llm_estimates_are_written_to_regional_cache() -> None:
    a = ing(1)
    repo = FakePriceRepo([a])
    await service(repo, FakeProvider(cents=250)).quote(USER, [a.id], "941")
    assert [(region, [q.package_price_cents for q in qs]) for region, qs in repo.saved] == [
        ("941", [250])
    ]


async def test_seed_hit_is_not_written_back() -> None:
    a = ing(1)
    repo = FakePriceRepo([a])
    repo.estimates.append(est(a, "000", 333))
    await service(repo, FakeProvider()).quote(USER, [a.id], "941")
    assert repo.saved == []


async def test_unknown_ingredient_raises() -> None:
    repo = FakePriceRepo([ing(1)])
    with pytest.raises(UnknownIngredientError):
        await service(repo, FakeProvider()).quote(USER, [uuid.UUID(int=99)], "941")


async def test_duplicate_ids_are_quoted_once_in_request_order() -> None:
    a, b = ing(1), ing(2)
    repo = FakePriceRepo([a, b])
    quotes = await service(repo, FakeProvider()).quote(USER, [b.id, a.id, b.id], "941")
    assert [q.ingredient_id for q in quotes] == [b.id, a.id]


# --- batching ---


@pytest.mark.parametrize(
    ("count", "calls"), [(1, [1]), (20, [20]), (21, [20, 1]), (45, [20, 20, 5])]
)
async def test_llm_batches_of_at_most_20(count: int, calls: list[int]) -> None:
    infos = [ing(i + 1) for i in range(count)]
    repo = FakePriceRepo(infos)
    provider = FakeProvider()
    quotes = await service(repo, provider).quote(USER, [i.id for i in infos], "941")
    assert [len(c) for c in provider.calls] == calls
    assert len(quotes) == count


async def test_failed_batch_leaves_those_ingredients_unpriced() -> None:
    infos = [ing(i + 1) for i in range(25)]

    class Flaky(FakeProvider):
        async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
            if not self.calls:
                self.calls.append(ingredients)
                raise LLMBudgetExceeded("cap")
            return await super().quote(ingredients, zip3)

    quotes = await service(FakePriceRepo(infos), Flaky()).quote(USER, [i.id for i in infos], "941")
    assert len(quotes) == 5


# --- LLM provider: clamp rule, confidence, fixture mode ---


class StubClient:
    """Stands in for LLMClient.call with canned data. Counts calls."""

    def __init__(self, prices: list[dict[str, Any]]) -> None:
        self.prices = prices
        self.calls = 0

    async def call(self, **kw: Any) -> Any:
        self.calls += 1
        return type("R", (), {"data": {"prices": self.prices}})()


def provider_with(prices: list[dict[str, Any]]) -> LLMPriceProvider:
    return LLMPriceProvider(StubClient(prices), USER, clock=lambda: NOW)  # type: ignore[arg-type]


async def test_clamp_drops_out_of_range_prices() -> None:
    infos = [ing(i, f"item {i}") for i in range(1, 7)]
    prices = [
        {"name": "item 1", "package_price_cents": 0, "confidence": 0.9},
        {"name": "item 2", "package_price_cents": -5, "confidence": 0.9},
        {"name": "item 3", "package_price_cents": MAX_PACKAGE_PRICE_CENTS + 1, "confidence": 0.9},
        {"name": "item 4", "package_price_cents": MAX_PACKAGE_PRICE_CENTS, "confidence": 0.9},
        {"name": "item 5", "package_price_cents": 1, "confidence": 0.9},
        {"name": "item 6", "package_price_cents": 399, "confidence": 0.9},
    ]
    quotes = await provider_with(prices).quote(infos, "941")
    assert {q.ingredient_id.int: q.package_price_cents for q in quotes} == {
        4: MAX_PACKAGE_PRICE_CENTS,
        5: 1,
        6: 399,
    }


async def test_llm_results_are_low_confidence_and_expire_in_30_days() -> None:
    prices = [{"name": "Item 1", "package_price_cents": 300, "confidence": 0.99}]
    (q,) = await provider_with(prices).quote([ing(1, "item 1")], "941")
    assert q.source == "llm"
    assert q.confidence == LLM_CONFIDENCE_CAP
    assert q.expires_at == NOW + LLM_PRICE_TTL == NOW + timedelta(days=30)


async def test_unmatched_and_duplicate_names_are_ignored() -> None:
    prices = [
        {"name": "who is this", "package_price_cents": 300, "confidence": 0.5},
        {"name": "item 1", "package_price_cents": 300, "confidence": 0.5},
        {"name": "item 1", "package_price_cents": 900, "confidence": 0.5},
    ]
    quotes = await provider_with(prices).quote([ing(1, "item 1")], "941")
    assert [q.package_price_cents for q in quotes] == [300]


async def test_provider_skips_ingredients_without_catalog_package_and_rejects_big_batches() -> None:
    stub = StubClient([])
    p = LLMPriceProvider(stub, USER, clock=lambda: NOW)  # type: ignore[arg-type]
    assert await p.quote([ing(1, package_size=None, package_unit=None)], "941") == []
    assert stub.calls == 0
    with pytest.raises(ValueError):
        await p.quote([ing(i) for i in range(1, 22)], "941")


FIXTURE_ITEMS = [
    ing(1, "yellow onion", package_size=Decimal(3), package_unit="lb"),
    ing(2, "whole milk", package_size=Decimal(1), package_unit="gal"),
    ing(3, "saffron", package_size=Decimal("0.03"), package_unit="oz"),
]


def fixture_client(fixture_dir: Path = FIXTURE_DIR) -> LLMClient:
    s = Settings(_env_file=None, LLM_MODE="fixture")  # type: ignore[call-arg]
    return LLMClient(s, fixture_dir=fixture_dir)


async def test_llm_path_through_fixture_mode_client() -> None:
    """Replays tests/fixtures/llm/price_ingredients.<hash>.json (see the README to re-record).

    The fixture answers 'saffron' with a price above the cap, so it is dropped.
    """
    provider = LLMPriceProvider(fixture_client(), USER, clock=lambda: NOW)
    quotes = await provider.quote(FIXTURE_ITEMS, "941")
    got = {q.ingredient_id.int: q for q in quotes}
    assert set(got) == {1, 2}
    assert got[1].package_price_cents == 349
    assert got[1].package_size == Decimal(3)
    assert got[2].package_price_cents == 429
    assert all(q.confidence <= LLM_CONFIDENCE_CAP for q in quotes)


async def test_changed_prompt_needs_a_new_fixture(tmp_path: Path) -> None:
    provider = LLMPriceProvider(fixture_client(tmp_path), USER, clock=lambda: NOW)
    with pytest.raises(LLMFixtureMissing):
        await provider.quote(FIXTURE_ITEMS, "941")
