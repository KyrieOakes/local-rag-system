"""本机演示身份。每个进程创建随机令牌，空间成员关系每次从数据库验证。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict

from .database import connect

router = APIRouter()


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable


class DemoLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: Literal["u1", "u2"]


@router.post("/auth/demo")
def demo_login(request: Request, body: DemoLogin):
    with connect(request.app.state.settings, row_factory=dict_row) as conn:
        person = conn.execute(
            """
            SELECT u.id AS user_id, u.display_name, m.space_id
            FROM users u JOIN memberships m ON m.user_id=u.id
            WHERE u.id=%s AND m.enabled AND m.role='owner'
            ORDER BY m.space_id LIMIT 1
        """,
            (body.user_id,),
        ).fetchone()
    if not person:
        raise Problem(403, "space_unavailable", "当前账号没有可用空间。")
    return {**person, "access_token": request.app.state.tokens[body.user_id]}


def identity(request: Request) -> str:
    value = request.headers.get("authorization", "")
    for user_id, token in request.app.state.tokens.items():
        if value == "Bearer " + token:
            return user_id
    raise Problem(401, "unauthorized", "请重新进入演示空间。")


User = Annotated[str, Depends(identity)]


def require_access(conn, user: str, space: str, *, write: bool = False) -> None:
    role = conn.execute(
        """
        SELECT role FROM memberships
        WHERE user_id=%s AND space_id=%s AND enabled FOR SHARE
    """,
        (user, space),
    ).fetchone()
    if not role or (write and role["role"] != "owner"):
        raise Problem(403, "forbidden", "无法访问此空间。")
