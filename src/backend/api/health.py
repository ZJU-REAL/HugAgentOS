"""Health-check, readiness, and liveness endpoints."""
from core.foundation.infra.time import utc_now


from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from core.chat.schemas import HealthResponse
from core.foundation.config.settings import settings
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import get_logger
from core.workspace.files.storage import get_storage

logger = get_logger(__name__)

router = APIRouter(tags=["monitoring"])


@router.get("/health", response_model=HealthResponse, summary="健康检查")
async def health_check():
    """
    基础健康检查

    用于监控和负载均衡器的健康检查端点。
    仅检查服务是否响应，不检查依赖。
    """
    return HealthResponse(
        status="healthy",
        service="hugagent",
        timestamp=utc_now().isoformat(),
    )


@router.get("/ready", summary="就绪探针")
async def readiness_check():
    """
    就绪检查（包含依赖检查）

    检查服务及其依赖是否就绪。
    用于 Kubernetes readiness probe。
    """
    checks = {}

    try:
        await run_in_session(lambda db: db.execute(text("SELECT 1")))
        checks["database"] = True
    except Exception as e:
        logger.error("database_health_check_failed", error=str(e))
        checks["database"] = False

    try:
        checks["storage"] = get_storage() is not None
    except Exception as e:
        logger.error("storage_health_check_failed", error=str(e))
        checks["storage"] = False

    if settings.redis.url:
        try:
            from core.foundation.infra.redis import get_redis

            await get_redis().ping()
            checks["redis"] = True
        except Exception as e:
            logger.error("redis_health_check_failed", error=str(e))
            checks["redis"] = False

    checks["user_center"] = True

    all_ready = all(checks.values())
    return JSONResponse(
        status_code=200 if all_ready else 503,
        content={
            "ready": all_ready,
            "checks": checks,
            "timestamp": utc_now().isoformat(),
        },
    )


@router.get("/live", summary="存活探针")
async def liveness_check():
    """
    存活检查（简单响应）

    最简单的存活检查，仅返回服务存活状态。
    用于 Kubernetes liveness probe。
    """
    return {"alive": True, "timestamp": utc_now().isoformat()}
