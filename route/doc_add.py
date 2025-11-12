from fastapi import APIRouter, Request, Depends
import json
from typing import Optional, List, Union
from common.logger import logger
from common.constant import Const
from common.util import format_datetime, get_server_keys, chk_server_Key
from common.embed import prepare_embedding_param, get_embedding
from restful.rqst import DocCreate
from restful.resp import BaseModel, Common, rsError

router = APIRouter()

@router.post("/doc_add", response_model=Union[Common, BaseModel])
async def create_doc(doc: DocCreate, request: Request): #, serverkeyArr: list[str] = Depends(get_server_keys)):
    try:
        err = chk_server_Key(request.app.state.serverkeyArr, request) # err = chk_server_Key(serverkeyArr, request)
        if err:
            return rsError(Const.CODE_NOT_FOUND, err)
        embedding = get_embedding(doc.content)
        use_inline, emb_param = prepare_embedding_param(embedding)
        pool = request.app.state.pool
        async with pool.acquire() as conn:
            if not use_inline:
                result = await conn.fetchrow(
                    """
                    INSERT INTO docs (title, content, embedding, metadata)
                    VALUES ($1, $2, $3, $4)
                    RETURNING id, title, created_at
                    """,
                    doc.title, doc.content, emb_param, json.dumps(doc.metadata)
                )
            else:
                sql = f"""
                    INSERT INTO docs (title, content, embedding, metadata)
                    VALUES ($1, $2, '{emb_param}'::vector, $3)
                    RETURNING id, title, created_at
                    """
                result = await conn.fetchrow(sql, doc.title, doc.content, json.dumps(doc.metadata))
        try:
            rec = dict(result) if result is not None else {}
        except Exception:
            rec = {
                'id': result['id'],
                'title': result['title'],
                'created_at': result['created_at']
            }
        created_at = format_datetime(rec.get('created_at'))
        return {
            "rs": {
                "id": rec.get('id'),
                "title": rec.get('title'),
                "created_at": created_at
            }
        }
    except Exception as e:
        logger.exception("doc_add Error : %s", e)
        return rsError(Const.CODE_NOT_OK, str(e), True)
