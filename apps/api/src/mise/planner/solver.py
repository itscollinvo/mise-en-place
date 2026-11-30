"""Database-independent weekly CP-SAT planner (SSD 6.4)."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise

from ortools.sat.python import cp_model

from mise.planner.ingredients import (
    MILLI,
    Supply,
    UnpricedRecipe,
    recipe_quantities,
    supplies_for,
)
from mise.planner.pool import PoolResult
from mise.planner.weights import DEFAULT_WEIGHTS, PlannerWeights
from mise.pricing.packages import STAPLES_ALLOWANCE_CENTS, PurchaseLine, plan_cost, purchase_line
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.schemas.pantry import PantryItemIn, PantryItemOut
from mise.schemas.recipes import RecipeOut

DAYS = 7
TEXTURE_GROUPS = (
    frozenset({"crispy", "crunchy"}),
    frozenset({"creamy", "saucy", "soupy"}),
    frozenset({"tender", "chewy"}),
)


class SolveStatus(StrEnum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"
    INFEASIBLE = "infeasible"
    UNKNOWN = "unknown"
    MODEL_INVALID = "model_invalid"


@dataclass(frozen=True)
class LockedMeal:
    recipe_id: uuid.UUID
    leftover_of: uuid.UUID | None = None  # Producer recipe ID, on the previous day.


@dataclass(frozen=True)
class PlannedMeal:
    day: int
    recipe_id: uuid.UUID
    servings: int
    leftover_from_day: int | None


@dataclass(frozen=True)
class WeekSolution:
    status: SolveStatus
    meals: tuple[PlannedMeal, ...] = ()
    purchases: dict[uuid.UUID, PurchaseLine] = field(default_factory=dict)
    total_cost_cents: int | None = None
    unpriced_recipes: dict[uuid.UUID, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Candidate:
    recipe: RecipeOut
    regular: dict[uuid.UUID, int]
    batch: dict[uuid.UUID, int] | None


def _tag(value: str | None) -> str:
    return value.strip().casefold() if value else ""


def _by_tag(tags: Sequence[str]) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for index, tag in enumerate(tags):
        if tag:
            groups[tag].append(index)
    return groups


def _make_schedule(
    model: cp_model.CpModel,
    candidates: Sequence[_Candidate],
    locked: Mapping[int, LockedMeal],
) -> tuple[
    list[list[cp_model.IntVar]],
    list[cp_model.IntVar],
    dict[tuple[int, int], cp_model.IntVar],
    dict[tuple[int, int], cp_model.IntVar],
]:
    scheduled = [
        [model.new_bool_var(f"dinner_{day}_{r}") for r in range(len(candidates))]
        for day in range(DAYS)
    ]
    for row in scheduled:
        model.add_exactly_one(row)

    selected = [model.new_bool_var(f"selected_{r}") for r in range(len(candidates))]
    for r, used in enumerate(selected):
        model.add(used == sum(row[r] for row in scheduled))

    # One dinner per day lets us match by tag instead of making a variable for every
    # producer/transformer combination. The chosen producer is necessarily the prior dinner.
    producers = _by_tag(
        [_tag(c.recipe.leftover_base_tag) if c.batch is not None else "" for c in candidates]
    )
    transformers = _by_tag([_tag(c.recipe.consumes_leftover_tag) for c in candidates])
    batch: dict[tuple[int, int], cp_model.IntVar] = {}
    reused: dict[tuple[int, int], cp_model.IntVar] = {}
    for tag in sorted(producers.keys() & transformers.keys()):
        for day in range(DAYS - 1):
            for p in producers[tag]:
                batch[day, p] = model.new_bool_var(f"batch_{day}_{p}")
            for t in transformers[tag]:
                reused[day + 1, t] = model.new_bool_var(f"reused_{day + 1}_{t}")
            model.add(
                sum(batch[day, p] for p in producers[tag])
                == sum(reused[day + 1, t] for t in transformers[tag])
            )
    for day, row in enumerate(scheduled):
        for r, dinner in enumerate(row):
            outgoing = batch.get((day, r))
            incoming = reused.get((day, r))
            modes = [mode for mode in (outgoing, incoming) if mode is not None]
            if modes:
                model.add(sum(modes) <= dinner)

    by_id = {c.recipe.id: r for r, c in enumerate(candidates)}
    for day, lock in locked.items():
        locked_r = by_id.get(lock.recipe_id)
        if locked_r is None:
            model.add_bool_or([])
            continue
        model.add(scheduled[day][locked_r] == 1)
        incoming = reused.get((day, locked_r))
        if lock.leftover_of is None:
            if incoming is not None:
                model.add(incoming == 0)
        else:
            locked_p = by_id.get(lock.leftover_of)
            if incoming is None or locked_p is None:
                model.add_bool_or([])
            else:
                model.add(incoming == 1)
                model.add(scheduled[day - 1][locked_p] == 1)
    return scheduled, selected, batch, reused


def _variety(
    model: cp_model.CpModel,
    recipes: Sequence[RecipeOut],
    scheduled: list[list[cp_model.IntVar]],
    selected: list[cp_model.IntVar],
    min_cuisines: int,
) -> list[cp_model.IntVar]:
    def present(indices: Sequence[int], name: str) -> cp_model.IntVar:
        flag = model.new_bool_var(name)
        if indices:
            model.add_max_equality(flag, [selected[r] for r in indices])
        else:
            model.add(flag == 0)
        return flag

    cuisines = []
    for cuisine, indices in _by_tag([_tag(r.cuisine) for r in recipes]).items():
        cuisines.append(present(indices, f"cuisine_{cuisine}"))
        for today, tomorrow in pairwise(scheduled):
            model.add_at_most_one([row[r] for row in (today, tomorrow) for r in indices])
    model.add(sum(cuisines) >= min_cuisines)

    textures = []
    recipe_textures = [{_tag(tag) for tag in recipe.texture_tags} for recipe in recipes]
    for g, group in enumerate(TEXTURE_GROUPS):
        flag = present(
            [r for r, tags in enumerate(recipe_textures) if group & tags], f"texture_{g}"
        )
        model.add(flag == 1)
        textures.append(flag)

    primary_flavors = [_tag(r.flavor_tags[0]) if r.flavor_tags else "" for r in recipes]
    flavors = [
        present(indices, f"flavor_{tag}") for tag, indices in _by_tag(primary_flavors).items()
    ]
    model.add(sum(flavors) >= 3)
    return cuisines + textures + flavors


def _grocery_model(
    model: cp_model.CpModel,
    candidates: Sequence[_Candidate],
    selected: Sequence[cp_model.IntVar],
    batch: Mapping[tuple[int, int], cp_model.IntVar],
    supplies: Mapping[uuid.UUID, Supply],
    perishable: frozenset[uuid.UUID],
    weights: PlannerWeights,
) -> tuple[dict[uuid.UUID, cp_model.IntVar], list[cp_model.LinearExpr], list[cp_model.LinearExpr]]:
    demands: dict[uuid.UUID, list[tuple[int, int, int]]] = defaultdict(list)
    for r, candidate in enumerate(candidates):
        largest = candidate.batch or candidate.regular
        for iid, qty in largest.items():
            demands[iid].append((r, candidate.regular.get(iid, 0), qty))
    batch_counts = [
        sum(batch[d, r] for d in range(DAYS - 1) if (d, r) in batch) for r in range(len(candidates))
    ]
    needs: dict[uuid.UUID, cp_model.IntVar] = {}
    costs = []
    scores = []
    for iid, demands_for_item in demands.items():
        supply = supplies[iid]
        max_need = sum(sorted((qty for _, _, qty in demands_for_item), reverse=True)[:DAYS])
        need = needs[iid] = model.new_int_var(0, max_need, f"need_{iid}")
        model.add(
            need
            == sum(
                normal * selected[r] + (largest - normal) * batch_counts[r]
                for r, normal, largest in demands_for_item
            )
        )
        if iid in perishable and len(demands_for_item) > 1:
            # Both quantities may round to zero at the regular serving size.
            meals_using = sum(
                selected[r] if normal else batch_counts[r] for r, normal, _ in demands_for_item
            )
            shared = model.new_bool_var(f"shared_{iid}")
            model.add(meals_using >= 2).only_enforce_if(shared)
            model.add(meals_using <= 1).only_enforce_if(~shared)
            scores.append(weights.share * MILLI * shared)

        if supply.pantry is None:
            scores.append(weights.pantry * need)
            continue
        stock = min(supply.pantry, max_need)
        if stock:
            pantry_used = model.new_int_var(0, stock, f"pantry_{iid}")
            model.add_min_equality(pantry_used, [need, stock])
            scores.append(weights.pantry * pantry_used)
        if supply.staple:
            continue
        if not supply.size:
            model.add(need <= stock)
            continue

        max_shortfall = max_need - stock
        buy = model.new_int_var(0, max_shortfall, f"buy_{iid}")
        model.add_max_equality(buy, [need - stock, 0])
        max_packages = (max_shortfall + supply.size - 1) // supply.size
        packages = model.new_int_var(0, max_packages, f"packages_{iid}")
        waste = packages * supply.size - buy
        model.add_linear_constraint(waste, 0, supply.size - 1)
        costs.append(packages * supply.price_cents)
        if iid in perishable:
            scores.append(-weights.waste * waste)
    return needs, costs, scores


def solve_week(
    pool: PoolResult,
    recipes: Mapping[uuid.UUID, RecipeOut],
    *,
    household_size: int,
    budget_cents: int,
    catalog: Mapping[uuid.UUID, IngredientInfo],
    quotes: Mapping[uuid.UUID, PriceQuote],
    pantry: Mapping[uuid.UUID, PantryItemIn | PantryItemOut],
    perishable: frozenset[uuid.UUID] = frozenset(),
    liked_cuisines: frozenset[str] = frozenset(),
    locked: Mapping[int, LockedMeal] | None = None,
    staples_allowance_cents: int = STAPLES_ALLOWANCE_CENTS,
    weights: PlannerWeights = DEFAULT_WEIGHTS,
    time_limit_seconds: float = 5.0,
) -> WeekSolution:
    """Solve once from a safety-filtered pool and unscaled recipe details.

    The caller supplies current quotes, catalog staples, and perishable ingredient IDs.
    Load recipe details from the same snapshot as the filtered pool.
    Optional lines are omitted; incomplete required lines are reported as unpriced unless
    pantry/staple coverage is known. Cuisine is case-insensitive and missing cuisine does not
    count toward variety. The first flavor tag is primary.

    The producer must supply a full household's portion of leftovers. The transformer still
    needs its listed ingredients (SSD constraint 4); its leftover base comes from the producer.
    A tagged transformer can also be cooked fresh using its listed ingredients.
    """
    if household_size < 1 or min(budget_cents, staples_allowance_cents) < 0:
        raise ValueError("invalid household size, budget, or staples allowance")
    if time_limit_seconds <= 0:
        raise ValueError("time_limit_seconds must be positive")
    locked = {} if locked is None else locked
    if any(day not in range(DAYS) for day in locked):
        raise ValueError("locked day must be between 0 and 6")

    supplies = supplies_for(catalog, quotes, pantry)
    candidates = []
    unpriced = {}
    pool_cuisines = set()
    for entry in {r.id: r for r in pool.eligible}.values():
        rid = entry.id
        recipe = recipes[rid]
        if recipe.id != rid or recipe.scaled_from_servings is not None:
            raise ValueError("expected unscaled recipe details matching the pool ID")
        if recipe.cook_minutes != entry.cook_minutes or Counter(entry.ingredient_ids) != Counter(
            line.ingredient_id for line in recipe.ingredients
        ):
            raise ValueError(f"recipe {rid} changed after pool filtering")
        if cuisine := _tag(recipe.cuisine):
            pool_cuisines.add(cuisine)
        extra = recipe.leftover_servings or 0
        try:
            regular = recipe_quantities(recipe, household_size, supplies)
        except UnpricedRecipe as exc:
            unpriced[rid] = str(exc)
            continue
        batch = None
        if recipe.yields_leftovers and extra >= household_size and _tag(recipe.leftover_base_tag):
            batch = recipe_quantities(recipe, household_size + extra, supplies)
        candidates.append(_Candidate(recipe, regular, batch))

    if len(candidates) < DAYS or budget_cents < staples_allowance_cents:
        return WeekSolution(SolveStatus.INFEASIBLE, unpriced_recipes=unpriced)

    model = cp_model.CpModel()
    scheduled, selected, batch_vars, reused = _make_schedule(model, candidates, locked)
    variety = _variety(
        model, [c.recipe for c in candidates], scheduled, selected, min(4, len(pool_cuisines))
    )
    needs, costs, ingredient_scores = _grocery_model(
        model, candidates, selected, batch_vars, supplies, perishable, weights
    )
    model.add(sum(costs) + staples_allowance_cents <= budget_cents)
    liked = {_tag(value) for value in liked_cuisines} - {""}
    hits = [selected[r] for r, c in enumerate(candidates) if _tag(c.recipe.cuisine) in liked]
    model.maximize(
        MILLI
        * (
            weights.variety * sum(variety)
            + weights.leftover * sum(reused.values())
            + weights.preference * sum(hits)
        )
        + sum(ingredient_scores)
        - (MILLI // 100) * weights.cost * sum(costs)
    )

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 4
    solver.parameters.max_time_in_seconds = time_limit_seconds
    status = SolveStatus(solver.status_name(solver.solve(model)).lower())
    if status not in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
        return WeekSolution(status, unpriced_recipes=unpriced)

    meals = []
    for day, row in enumerate(scheduled):
        r = next(r for r, var in enumerate(row) if solver.boolean_value(var))
        recipe = candidates[r].recipe
        outgoing, incoming = batch_vars.get((day, r)), reused.get((day, r))
        extra = (
            (recipe.leftover_servings or 0)
            if outgoing is not None and solver.boolean_value(outgoing)
            else 0
        )
        source_day = day - 1 if incoming is not None and solver.boolean_value(incoming) else None
        meals.append(PlannedMeal(day, recipe.id, household_size + extra, source_day))

    purchases = {}
    for iid, need_var in needs.items():
        supply, need = supplies[iid], solver.value(need_var)
        if not need or not supply.size or supply.unit is None:
            continue
        purchases[iid] = purchase_line(
            need_qty=Decimal(need) / MILLI,
            need_unit=supply.unit,
            have_qty=None if supply.pantry is None else Decimal(supply.pantry) / MILLI,
            have_unit=supply.unit,
            package_size=Decimal(supply.size) / MILLI,
            package_unit=supply.unit,
            package_price_cents=supply.price_cents,
            is_staple=supply.staple,
        )
    return WeekSolution(
        status,
        tuple(meals),
        purchases,
        plan_cost(purchases.values(), staples_allowance_cents),
        unpriced,
    )
