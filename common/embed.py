import json, re, os
from typing import List, Optional, Tuple, Any
from openai import OpenAI # type: ignore

# module-level OpenAI client for embedding generation
_client_embed = OpenAI(api_key=os.getenv("OPENAI_API_KEY")) if os.getenv("OPENAI_API_KEY") else None

def _coerce_to_list(emb: Any) -> Optional[List[float]]:
    # Try to coerce emb into a list[float]. Returns list[float] on success, or None if cannot coerce.
    if emb is None:
        return None
    # already list/tuple of numbers
    if isinstance(emb, (list, tuple)):
        try:
            return [float(x) for x in emb]
        except Exception:
            return None
    # JSON string containing a list
    if isinstance(emb, str):
        try:
            obj = json.loads(emb)
            if isinstance(obj, (list, tuple)):
                return [float(x) for x in obj]
        except Exception:
            pass
        # fallback: simple bracketed number parsing without eval
        s = emb.strip()
        if s.startswith('[') and s.endswith(']'):
            inner = s[1:-1].strip()
            if inner == "":
                return []
            parts = re.split(r'\s*,\s*', inner)
            try:
                return [float(p) for p in parts]
            except Exception:
                return None
    # numpy arrays (optional)
    try:
        import numpy as np  # type: ignore
        if isinstance(emb, np.ndarray):
            return emb.astype(float).tolist()
    except Exception:
        pass
    return None

def prepare_embedding_param(embedding: Any) -> Tuple[bool, Any]:
    """
    Prepare embedding for DB usage.

    Returns (use_inline, value)
      - use_inline == False: value is list[float] and should be passed as bound parameter ($n)
      - use_inline == True: value is escaped JSON literal string (e.g. '[0.1,0.2,...]') to inline into SQL and cast to vector
    """
    lst = _coerce_to_list(embedding)
    if lst is not None:
        return False, lst
    # fallback: attempt to produce a safely escaped JSON literal string
    try:
        literal = json.dumps(embedding)
        literal = literal.replace("'", "''")
        return True, literal
    except Exception:
        raise ValueError("Cannot prepare embedding parameter: unsupported format")


def get_embedding(text: str) -> List[float]:
    """Generate embedding for given text using OpenAI client.

    Returns list[float]. Raises RuntimeError if OpenAI client is not configured.
    """
    if _client_embed is None:
        raise RuntimeError("OpenAI API key not configured for embeddings (OPENAI_API_KEY missing)")
    response = _client_embed.embeddings.create(model="text-embedding-3-small", input=text)
    return response.data[0].embedding