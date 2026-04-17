import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from gateway.config import BACKEND_URL
from gateway.utils.backend import internal_headers
from gateway.utils.errors import normalize_response_body

router = APIRouter()


@router.get("/health")
async def health() -> JSONResponse:
    """Proxy health check to the backend."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{BACKEND_URL}/health", headers=internal_headers())
            return JSONResponse(content=normalize_response_body(resp), status_code=resp.status_code)
    except httpx.ConnectError:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "backend_unavailable", "message": "Backend service is unreachable."}},
        )
    except httpx.TimeoutException:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "backend_timeout", "message": "Backend health check timed out."}},
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=502,
            content={"error": {"code": "bad_gateway", "message": str(exc)}},
        )
