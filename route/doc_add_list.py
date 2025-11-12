from fastapi import APIRouter, Request, Depends
import json
from typing import List, Optional, Union
from common.logger import logger
from common.constant import Const
from common.util import format_datetime, get_server_keys, chk_server_Key
from common.embed import prepare_embedding_param, get_embedding
from restful.rqst import DocCreate
from restful.resp import BaseModel, Common, rsError

router = APIRouter()

@router.post("/doc_add_list", response_model=Union[Common, BaseModel])
async def create_doc_list(docs: List[DocCreate], request: Request): #, serverkeyArr: list[str] = Depends(get_server_keys)):
    try:
        err = chk_server_Key(request.app.state.serverkeyArr, request) # err = chk_server_Key(serverkeyArr, request)
        if err:
            return rsError(Const.CODE_NOT_FOUND, err)
        inserted_ids = []
        pool = request.app.state.pool
        async with pool.acquire() as conn:
            async with conn.transaction():
                for d in docs:
                    embedding = get_embedding(d.content)
                    use_inline, emb_param = prepare_embedding_param(embedding)
                    if not use_inline:
                        result = await conn.fetchval(
                            """
                            INSERT INTO docs (title, content, embedding, metadata)
                            VALUES ($1, $2, $3, $4)
                            RETURNING id
                            """,
                            d.title, d.content, emb_param, json.dumps(d.metadata)
                        )
                    else:
                        sql = f"""
                            INSERT INTO docs (title, content, embedding, metadata)
                            VALUES ($1, $2, '{emb_param}'::vector, $3)
                            RETURNING id
                        """
                        result = await conn.fetchval(sql, d.title, d.content, json.dumps(d.metadata))
                    inserted_ids.append(result)
        return {
            "rs": {
                "inserted_ids": inserted_ids,
                "count": len(inserted_ids)
            }
        }
    except Exception as e:
        logger.exception("doc_query Error : %s", e)
        return rsError(Const.CODE_NOT_OK, str(e), True)
