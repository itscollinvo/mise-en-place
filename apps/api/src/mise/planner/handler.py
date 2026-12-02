"""The `generate_plan` job handler. Importing this module registers it with the worker."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mise.db.engine import get_sessionmaker
from mise.db.ingredients import SqlIngredientMatcher
from mise.db.pantry import SqlPantryRepo
from mise.db.planner_pool import SqlPoolRepo
from mise.db.plans import SqlPlanRepo
from mise.db.prices import SqlPriceRepo
from mise.db.profiles import SqlProfileRepo
from mise.db.recipes import SqlRecipeRepo
from mise.jobs.errors import PermanentJobError
from mise.jobs.handlers import register
from mise.jobs.queue import Job, JobResult
from mise.planner.plan_job import FillScope, PlanDeps, Quoter, run_plan
from mise.pricing.deadline import DeadlinePriceProvider
from mise.pricing.deps import get_llm_client
from mise.pricing.llm_provider import LLMPriceProvider
from mise.pricing.service import PriceService


async def run_generate_plan(
    job: Job, sessionmaker: async_sessionmaker[AsyncSession] | None = None
) -> JobResult:
    """Run one plan job on its own session. Tests pass their own sessionmaker."""
    if job.user_id is None:
        raise PermanentJobError("job has no user")
    uid = job.user_id
    maker = sessionmaker or get_sessionmaker()
    async with maker() as session:
        prices = SqlPriceRepo(session)
        llm = get_llm_client()

        def quoter_for(slack: Callable[[], float]) -> Quoter:
            provider = DeadlinePriceProvider(
                LLMPriceProvider(llm, uid), slack, before=session.commit
            )
            return PriceService(prices, provider)

        @asynccontextmanager
        async def fill_scope() -> AsyncIterator[FillScope]:
            async with maker() as fill_session:
                yield FillScope(
                    SqlIngredientMatcher(fill_session),
                    SqlPoolRepo(fill_session),
                    SqlRecipeRepo(fill_session),
                    fill_session.commit,
                )

        deps = PlanDeps(
            plans=SqlPlanRepo(session),
            profiles=SqlProfileRepo(session),
            pool=SqlPoolRepo(session),
            recipes=SqlRecipeRepo(session),
            pantry=SqlPantryRepo(session),
            prices=prices,
            quoter_for=quoter_for,
            llm=llm,
            fill_scope=fill_scope,
            commit=session.commit,
        )
        return await run_plan(job, deps)


@register("generate_plan")
async def generate_plan(job: Job) -> JobResult:
    return await run_generate_plan(job)
