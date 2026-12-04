"""Database-independent weekly CP-SAT planner (SSD 6.4)."""

import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum

import structlog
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
MIN_ATTEMPT_SECONDS = 0.5
log = structlog.get_logger(__name__)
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
    ERROR = "error"


class SolverKind(StrEnum):
    CPSAT = "cpsat"
    GREEDY = "greedy"


class RelaxedConstraint(StrEnum):
    TEXTURE_MINIMUM = "texture_minimum"
    CUISINE_MINIMUM = "cuisine_minimum"
    CUISINE_ADJACENCY = "cuisine_adjacency"


@dataclass(frozen=True)
class LockedMeal:
    """A day whose recipe is fixed. By default the day also cooks fresh (no leftovers in).

    `leftover_of` fixes the producer recipe on the previous day. The other two flags are
    exclusive with it and with each other: `reuses_leftover` requires leftovers from whichever
    producer the previous day ends up with (a locked dependent whose producer is being
    replaced), and `leftover_free` fixes the recipe only and leaves the leftover link open.
    """

    recipe_id: uuid.UUID
    leftover_of: uuid.UUID | None = None  # Producer recipe ID, on the previous day.
    reuses_leftover: bool = False
    leftover_free: bool = False

    def __post_init__(self) -> None:
        if (self.leftover_of is not None) + self.reuses_leftover + self.leftover_free > 1:
            raise ValueError("a locked meal takes at most one leftover rule")


@dataclass(frozen=True)
class PlannedMeal:
    day: int
    recipe_id: uuid.UUID
    servings: int
    leftover_from_day: int | None


@dataclass(frozen=True)
class WeekSolution:
    """Budget suggestions apply to the reported relaxed constraints on an infeasible result."""

    status: SolveStatus
    meals: tuple[PlannedMeal, ...] = ()
    purchases: dict[uuid.UUID, PurchaseLine] = field(default_factory=dict)
    total_cost_cents: int | None = None
    unpriced_recipes: dict[uuid.UUID, str] = field(default_factory=dict)
    solver: SolverKind = SolverKind.CPSAT
    relaxed_constraints: tuple[RelaxedConstraint, ...] = ()
    min_feasible_budget_cents: int | None = None  # Only a proven minimum.
    feasible_budget_cents: int | None = None  # A feasible amount when optimality is unknown.
    retry_with_ai_fill: bool = False


@dataclass(frozen=True)
class _Candidate:
    recipe: RecipeOut
    regular: dict[uuid.UUID, int]
    batch: dict[uuid.UUID, int] | None


@dataclass(frozen=True)
class _Week:
    candidates: tuple[_Candidate, ...]
    supplies: Mapping[uuid.UUID, Supply]
    unpriced: dict[uuid.UUID, str]
    cuisine_count: int
    household_size: int
    budget_cents: int
    locked: Mapping[int, LockedMeal]
    forbidden: Mapping[int, frozenset[uuid.UUID]]
    staples_allowance_cents: int
    perishable: frozenset[uuid.UUID]
    liked_cuisines: frozenset[str]
    weights: PlannerWeights
    time_limit_seconds: float
    stop_at: float | None = None  # time.monotonic() deadline for the whole solve


