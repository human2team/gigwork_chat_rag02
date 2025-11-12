from fastapi import APIRouter, Request, Depends
from typing import Union
from common.logger import logger
from common.constant import Const
from common.util import format_datetime, get_server_keys, chk_server_Key
from restful.resp import BaseModel, Common, rsError

router = APIRouter()

@router.get("/doc_query/{docid}", response_model=Union[Common, BaseModel])
async def get_doc(docid: int, request: Request): # , serverkeyArr: list[str] = Depends(get_server_keys)):
    try:
        err = chk_server_Key(request.app.state.serverkeyArr, request) # err = chk_server_Key(serverkeyArr, request)
        if err:
            return rsError(Const.CODE_NOT_FOUND, err)
        pool = request.app.state.pool
        async with pool.acquire() as conn:
            result = await conn.fetchrow(
                "SELECT id, title, content, metadata, created_at FROM docs WHERE id = $1",
                docid
            )
        if not result:
            return rsError(Const.CODE_NOT_FOUND, Const.MSG_NOT_FOUND)
        rec = dict(result)
        rec['created_at'] = format_datetime(rec.get('created_at'))
        return { "rs": rec }
    except Exception as e:
        logger.exception("doc_query Error : %s", e)
        return rsError(Const.CODE_NOT_OK, str(e), True)
