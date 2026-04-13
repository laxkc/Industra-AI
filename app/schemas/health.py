from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Mirrors web/lib/types.ts → HealthResponse."""

    status: str
    postgres_connected: bool
    postgres_message: str
    redis_connected: bool
    redis_message: str
    weaviate_connected: bool
    weaviate_message: str
    search_backend: str
    collection_name: str
