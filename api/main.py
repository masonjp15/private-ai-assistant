"""Private AI Assistant: a self-hosted RAG API.

Flow: documents live in S3-compatible storage (SeaweedFS) -> chunked ->
embedded with a local model (Ollama) -> stored in Qdrant -> retrieved to
ground answers from a local chat model. Also exposes an OpenAI-compatible
endpoint so Open WebUI can use it as a "model".
"""
import io
import json
import os
import time
import uuid

import boto3
import httpx
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from prometheus_client import Counter, Histogram
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel
from pypdf import PdfReader
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

# ---------- config (all from environment, never hard-coded secrets) ----------
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://host.docker.internal:11434")
CHAT_MODEL = os.getenv("CHAT_MODEL", "phi4-mini")
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text")
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
S3_ENDPOINT = os.getenv("S3_ENDPOINT", "http://seaweedfs:8333")
S3_BUCKET = os.getenv("S3_BUCKET", "customer-docs")
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY", "")
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY", "")
ADMIN_KEY = os.getenv("ADMIN_KEY", "")
API_KEY = os.getenv("API_KEY", "")
ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "customer-assistant")
COLLECTION = "docs"
# Tunable without a rebuild: set in .env, then `docker compose up -d rag-api`
CHUNK_WORDS = int(os.getenv("CHUNK_WORDS", "250"))
OVERLAP_WORDS = int(os.getenv("OVERLAP_WORDS", "50"))
TOP_K = int(os.getenv("TOP_K", "4"))
CHUNK_HEADERS = os.getenv("CHUNK_HEADERS", "true").lower() == "true"
# 0 + a fixed seed = the same answer every time, which makes eval runs comparable
TEMPERATURE = float(os.getenv("TEMPERATURE", "0"))
SEED = int(os.getenv("SEED", "42"))

SYSTEM_PROMPT = (
    "You answer questions for members of an organization using ONLY the "
    "context provided. If the answer is not in the context, say you don't "
    "know and suggest who to ask. Keep answers short and cite the source "
    "file names you used."
)

qdrant = QdrantClient(url=QDRANT_URL)
s3 = boto3.client(
    "s3",
    endpoint_url=S3_ENDPOINT,
    aws_access_key_id=S3_ACCESS_KEY,
    aws_secret_access_key=S3_SECRET_KEY,
    region_name="us-east-1",
)

app = FastAPI(title="Private AI Assistant")
Instrumentator().instrument(app).expose(app)  # /metrics for Prometheus

QUESTIONS = Counter("assistant_questions_total", "Questions answered")
NO_CONTEXT = Counter("assistant_no_context_total", "Questions with no retrieved context")
LLM_SECONDS = Histogram("assistant_llm_seconds", "Time spent in the chat model")


# ---------- auth helpers ----------
def require_admin(key: str | None):
    if not ADMIN_KEY or key != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="admin key required")


def require_api_key(authorization: str | None):
    if API_KEY and authorization != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="invalid API key")


# ---------- model calls ----------
def embed(text: str, kind: str) -> list[float]:
    # nomic-embed-text works best with these task prefixes
    prefix = "search_document: " if kind == "doc" else "search_query: "
    r = httpx.post(
        f"{OLLAMA_URL}/api/embed",
        json={"model": EMBED_MODEL, "input": prefix + text},
        timeout=120,
    )
    r.raise_for_status()
    return r.json()["embeddings"][0]


def chat(messages: list[dict]) -> str:
    start = time.time()
    r = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": CHAT_MODEL,
            "messages": messages,
            "stream": False,
            "options": {"temperature": TEMPERATURE, "seed": SEED, "num_ctx": 4096},
        },
        timeout=300,
    )
    LLM_SECONDS.observe(time.time() - start)
    r.raise_for_status()
    return r.json()["message"]["content"]


# ---------- ingestion ----------
def read_text(key: str, data: bytes) -> str:
    if key.lower().endswith(".pdf"):
        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    return data.decode("utf-8", errors="ignore")


