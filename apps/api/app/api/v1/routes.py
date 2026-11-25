"""APIRouter aggregator for v1 endpoints."""

from fastapi import APIRouter

from agentlab.api.v1 import agents, experiments, reports, suites

router = APIRouter()
router.include_router(agents.router, prefix="/agents", tags=["agents"])
router.include_router(suites.router, prefix="/suites", tags=["suites"])
router.include_router(experiments.router, prefix="/experiments", tags=["experiments"])
router.include_router(reports.router, prefix="/reports", tags=["reports"])
