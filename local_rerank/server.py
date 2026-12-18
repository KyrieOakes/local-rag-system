"""按需加载的回环精排服务。仅对当前批次重排，不存储原文、问题或向量。"""

import gc
import os
import threading
from contextlib import contextmanager
from typing import Annotated

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .weights import FILES, MODEL, WEIGHTS, valid

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)]


class Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str
    query: Text
    documents: list[Text] = Field(min_length=1, max_length=60)
    top_n: int = Field(ge=1, le=60)
    return_documents: bool = False


@app.middleware("http")
async def local_request(request: Request, call_next):
    if request.headers.get("origin") or not request.client or request.client.host != "127.0.0.1":
        return Response(status_code=403)
    if request.method == "POST":
        size = request.headers.get("content-length", "")
        if not size.isdigit() or len(size) > 7 or int(size) > 1_048_576:
            return Response(status_code=413)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return Response(status_code=415)
    return await call_next(request)


class Engine:
    """单实例串行处理。闲置时释放模型，避免长期挤占向量服务的内存。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.model = None
        self.timer = None

    def load(self):
        if self.model is not None:
            return
        if not all(valid(WEIGHTS / name) for name in FILES):
            raise RuntimeError("本地精排权重缺失或损坏")
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        torch.set_num_threads(4)
        self.tokenizer = AutoTokenizer.from_pretrained(
            WEIGHTS, local_files_only=True, trust_remote_code=False
        )
        self.model = AutoModelForSequenceClassification.from_pretrained(
            WEIGHTS, local_files_only=True, trust_remote_code=False, use_safetensors=True
        ).eval()

    def release(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self.model = None
                self.tokenizer = None
                gc.collect()

    @contextmanager
    def session(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
            self.load()
            try:
                yield
            finally:
                self.timer = threading.Timer(300, self.release)
                self.timer.daemon = True
                self.timer.start()

    def score(self, query, documents):
        with self.session():
            import torch

            scores = []
            tokens = 0
            with torch.inference_mode():
                for start in range(0, len(documents), 4):
                    batch = documents[start : start + 4]
                    inputs = self.tokenizer(
                        [query] * len(batch),
                        batch,
                        return_tensors="pt",
                        truncation=True,
                        padding=True,
                        max_length=1024,
                    )
                    scores.extend(self.model(**inputs).logits.float().flatten().tolist())
                    tokens += int(inputs["attention_mask"].sum())
            return scores, tokens


engine = Engine()


@app.get("/health")
def health():
    return {
        "model": MODEL,
        "loaded": engine.model is not None,
        "installed": all((WEIGHTS / name).is_file() for name in FILES),
    }


@app.post("/v1/rerank")
def rank(body: Ranking):
    if body.model != MODEL or body.return_documents or body.top_n != len(body.documents):
        return Response(status_code=422)
    try:
        scores, count = engine.score(body.query, body.documents)
        return JSONResponse(
            {
                "model": MODEL,
                "results": [{"index": i, "relevance_score": s} for i, s in enumerate(scores)],
                "usage": {"prompt_tokens": count, "completion_tokens": 0, "total_tokens": count},
            }
        )
    except (RuntimeError, ImportError, OSError, ValueError, TypeError):
        return Response(status_code=503)
