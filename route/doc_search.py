from fastapi import APIRouter, Request, Depends
import os, json, re
from pydantic import BaseModel
from typing import Union, List
from google import genai
from common.logger import logger
from common.constant import Const
from common.util import format_datetime, get_server_keys, chk_server_Key
from common.embed import prepare_embedding_param, get_embedding
from restful.rqst import DocSearch
from restful.resp import BaseModel, Common, rsError

router = APIRouter()

# Initialize a genai client locally (do not import main to avoid cycles)
clientChat = genai.Client(api_key=os.getenv("GENAI_API_KEY")) if os.getenv("GENAI_API_KEY") else None

@router.post("/doc_search", response_model=Union[Common, BaseModel])
async def search_doc(search: DocSearch, request: Request): # , serverkeyArr: list[str] = Depends(get_server_keys)):
    """
    search is expected to be a Pydantic-like object with attributes `query` and `limit`.
    We keep the signature flexible to avoid importing DocSearch from main; FastAPI will still validate.
    """
    try:
        err = chk_server_Key(request.app.state.serverkeyArr, request) # err = chk_server_Key(serverkeyArr, request)
        if err:
            return rsError(Const.CODE_NOT_FOUND, err)
        query_text = getattr(search, 'query', None)
        limit_val = getattr(search, 'limit', 5)
        print(f'[search.query ###]\n{query_text}')
        query_embedding = get_embedding(query_text)
        use_inline, emb_param = prepare_embedding_param(query_embedding)
        pool = request.app.state.pool
        async with pool.acquire() as conn:
            min_similarity = 0.5
            limit = min(limit_val or 0, 5)
            if limit <= 0:
                results = []
            else:
                if not use_inline:
                    sql = """
                        SELECT id, title, content, metadata,
                               1 - (embedding <=> $1::vector) AS similarity
                        FROM docs
                        WHERE embedding IS NOT NULL
                          AND (1 - (embedding <=> $1::vector)) >= $2
                        ORDER BY (1 - (embedding <=> $1::vector)) DESC
                        LIMIT $3
                    """
                    results = await conn.fetch(sql, emb_param, min_similarity, limit)
                else:
                    embedding_literal = emb_param
                    sql = (
                        """
                        SELECT id, title, content, metadata,
                               1 - (embedding <=> '""" + embedding_literal + """'::vector) as similarity
                        FROM docs
                        WHERE embedding IS NOT NULL
                          AND (1 - (embedding <=> '""" + embedding_literal + """'::vector)) >= $1
                        ORDER BY similarity DESC
                        LIMIT $2
                        """
                    )
                    results = await conn.fetch(sql, min_similarity, limit)
            context_items = []
            for r in results:
                try:
                    snippet = r["content"]
                except Exception:
                    snippet = str(r.get("content", ""))
                if isinstance(snippet, str) and len(snippet) > 800:
                    snippet = snippet[:800] + "..."
                context_items.append({
                    "id": r["id"],
                    "title": r.get("title"),
                    "snippet": snippet,
                    "metadata": r.get("metadata"),
                    "similarity": float(r["similarity"])
                })
        print(f'[context_items ###]\n{json.dumps(context_items, ensure_ascii=False, default=str)}')
        system_instruction = (
              "당신은 검색 결과를 종합하여 채팅 UI용으로 간결하고 대화체로 응답하는 도우미입니다. "
              "항상 출처 목록을 포함하세요. 출력은 반드시 유효한 JSON이어야 하며, 키는 다음과 같습니다: "
              "answer(문자열), sources(각 항목은 id(숫자)와 similarity(소수)를 가진 객체 형태의 배열). "
              "답변은 2~4문장으로 간결하게 유지하세요. 정보가 불충분하면 answer에 '정보가 부족합니다.'라고 쓰고 "
              "정보는 충분한데 검색결과가 0이면 '데이터가 없습니다.'라고 하세요. 이 때 sources는 빈 배열로 하세요."
        )
        user_prompt = (
            f"사용자 질의: {query_text}\n\n검색 결과(id, title, snippet, similarity):\n" + json.dumps(context_items, ensure_ascii=False)
            + "\n\n위의 시스템 지침에 따라, 추가 설명 없이 오직 유효한 JSON 객체만 출력하세요."
        )
        if clientChat is None:
            return rsError(Const.CODE_NOT_OK, "LLM client not configured (GENAI_API_KEY missing)")
        response = clientChat.models.generate_content(
            model="gemini-2.5-flash-lite",
            contents=[system_instruction, user_prompt],
            config=genai.types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="application/json",
                response_modalities=["TEXT"],
                automatic_function_calling=genai.types.AutomaticFunctionCallingConfig(disable=True)
            )
        )
        reply_obj = None # Extract reply (simplified)
        try:
            cands = getattr(response, "candidates", None)
            if cands:
                for cand in cands:
                    if isinstance(cand, dict):
                        for k in ("answer", "text", "reply", "content", "message"):
                            v = cand.get(k)
                            if isinstance(v, str) and v.strip():
                                reply_obj = v.strip()
                                break
                        if reply_obj:
                            break
                    else:
                        if hasattr(cand, "text"):
                            val = getattr(cand, "text")
                            if isinstance(val, str) and val.strip():
                                reply_obj = val.strip()
                                break
            if not reply_obj:
                resp_text = str(response)
                first_brace = resp_text.find('{')
                parsed = None
                if first_brace != -1:
                    possible = resp_text[first_brace:]
                    try:
                        parsed = json.loads(possible)
                    except Exception:
                        try:
                            parsed = json.loads(resp_text)
                        except Exception:
                            parsed = None
                if isinstance(parsed, dict):
                    for key in ("answer", "text", "reply", "content"):
                        if key in parsed and isinstance(parsed[key], str) and parsed[key].strip():
                            reply_obj = parsed[key].strip()
                            break
            if not reply_obj:
                resp_text = str(response)
                import re as _re
                hangul_matches = _re.findall(r"[\uac00-\ud7a3\s\.,!?]+", resp_text)
                if hangul_matches:
                    reply_obj = max(hangul_matches, key=len).strip()
            if not isinstance(reply_obj, str):
                reply_obj = str(reply_obj)
            reply_obj = reply_obj.strip()
        except Exception:
            reply_obj = str(response)
        return {
            "rs": [
                {
                    "id": r['id'],
                    "title": r['title'],
                    "content": (r['content'][:200] + "...") if isinstance(r.get('content'), str) else str(r.get('content')),
                    "similarity": float(r['similarity']),
                    "metadata": r.get('metadata')
                }
                for r in results
            ],
            "reply": reply_obj
        }
    except Exception as e:
        logger.exception("doc_query Error : %s", e)
        return rsError(Const.CODE_NOT_OK, str(e), True)
    
