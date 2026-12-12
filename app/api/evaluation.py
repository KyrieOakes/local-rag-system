"""Read a content-addressed, local evaluation replay without running inference."""
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path

from fastapi import APIRouter, HTTPException, Path as PathParam, Request, Response

from app.core.config import settings

router = APIRouter(prefix="/evaluation", tags=["evaluation"])
REPLAYS = Path("data/processed/vcsum/recovery/replays")
MAX_BYTES = 3 * 1024 * 1024


@router.get("/replays/{key}", response_class=Response)
def replay(request: Request, key: str = PathParam(pattern=r"^[0-9a-f]{64}$")) -> Response:
    # Aggregates are public. Local examples contain original excerpts.
    try:
        local = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local and not settings.app_api_key:
        raise HTTPException(403, "逐题记录仅限本机或已启用密钥的服务访问。")

    path = REPLAYS / f"{key}.json"
    try:
        if REPLAYS.is_symlink() or path.is_symlink() or not path.is_file():
            raise FileNotFoundError
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise HTTPException(404, "本机没有这次评估的逐题记录。") from exc

    if len(data) > MAX_BYTES or sha256(data).hexdigest() != key:
        raise HTTPException(409, "逐题记录与报告不匹配，请重新导出。")
    return Response(data, media_type="application/json",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