@dataclass(frozen=True)
class _VarietyRules:
    min_cuisines: int
    require_textures: bool = True
    max_repeats: int = 0
    relaxed: tuple[RelaxedConstraint, ...] = ()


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
    forbidden: Mapping[int, frozenset[uuid.UUID]],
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
    for day, recipe_ids in forbidden.items():
        for recipe_id in recipe_ids:
            if (banned := by_id.get(recipe_id)) is not None:
                model.add(scheduled[day][banned] == 0)
    for day, lock in locked.items():
        locked_r = by_id.get(lock.recipe_id)
        if locked_r is None:
            model.add_bool_or([])
            continue
        model.add(scheduled[day][locked_r] == 1)
        incoming = reused.get((day, locked_r))
        if lock.leftover_free:
            continue
        if lock.reuses_leftover:
            if incoming is None:
                model.add_bool_or([])
            else:
                model.add(incoming == 1)
        elif lock.leftover_of is None:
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
    rules: _VarietyRules,
) -> list[cp_model.IntVar]:
    def present(indices: Sequence[int], name: str) -> cp_model.IntVar:
        flag = model.new_bool_var(name)
        if indices:
            model.add_max_equality(flag, [selected[r] for r in indices])
        else:
            model.add(flag == 0)
        return flag

    cuisines = []
    repeats = []
    for cuisine, indices in _by_tag([_tag(r.cuisine) for r in recipes]).items():
        cuisines.append(present(indices, f"cuisine_{cuisine}"))
        for day in range(DAYS - 1):
            pair = [scheduled[d][r] for d in (day, day + 1) for r in indices]
            if rules.max_repeats:
                repeat = model.new_bool_var(f"repeat_{day}_{cuisine}")
                model.add(sum(pair) <= 1 + repeat)
                repeats.append(repeat)
            else:
                model.add_at_most_one(pair)
    if repeats:
        model.add(sum(repeats) <= rules.max_repeats)
    model.add(sum(cuisines) >= rules.min_cuisines)

    textures = []
    recipe_textures = [{_tag(tag) for tag in recipe.texture_tags} for recipe in recipes]
    for g, group in enumerate(TEXTURE_GROUPS):
        flag = present(
            [r for r, tags in enumerate(recipe_textures) if group & tags], f"texture_{g}"
        )
        if rules.require_textures:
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
    forbidden: Mapping[int, frozenset[uuid.UUID]] | None = None,
    staples_allowance_cents: int = STAPLES_ALLOWANCE_CENTS,
    weights: PlannerWeights = DEFAULT_WEIGHTS,
    time_limit_seconds: float = 5.0,
    total_time_limit_seconds: float | None = None,
    recover: bool = False,
    allow_ai_fill_retry: bool = False,
) -> WeekSolution:
    """Solve from a safety-filtered pool and matching, unscaled recipe details.

    Optional ingredient lines are omitted from the cost. The producer must yield a full
    household's portion of leftovers. The transformer still needs its listed ingredients
    and may also be cooked fresh. The time limit applies per CP-SAT attempt;
    `total_time_limit_seconds` caps the whole call: attempts are cut to the time left, and no
    further ladder rung, retry request or budget diagnosis starts once it has passed.

    Use recover=True for the relaxation ladder, greedy fallback, and budget diagnosis. The
    greedy attempt uses the same constraints as the CP-SAT attempt that failed. A plan job
    that can run the cheaper AI-fill pass should also set allow_ai_fill_retry=True. If the
    result requests a retry, run AI-fill, apply the same hard filters, refresh prices, and
    call again with the updated pool and allow_ai_fill_retry=False. The household, budget,
    and locked meals should be carried through the retry.

    `forbidden` maps a day to recipes that may not be cooked that day (the plan edits use it to
    list one alternative after another). The greedy fallback cannot honor a locked meal that
    `reuses_leftover` and gives up on it.
    """
    if household_size < 1 or min(budget_cents, staples_allowance_cents) < 0:
        raise ValueError("invalid household size, budget, or staples allowance")
    if time_limit_seconds <= 0:
        raise ValueError("time_limit_seconds must be positive")
    locked = {} if locked is None else locked
    forbidden = {} if forbidden is None else forbidden
    if any(day not in range(DAYS) for day in (*locked, *forbidden)):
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

    week = _Week(
        candidates=tuple(candidates),
        supplies=supplies,
        unpriced=unpriced,
        cuisine_count=len(pool_cuisines),
        household_size=household_size,
        budget_cents=budget_cents,
        locked=locked,
        forbidden={day: frozenset(ids) for day, ids in forbidden.items()},
        staples_allowance_cents=staples_allowance_cents,
        perishable=perishable,
        liked_cuisines=frozenset(_tag(value) for value in liked_cuisines) - {""},
        weights=weights,
        time_limit_seconds=time_limit_seconds,
        stop_at=None
        if total_time_limit_seconds is None
        else time.monotonic() + total_time_limit_seconds,
    )
    strict = _VarietyRules(min(4, week.cuisine_count))
    if recover:
        return _recover_week(week, strict, allow_ai_fill_retry=allow_ai_fill_retry)
    return _solve_cp(week, strict)


