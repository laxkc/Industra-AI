import redis as redis_lib
import weaviate

from fastapi import APIRouter

from app.config import REDIS_URL, SEARCH_BACKEND, WEAVIATE_COLLECTION, WEAVIATE_URL
from app.database import check_connection
from app.schemas.health import HealthResponse

router = APIRouter()


def _check_redis() -> tuple[bool, str]:
    try:
        client = redis_lib.from_url(REDIS_URL, socket_connect_timeout=2)
        client.ping()
        return True, "Connected"
    except Exception as exc:
        return False, str(exc)


def _check_weaviate() -> tuple[bool, str]:
    try:
        client = weaviate.connect_to_local(
            host="localhost",
            port=8080,
            grpc_port=50051,
        )
        client.is_ready()
        client.close()
        return True, "Connected"
    except Exception as exc:
        return False, str(exc)


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    pg_ok, pg_msg = check_connection()
    redis_ok, redis_msg = _check_redis()
    weaviate_ok, weaviate_msg = _check_weaviate()

    all_ok = pg_ok and redis_ok
    status = "ok" if all_ok else "degraded"

    return HealthResponse(
        status=status,
        postgres_connected=pg_ok,
        postgres_message=pg_msg,
        redis_connected=redis_ok,
        redis_message=redis_msg,
        weaviate_connected=weaviate_ok,
        weaviate_message=weaviate_msg,
        search_backend=SEARCH_BACKEND,
        collection_name=WEAVIATE_COLLECTION,
    )