def doc_title(text: str, key: str) -> str:
    """First markdown heading plus up to 3 description lines under it, else the file name."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines[:5]):
        if line.startswith("# "):
            extra = []
            for nxt in lines[i + 1 : i + 4]:
                if nxt.startswith("#") or nxt == "---":
                    break
                extra.append(nxt)
            return " ".join([line[2:] + "."] + extra)[:400]
    return key


def chunk(text: str) -> list[str]:
    words = text.split()
    step = CHUNK_WORDS - OVERLAP_WORDS
    return [
        " ".join(words[i : i + CHUNK_WORDS])
        for i in range(0, max(len(words), 1), step)
        if words[i : i + CHUNK_WORDS]
    ]


@app.post("/admin/upload")
async def upload(file: UploadFile = File(...), x_admin_key: str | None = Header(None)):
    require_admin(x_admin_key)
    try:
        s3.head_bucket(Bucket=S3_BUCKET)
    except Exception:
        s3.create_bucket(Bucket=S3_BUCKET)
    s3.put_object(Bucket=S3_BUCKET, Key=file.filename, Body=await file.read())
    return {"uploaded": file.filename}


@app.post("/admin/ingest")
def ingest(x_admin_key: str | None = Header(None)):
    """Rebuild the vector index from everything in the bucket."""
    require_admin(x_admin_key)
    objects = s3.list_objects_v2(Bucket=S3_BUCKET).get("Contents", [])
    if not objects:
        raise HTTPException(status_code=400, detail="bucket is empty")

    points, dim = [], None
    for obj in objects:
        key = obj["Key"]
        data = s3.get_object(Bucket=S3_BUCKET, Key=key)["Body"].read()
        text = read_text(key, data)
        title = doc_title(text, key)
        for i, piece in enumerate(chunk(text)):
            if CHUNK_HEADERS:
                # contextual chunk header: every chunk knows which document it came from
                piece = f"Document: {title}\n{piece}"
            vec = embed(piece, "doc")
            dim = dim or len(vec)
            points.append(
                PointStruct(
                    id=str(uuid.uuid4()),
                    vector=vec,
                    payload={"source": key, "chunk": i, "text": piece},
                )
            )

    if qdrant.collection_exists(COLLECTION):
        qdrant.delete_collection(COLLECTION)
    qdrant.create_collection(
        COLLECTION, vectors_config=VectorParams(size=dim, distance=Distance.COSINE)
    )
    qdrant.upsert(COLLECTION, points=points)
    return {"files": len(objects), "chunks": len(points)}


# ---------- question answering ----------
def retrieve(question: str) -> list[dict]:
    if not qdrant.collection_exists(COLLECTION):
        return []
    hits = qdrant.query_points(
        COLLECTION, query=embed(question, "query"), limit=TOP_K
    ).points
    return [h.payload | {"score": h.score} for h in hits]


def answer(question: str, history: list[dict] | None = None) -> dict:
    QUESTIONS.inc()
    ctx = retrieve(question)
    if not ctx:
        NO_CONTEXT.inc()
    context_text = "\n\n".join(f"[{c['source']}]\n{c['text']}" for c in ctx)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages += (history or [])[-4:]  # a little conversation memory
    messages.append(
        {"role": "user", "content": f"Context:\n{context_text}\n\nQuestion: {question}"}
    )
    sources = sorted({c["source"] for c in ctx})
    return {"answer": chat(messages), "sources": sources}


class AskRequest(BaseModel):
    question: str


@app.post("/ask")
def ask(req: AskRequest, authorization: str | None = Header(None)):
    require_api_key(authorization)
    return answer(req.question)


@app.get("/health")
def health():
    return {"status": "ok", "model": CHAT_MODEL}


# ---------- OpenAI-compatible endpoints (for Open WebUI) ----------
@app.get("/v1/models")
def models(authorization: str | None = Header(None)):
    require_api_key(authorization)
    return {"object": "list", "data": [{"id": ASSISTANT_NAME, "object": "model", "owned_by": "self-hosted"}]}


@app.post("/v1/chat/completions")
async def chat_completions(body: dict, authorization: str | None = Header(None)):
    require_api_key(authorization)
    msgs = body.get("messages", [])
    question = next((m["content"] for m in reversed(msgs) if m.get("role") == "user"), "")
    if isinstance(question, list):  # some clients send content parts
        question = " ".join(p.get("text", "") for p in question if isinstance(p, dict))
    history = [m for m in msgs[:-1] if m.get("role") in ("user", "assistant")]
    result = answer(question, history)
    text = result["answer"]
    if result["sources"]:
        text += "\n\nSources: " + ", ".join(result["sources"])

    cid, now = f"chatcmpl-{uuid.uuid4().hex}", int(time.time())
    if body.get("stream"):
        def sse():
            chunk_obj = {
                "id": cid, "object": "chat.completion.chunk", "created": now,
                "model": ASSISTANT_NAME,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk_obj)}\n\n"
            done = chunk_obj | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {json.dumps(done)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(sse(), media_type="text/event-stream")

    return {
        "id": cid, "object": "chat.completion", "created": now, "model": ASSISTANT_NAME,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
    }