def _recover_week(week: _Week, strict: _VarietyRules, *, allow_ai_fill_retry: bool) -> WeekSolution:
    textures = replace(strict, require_textures=False, relaxed=(RelaxedConstraint.TEXTURE_MINIMUM,))
    cuisines = textures
    if strict.min_cuisines > 3:
        cuisines = replace(
            textures, min_cuisines=3, relaxed=(*textures.relaxed, RelaxedConstraint.CUISINE_MINIMUM)
        )
    adjacency = replace(
        cuisines, max_repeats=1, relaxed=(*cuisines.relaxed, RelaxedConstraint.CUISINE_ADJACENCY)
    )
    result = WeekSolution(SolveStatus.INFEASIBLE, unpriced_recipes=week.unpriced)
    for index, rules in enumerate(dict.fromkeys((strict, textures, cuisines, adjacency))):
        if index and _out_of_time(week):
            return result
        result = _try_cp(week, rules)
        if result.status in (SolveStatus.UNKNOWN, SolveStatus.MODEL_INVALID, SolveStatus.ERROR):
            return _solve_greedy(week, rules) or result
        if result.status != SolveStatus.INFEASIBLE:
            return result

    if _out_of_time(week):
        return result  # no time for an AI-fill retry or the budget diagnosis
    if allow_ai_fill_retry:
        return replace(result, retry_with_ai_fill=True)
    cheapest = _try_cp(week, adjacency, minimize_cost=True)
    if cheapest.status == SolveStatus.OPTIMAL:
        return replace(result, min_feasible_budget_cents=cheapest.total_cost_cents)
    if cheapest.status == SolveStatus.FEASIBLE:
        return replace(result, feasible_budget_cents=cheapest.total_cost_cents)
    return result


def _out_of_time(week: _Week) -> bool:
    return week.stop_at is not None and time.monotonic() >= week.stop_at


def _attempt_limit(week: _Week) -> float:
    """Seconds for one CP-SAT attempt: the per-attempt limit, cut to what the total allows."""
    if week.stop_at is None:
        return week.time_limit_seconds
    left = max(week.stop_at - time.monotonic(), MIN_ATTEMPT_SECONDS)
    return min(week.time_limit_seconds, left)


def _try_cp(week: _Week, rules: _VarietyRules, *, minimize_cost: bool = False) -> WeekSolution:
    try:
        return _solve_cp(week, rules, minimize_cost=minimize_cost)
    except Exception:
        log.exception("planner_cpsat_failed", minimize_cost=minimize_cost)
        return WeekSolution(
            SolveStatus.ERROR, unpriced_recipes=week.unpriced, relaxed_constraints=rules.relaxed
        )


def _solve_cp(week: _Week, rules: _VarietyRules, *, minimize_cost: bool = False) -> WeekSolution:
    candidates = week.candidates
    weights = week.weights
    empty = WeekSolution(
        SolveStatus.INFEASIBLE, unpriced_recipes=week.unpriced, relaxed_constraints=rules.relaxed
    )
    if len(candidates) < DAYS or (
        not minimize_cost and week.budget_cents < week.staples_allowance_cents
    ):
        return empty

    model = cp_model.CpModel()
    scheduled, selected, batch_vars, reused = _make_schedule(
        model, candidates, week.locked, week.forbidden
    )
    variety = _variety(model, [c.recipe for c in candidates], scheduled, selected, rules)
    needs, costs, ingredient_scores = _grocery_model(
        model, candidates, selected, batch_vars, week.supplies, week.perishable, weights
    )
    if minimize_cost:
        model.minimize(sum(costs))  # The fixed staples allowance does not affect the optimum.
    else:
        model.add(sum(costs) + week.staples_allowance_cents <= week.budget_cents)
        hits = [
            selected[r]
            for r, c in enumerate(candidates)
            if _tag(c.recipe.cuisine) in week.liked_cuisines
        ]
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
    solver.parameters.max_time_in_seconds = _attempt_limit(week)
    status = SolveStatus(solver.status_name(solver.solve(model)).lower())
    if status not in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
        return replace(empty, status=status)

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
        meals.append(PlannedMeal(day, recipe.id, week.household_size + extra, source_day))

    purchases = _purchases(week.supplies, {iid: solver.value(var) for iid, var in needs.items()})
    return replace(
        empty,
        status=status,
        meals=tuple(meals),
        purchases=purchases,
        total_cost_cents=plan_cost(purchases.values(), week.staples_allowance_cents),
    )


def _purchases(
    supplies: Mapping[uuid.UUID, Supply], demands: Mapping[uuid.UUID, int]
) -> dict[uuid.UUID, PurchaseLine]:
    purchases = {}
    for iid, need in demands.items():
        supply = supplies[iid]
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
    return purchases


