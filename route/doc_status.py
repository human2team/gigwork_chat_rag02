from fastapi import APIRouter, Request, Depends
from common.constant import Const
from common.util import get_server_keys, chk_server_Key
from restful.resp import BaseModel, Common, rsError

router = APIRouter()

# serverkeyArr list[str]처럼 기본값 없는 일반 파라미터는 FastAPI가 "요청 바디"로 해석하려고 해서 
# GET 요청(바디 없음)에 대해 422가 발생
# Depends(get_server_keys)로 바꾸면 FastAPI는 해당 파라미터를 "의존성"으로 간주하고
# 바디를 기대하지 않고 대신 get_server_keys()를 호출하여 반환값을 주입
@router.get("/doc_status")
async def get_stats(request: Request): # , serverkeyArr: list[str] = Depends(get_server_keys)):
    err = chk_server_Key(request.app.state.serverkeyArr, request) # err = chk_server_Key(serverkeyArr, request)
    if err:
        return rsError(Const.CODE_NOT_FOUND, err)
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        total_docs = await conn.fetchval("SELECT COUNT(*) FROM docs")
        db_size = await conn.fetchval(
            "SELECT pg_size_pretty(pg_database_size(current_database()))"
        )
    return {
        "rs": {
            "total_documents": total_docs,
            "database_size": db_size
        }
    }