# 예) 벡터 검색 : 아래는 필요한 내용도 혼재되어 있으므로 지우지 말 것
# SELECT title, content, 1 - (embedding <=> '[0.1, 0.2, ...]') as similarity
#   FROM docs
#  ORDER BY embedding <=> '[0.1, 0.2, ...]' LIMIT 5
# embedding <=> '[...]' : 벡터 연산자(사용중인 벡터 확장(pgvector 등)에서 정의된 "거리" 연산)
# 값이 작을수록 벡터가 더 가까움. 1 - (거리) : 거리를 유사도로 변환하려는 간단한 연산(거리가 0이면 similarity=1)
# 이 변환은 거리 값이 0..1 범위라는 가정하에 의미가 있음 (모델/메트릭에 따라 값 범위가 다르면 적절하지 않을 수 있음)
# @app.post("/gigwork/doc_search", response_model=Union[resp.Common, resp.BaseModel])
# async def search_doc(search: DocSearch, request: Request):
#     try:
#         err = chk_server_Key(serverkeyArr, request)
#         if err:
#             return resp.rsError(Const.CODE_NOT_FOUND, err)
#         print(f'[search.query ###]\n{search.query}')
#         query_embedding = get_embedding(search.query)
#         use_inline, emb_param = prepare_embedding_param(query_embedding)
#         async with pool.acquire() as conn:
#             min_similarity = 0.5 # enforce minimum similarity threshold and cap limit at 5
#             limit = min(search.limit or 0, 5)
#             if limit <= 0:
#                 results = []
#             else:
#                 if not use_inline: # parameterized: $1 = vector, $2 = min_similarity, $3 = limit
#                     sql = """
#                         SELECT id, title, content, metadata,
#                                1 - (embedding <=> $1::vector) AS similarity
#                         FROM docs
#                         WHERE embedding IS NOT NULL
#                           AND (1 - (embedding <=> $1::vector)) >= $2
#                         ORDER BY (1 - (embedding <=> $1::vector)) DESC
#                         LIMIT $3
#                     """
#                     results = await conn.fetch(sql, emb_param, min_similarity, limit)
#                 else:
#                     embedding_literal = emb_param  # already escaped by prepare_embedding_param
#                     sql = ( # inline literal fallback; $1 = min_similarity, $2 = limit
#                         """
#                         SELECT id, title, content, metadata,
#                                1 - (embedding <=> '""" + embedding_literal + """'::vector) as similarity
#                         FROM docs
#                         WHERE embedding IS NOT NULL
#                           AND (1 - (embedding <=> '""" + embedding_literal + """'::vector)) >= $1
#                         ORDER BY similarity DESC
#                         LIMIT $2
#                         """
#                     )
#                     results = await conn.fetch(sql, min_similarity, limit)
#             # LIMIT $1에 search.limit(예: 5)을 넘기면 SQL은 "최대 5개"를 반환 
#             # 테이블에 5개 이상 행이 있으면 항상 5개가 돌아옴 (유사도 낮아도 상관없음)
#             # 실제로 관련성이 높은 게 3개뿐이면 나머지 2개는 관련성 낮은(또는 유사도 작은) 문서가 채워짐
#             # 즉 현재 쿼리는 "상위 N개"를 가져올 뿐, 유사도 임계값(threshold)으로 필터링하지 않음
#             # 행 전체가 3개뿐이면 3개만 반환. ORDER BY embedding <=> vector 는 벡터 거리(작을수록 가까움)로 정렬
#             # LIMIT는 정렬후 결과 개수를 자름. 필터링(WHERE)을 별도로 명시하지 않으면 적용되지 않음
#             # Variant A: inline embedding literal (replace <EMBEDDING_LITERAL> with your escaped JSON vector)
#             # -- params: $1 = limit, $2 = min_similarity (e.g. 0.5)
#             # SELECT id, title, content, metadata, similarity
#             # FROM (
#             # SELECT id, title, content, metadata,
#             #         1 - (embedding <=> '<EMBEDDING_LITERAL>'::vector) AS similarity
#             # FROM docs
#             # WHERE embedding IS NOT NULL
#             # ) t
#             # WHERE t.similarity >= $2
#             # ORDER BY t.similarity DESC
#             # LIMIT $1;
#             # -- Variant B: parameterized (if your driver supports binding a vector param)
#             # -- params: $1 = embedding_literal_text (e.g. '[0.1,0.2,...]'), $2 = min_similarity (e.g. 0.5), $3 = limit
#             # SELECT id, title, content, metadata,
#             #     1 - (embedding <=> $1::vector) AS similarity
#             # FROM docs
#             # WHERE embedding IS NOT NULL
#             # AND (1 - (embedding <=> $1::vector)) >= $2
#             # ORDER BY similarity DESC
#             # LIMIT $3;
#             context_items = [] # build structured context items (id, title, snippet, similarity)
#             for r in results:
#                 try:
#                     snippet = r["content"]
#                 except Exception:
#                     snippet = str(r.get("content", ""))
#                 if isinstance(snippet, str) and len(snippet) > 800:
#                     snippet = snippet[:800] + "..." # keep snippet reasonably sized to avoid token explosion
#                 context_items.append({
#                     "id": r["id"],
#                     "title": r.get("title"),
#                     "snippet": snippet,
#                     "metadata": r.get("metadata"),
#                     "similarity": float(r["similarity"])
#                 })
#         # safe dump: metadata may contain non-serializable types, use default=str
#         print(f'[context_items ###]\n{json.dumps(context_items, ensure_ascii=False, default=str)}')
#         # 아래는 LLM 관련임. 반드시 명시할 항목을 정리한 것임
#         # - 출력 형식 (반드시 JSON, 키 이름, 타입 등)
#         # - 포함할 필드 (예: answer, sources[id, similarity], optional notes)
#         # - 길이/스타일(예: 대화체, 2~4문장, 친근한 톤)
#         # - 예외 규칙 (모르면 추측하지 말고 "출처없음"을 표시 등)
#         # 간결 버전:
#         # "당신은 채팅형 도우미입니다. 아래 검색 결과를 읽고 사용자의 질문에 대해 사람이 말하듯 자연스럽고 친근한 문장으로 2~4문장 이내로 
#         # 요약해 응답하십시오. 응답은 반드시 유효한 JSON 하나로만 출력하세요. JSON 키는 다음과 같습니다: 
#         # answer (문자열), sources (문서 목록). sources 항목은 각 요소가 {"id": 문서id, "similarity": 유사도(소수)} 형태여야 합니다. 
#         # 출처가 불충분하면 answer는 솔직하게 '정보 부족'으로 응답하고 sources는 빈 배열로 하세요."
#         # 더 엄격한(예시 포함) 버전:
#         # "당신은 검색 결과를 종합해 사람처럼 간단히 대답하는 채팅형 어시스턴트입니다. 출력은 반드시 순수 JSON여야 하며, 
#         # 정확한 스키마는 다음과 같습니다:
#         # {
#         #   "answer": "(문장)",
#         #   "sources": [{"id": 숫자, "similarity": 숫자}, ...],
#         #   "note": "(선택, 필요 시)"\n 
#         # }
#         # User의 질문에 먼저 직접 답을 간결히 쓰고, 각 주장 옆에 출처 id를 괄호로 붙이지 말고 sources 배열에만 출처를 나열하세요. 
#         # 추측하지 말고 정보가 부족하면 answer에 "정보 부족"으로 응답하고 sources는 []로 하세요."
#         system_instruction = ( # system instruction: Gemini에 대화형 요약과 JSON 출력을 요구
#               "당신은 검색 결과를 종합하여 채팅 UI용으로 간결하고 대화체로 응답하는 도우미입니다. "
#               "항상 출처 목록을 포함하세요. 출력은 반드시 유효한 JSON이어야 하며, 키는 다음과 같습니다: "
#               "answer(문자열), sources(각 항목은 id(숫자)와 similarity(소수)를 가진 객체 형태의 배열). "
#               "답변은 2~4문장으로 간결하게 유지하세요. 정보가 불충분하면 answer에 '정보가 부족합니다.'라고 쓰고 "
#               "정보는 충분한데 검색결과가 0이면 '데이터가 없습니다.'라고 하세요. 이 때 sources는 빈 배열로 하세요."
#         ) # 현재 정보가 부족합니다...라고 나오지 않고 있음
#         user_prompt = (
#             f"사용자 질의: {search.query}\n\n검색 결과(id, title, snippet, similarity):\n" + json.dumps(context_items, ensure_ascii=False)
#             + "\n\n위의 시스템 지침에 따라, 추가 설명 없이 오직 유효한 JSON 객체만 출력하세요."
#         )
#         response = clientChat.models.generate_content(
#             model="gemini-2.5-flash-lite", #model="gemini-2.5-pro" 보다 현저히 빠름, (비용 체크 필요)
#             contents=[system_instruction, user_prompt],
#             config=genai.types.GenerateContentConfig(
#                 temperature=0.1,
#                 response_mime_type="application/json",
#                 response_modalities=["TEXT"],
#                 automatic_function_calling=genai.types.AutomaticFunctionCallingConfig(disable=True)
#             )
#         )
#         print(f'[response ###]\n{response}')
#         reply_obj = None # extract a simple natural-language reply (prefer SDK fields, then JSON, then Hangul text)
#         # candidates=[
#         #   Candidate(
#         #       content=Content(
#         #           parts=[
#         #               Part(
#         #                   text="""{
#         #                       "answer":"의료계 취업을 희망하신다면 대한적십자사.", 
#         #                       "source": [
#         #                           {
#         #                               "id": 14, 
#         #                               "similarity":0.36
#         #                           }
#         #                       ]
#         #                   }"""
#         #               )   
#         #           ],
#         #           role='model'
#         #       )
#         #   )
#         # ]
#         try: # 1) Prefer structured SDK fields (candidates, content, text, message)
#             cands = getattr(response, "candidates", None)
#             if cands:
#                 for cand in cands:
#                     if isinstance(cand, dict): # candidate can be dict-like or object
#                         for k in ("answer", "text", "reply", "content", "message"):
#                             v = cand.get(k)
#                             if isinstance(v, str) and v.strip():
#                                 reply_obj = v.strip()
#                                 break
#                         if reply_obj:
#                             break
#                         cont = cand.get("content")
#                         if isinstance(cont, list):
#                             for it in cont:
#                                 if isinstance(it, dict) and isinstance(it.get("text"), str) and it.get("text").strip():
#                                     reply_obj = it.get("text").strip()
#                                     break
#                             if reply_obj:
#                                 break
#                     else: # object with attributes
#                         for attr in ("text", "content", "message"):
#                             if hasattr(cand, attr):
#                                 val = getattr(cand, attr)
#                                 if isinstance(val, str) and val.strip():
#                                     reply_obj = val.strip()
#                                     break
#                                 if isinstance(val, list):
#                                     for it in val: # items may be objects or dicts
#                                         if hasattr(it, "text") and isinstance(getattr(it, "text"), str) and getattr(it, "text").strip():
#                                             reply_obj = getattr(it, "text").strip()
#                                             break
#                                         if isinstance(it, dict) and isinstance(it.get("text"), str) and it.get("text").strip():
#                                             reply_obj = it.get("text").strip()
#                                             break
#                                     if reply_obj:
#                                         break
#                         if reply_obj:
#                             break
#             if not reply_obj: # 2) Try other top-level fields if still empty
#                 for attr in ("output", "text", "content"):
#                     if hasattr(response, attr):
#                         val = getattr(response, attr)
#                         if isinstance(val, str) and val.strip():
#                             reply_obj = val.strip()
#                             break
#                         if isinstance(val, list) and val:
#                             first = val[0]
#                             if isinstance(first, str) and first.strip():
#                                 reply_obj = first.strip()
#                                 break
#                             if isinstance(first, dict):
#                                 for k in ("text", "answer", "content"):
#                                     if k in first and isinstance(first[k], str) and first[k].strip():
#                                         reply_obj = first[k].strip()
#                                         break
#                                 if reply_obj:
#                                     break
#                             else:
#                                 for k in ("text", "content", "message"):
#                                     if hasattr(first, k):
#                                         fv = getattr(first, k)
#                                         if isinstance(fv, str) and fv.strip():
#                                             reply_obj = fv.strip()
#                                             break
#                                 if reply_obj:
#                                     break
#             if not reply_obj: # 3) Attempt to parse JSON from the string representation
#                 resp_text = str(response)
#                 first_brace = resp_text.find('{')
#                 parsed = None
#                 if first_brace != -1:
#                     possible = resp_text[first_brace:]
#                     try:
#                         parsed = json.loads(possible)
#                     except Exception:
#                         try:
#                             parsed = json.loads(resp_text)
#                         except Exception:
#                             parsed = None
#                 if isinstance(parsed, dict):
#                     for key in ("answer", "text", "reply", "content"):
#                         if key in parsed and isinstance(parsed[key], str) and parsed[key].strip():
#                             reply_obj = parsed[key].strip()
#                             break
#             if not reply_obj: # 4) Fallback: extract longest Hangul-containing substring from repr (good heuristic for Korean)
#                 resp_text = str(response) # find Korean / Hangul sequences (include basic punctuation and spaces)
#                 hangul_matches = re.findall(r"[\uac00-\ud7a3\s\.,!?]+", resp_text)
#                 if hangul_matches:
#                     reply_obj = max(hangul_matches, key=len).strip()
#             if not reply_obj: # 5) Last resort: strip metadata-like tail and use remainder
#                 resp_text = str(response)
#                 last_paren = resp_text.rfind(')')
#                 candidate = resp_text[last_paren+1:].strip() if last_paren != -1 else resp_text
#                 cut = re.split(r"usage_metadata=|parsed=|response_id=", candidate)[0].strip()
#                 reply_obj = cut if cut else str(response)
#             if not isinstance(reply_obj, str):
#                 reply_obj = str(reply_obj)
#             reply_obj = reply_obj.strip()
#         except Exception:
#             reply_obj = str(response)
#         return {
#             "rs": [
#                 {
#                     "id": r['id'],
#                     "title": r['title'],
#                     "content": (r['content'][:200] + "...") if isinstance(r.get('content'), str) else str(r.get('content')),
#                     "similarity": float(r['similarity']),
#                     "metadata": r.get('metadata')
#                 }
#                 for r in results
#             ],
#             "reply": reply_obj
#         }
#     except Exception as e:
#         logger.exception("search_doc Error : %s", e)
#         return resp.rsError(Const.CODE_NOT_OK, str(e), True)