def _greedy_locks(
    week: _Week, candidates: Mapping[uuid.UUID, _Candidate]
) -> dict[int, uuid.UUID] | None:
    fixed = {day: lock.recipe_id for day, lock in week.locked.items()}
    for day, lock in week.locked.items():
        if lock.reuses_leftover:
            return None  # the producer is not known yet
        if lock.leftover_of is None:
            continue
        producer = candidates.get(lock.leftover_of)
        transformer = candidates.get(lock.recipe_id)
        previous_lock = week.locked.get(day - 1)
        if (
            day == 0
            or fixed.get(day - 1, lock.leftover_of) != lock.leftover_of
            or (previous_lock is not None and previous_lock.leftover_of is not None)
            or producer is None
            or producer.batch is None
            or transformer is None
            or _tag(producer.recipe.leftover_base_tag)
            != _tag(transformer.recipe.consumes_leftover_tag)
        ):
            return None
        fixed[day - 1] = lock.leftover_of
    reserved = set(fixed.values())
    if len(reserved) != len(fixed) or not reserved <= candidates.keys():
        return None
    return fixed


def _greedy_cost(
    demands: Mapping[uuid.UUID, int], supplies: Mapping[uuid.UUID, Supply]
) -> tuple[int, dict[uuid.UUID, int]] | None:
    """Return whole-package cost and stock remaining in pantry or purchased packages."""
    cost = 0
    available = {}
    for iid, qty in demands.items():
        supply = supplies[iid]
        if supply.pantry is None or supply.staple:
            continue
        packages = 0
        if qty > supply.pantry:
            if not supply.size:
                return None
            packages = (qty - supply.pantry + supply.size - 1) // supply.size
        available[iid] = supply.pantry + packages * supply.size - qty
        cost += packages * supply.price_cents
    return cost, available


def _remaining_cost_floor(
    remaining: Sequence[_Candidate],
    slots: int,
    available: Mapping[uuid.UUID, int],
    supplies: Mapping[uuid.UUID, Supply],
) -> int:
    # Credit every recipe with the full remaining stock and use fractional package costs
    # rounded down. Summing the cheapest distinct options underestimates the real cost
    # even when meals share packages or the same pantry stock.
    if not slots:
        return 0
    floors = []
    for candidate in remaining:
        floor = 0
        for iid, qty in candidate.regular.items():
            supply = supplies[iid]
            if supply.size and not supply.staple and supply.pantry is not None:
                shortfall = max(0, qty - available.get(iid, supply.pantry))
                floor += shortfall * supply.price_cents // supply.size
        floors.append(floor)
    return sum(sorted(floors)[:slots])


def _dinner_variety(recipe: RecipeOut) -> set[tuple[str, str | int]]:
    tags: set[tuple[str, str | int]] = set()
    if cuisine := _tag(recipe.cuisine):
        tags.add(("cuisine", cuisine))
    if recipe.flavor_tags and (flavor := _tag(recipe.flavor_tags[0])):
        tags.add(("flavor", flavor))
    textures = {_tag(tag) for tag in recipe.texture_tags}
    tags.update(("texture", g) for g, group in enumerate(TEXTURE_GROUPS) if textures & group)
    return tags


def variety_score(recipes: Sequence[RecipeOut]) -> float:
    """How varied a week is: distinct cuisines, texture groups and primary flavors in it."""
    tags: set[tuple[str, str | int]] = set()
    for recipe in recipes:
        tags |= _dinner_variety(recipe)
    return float(len(tags))


def _solve_greedy(week: _Week, rules: _VarietyRules) -> WeekSolution | None:
    candidates = {candidate.recipe.id: candidate for candidate in week.candidates}
    if len(candidates) < DAYS:
        return None
    schedule = _greedy_locks(week, candidates)
    if schedule is None:
        return None
    reused = {day for day, lock in week.locked.items() if lock.leftover_of is not None}
    batched = {day - 1 for day in reused}
    demands: Counter[uuid.UUID] = Counter()
    for day, rid in schedule.items():
        candidate = candidates[rid]
        quantities = candidate.batch if day in batched else candidate.regular
        assert quantities is not None  # Guaranteed for locked producers by _greedy_locks.
        demands.update(quantities)

    variety = {rid: _dinner_variety(c.recipe) for rid, c in candidates.items()}
    cuisines = {rid: _tag(c.recipe.cuisine) for rid, c in candidates.items()}
    covered: set[tuple[str, str | int]] = set().union(*(variety[rid] for rid in schedule.values()))
    reserved = set(schedule.values())
    remaining = {rid: c for rid, c in candidates.items() if rid not in reserved}
    budget = week.budget_cents - week.staples_allowance_cents
    initial = _greedy_cost(demands, week.supplies)
    if initial is None or initial[0] > budget:
        return None
    cost, _ = initial
    repeats = sum(
        cuisines[rid] != "" and cuisines[rid] == cuisines[schedule[day + 1]]
        for day, rid in schedule.items()
        if day + 1 in schedule
    )
    if repeats > rules.max_repeats:
        return None

    minimums = {
        "cuisine": rules.min_cuisines,
        "texture": len(TEXTURE_GROUPS) if rules.require_textures else 0,
        "flavor": 3,
    }
    possible = covered.union(*(variety[rid] for rid in remaining))
    if any(sum(group == kind for group, _ in possible) < need for kind, need in minimums.items()):
        return None
    for day in range(DAYS):
        if day in schedule:
            continue
        previous_id = schedule.get(day - 1)
        next_id = schedule.get(day + 1)
        previous = candidates[previous_id] if previous_id is not None else None
        slots = DAYS - len(schedule) - 1
        best: tuple[int, int, uuid.UUID, bool, Counter[uuid.UUID], int] | None = None
        for rid, candidate in remaining.items():
            if rid in week.forbidden.get(day, ()):
                continue
            cuisine = cuisines[rid]
            added_repeats = sum(
                bool(cuisine) and cuisine == cuisines[neighbor]
                for neighbor in (previous_id, next_id)
                if neighbor is not None
            )
            if repeats + added_repeats > rules.max_repeats:
                continue
            new_tags = covered | variety[rid]
            if any(
                sum(group == kind for group, _ in new_tags) + slots < need
                for kind, need in minimums.items()
                if kind != "texture" or not slots
            ):
                continue
            others = [other for other_id, other in remaining.items() if other_id != rid]

            batch_extra = None
            if (
                previous is not None
                and previous.batch is not None
                and day - 1 not in reused
                and day - 1 not in batched
                and _tag(previous.recipe.leftover_base_tag)
                == _tag(candidate.recipe.consumes_leftover_tag)
            ):
                batch_extra = Counter(previous.batch) - Counter(previous.regular)
            for use_leftovers in (False, True) if batch_extra is not None else (False,):
                updated = demands + Counter(candidate.regular)
                if use_leftovers and batch_extra is not None:
                    updated.update(batch_extra)
                priced = _greedy_cost(updated, week.supplies)
                if priced is None:
                    continue
                updated_cost, available = priced
                if (
                    updated_cost > budget
                    or updated_cost + _remaining_cost_floor(others, slots, available, week.supplies)
                    > budget
                ):
                    continue
                points = (
                    week.weights.variety * len(variety[rid] - covered)
                    + week.weights.leftover * use_leftovers
                    + week.weights.share * len(demands.keys() & candidate.regular.keys())
                )
                score = 100 * points - week.weights.cost * (updated_cost - cost)
                choice = (score, -updated_cost, rid, use_leftovers, updated, added_repeats)
                if best is None or choice[:2] > best[:2]:
                    best = choice
        if best is None:
            return None
        _, negative_cost, rid, use_leftovers, demands, added_repeats = best
        schedule[day] = rid
        repeats += added_repeats
        cost = -negative_cost
        covered.update(variety[rid])
        del remaining[rid]
        if use_leftovers:
            reused.add(day)
            batched.add(day - 1)

    meals = tuple(
        PlannedMeal(
            day,
            rid,
            week.household_size
            + ((candidates[rid].recipe.leftover_servings or 0) if day in batched else 0),
            day - 1 if day in reused else None,
        )
        for day, rid in sorted(schedule.items())
    )
    purchases = _purchases(week.supplies, demands)
    total = plan_cost(purchases.values(), week.staples_allowance_cents)
    if total > week.budget_cents or any(
        sum(group == kind for group, _ in covered) < need for kind, need in minimums.items()
    ):
        return None
    return WeekSolution(
        SolveStatus.FEASIBLE,
        meals,
        purchases,
        total,
        week.unpriced,
        solver=SolverKind.GREEDY,
        relaxed_constraints=rules.relaxed,
    )
