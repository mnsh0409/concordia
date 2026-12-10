"""LLM backends (OpenAI, Ollama, stub) behind a content-addressed record/replay cache.

Every request is hashed together with its backend name; the response is stored
in an append-only JSONL file. In record mode a missing response is fetched and
stored; in replay mode a missing response is an error, so a replayed run makes
no network calls and reproduces the recorded run exactly.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .util import append_jsonl, canonical, now_iso, read_jsonl, sha256_text


class MissingCall(RuntimeError):
    pass


class BackendError(RuntimeError):
    pass


def load_api_key(dotenv_path=None, var: str = "OPENAI_API_KEY"):
    """Return the key from the environment or from a .env file; never printed or logged."""
    if os.environ.get(var):
        return os.environ[var]
    if dotenv_path:
        with Path(dotenv_path).open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:].strip()
                if line.startswith(var + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _post_json(url: str, body: dict, headers: dict, timeout: float):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **headers))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, headers=None, timeout: float = 20):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class OpenAIBackend:
    name = "openai"

    def __init__(self, model: str, api_key, base_url: str = "https://api.openai.com/v1", timeout: float = 180):
        self.model, self._key, self.base_url, self.timeout = model, api_key, base_url.rstrip("/"), timeout

    def build_request(self, messages, schema_name, schema, temperature, seed, max_tokens):
        fmt = {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}}
        if self.model.startswith(("gpt-5", "o1", "o3", "o4")):
            # reasoning models take no temperature and count reasoning tokens in the completion budget
            return {"model": self.model, "messages": messages, "seed": seed, "reasoning_effort": "low",
                    "max_completion_tokens": max_tokens * 4, "response_format": fmt}
        return {"model": self.model, "messages": messages, "temperature": temperature, "seed": seed,
                "max_tokens": max_tokens, "response_format": fmt}

    def send(self, request):
        if not self._key:
            raise BackendError("no OpenAI API key: set OPENAI_API_KEY or pass --dotenv")
        out = _post_json(self.base_url + "/chat/completions", request,
                         {"Authorization": "Bearer " + self._key}, self.timeout)
        msg = out["choices"][0]["message"]
        if msg.get("refusal"):
            raise BackendError("refusal: %s" % msg["refusal"])
        meta = {"model": out.get("model"), "system_fingerprint": out.get("system_fingerprint"),
                "finish_reason": out["choices"][0].get("finish_reason")}
        return msg.get("content") or "", out.get("usage", {}), meta


class OllamaBackend:
    name = "ollama"

    def __init__(self, model: str, host: str = "http://localhost:11434", num_ctx: int = 16384,
                 think=None, timeout: float = 900):
        self.model, self.host, self.num_ctx, self.think, self.timeout = model, host.rstrip("/"), num_ctx, think, timeout

    def build_request(self, messages, schema_name, schema, temperature, seed, max_tokens):
        req = {"model": self.model, "messages": messages, "stream": False, "format": schema,
               "options": {"temperature": temperature, "seed": seed, "num_ctx": self.num_ctx,
                           "num_predict": max_tokens}}
        if self.think is not None:
            req["think"] = self.think
        return req

    def send(self, request):
        out = _post_json(self.host + "/api/chat", request, {}, self.timeout)
        usage = {"prompt_tokens": out.get("prompt_eval_count"), "completion_tokens": out.get("eval_count")}
        meta = {"model": out.get("model"), "total_duration_ns": out.get("total_duration"),
                "done_reason": out.get("done_reason")}
        return out.get("message", {}).get("content", ""), usage, meta


class StubBackend:
    """Deterministic stand-in used only by the tests: `respond(task, request)` returns JSON text."""
    name = "stub"

    def __init__(self, respond, model: str = "stub-0"):
        self.respond, self.model = respond, model

    def build_request(self, messages, schema_name, schema, temperature, seed, max_tokens):
        return {"model": self.model, "messages": messages, "schema_name": schema_name, "schema": schema,
                "temperature": temperature, "seed": seed}

    def send(self, request):
        return self.respond(request), {}, {"model": self.model}


class LLM:
    def __init__(self, backend, cache_path, mode: str = "record", retries: int = 6):
        if mode not in ("record", "replay"):
            raise ValueError(mode)
        self.backend, self.mode, self.retries = backend, mode, retries
        self.cache_path = Path(cache_path)
        self._cache = {}
        for r in read_jsonl(self.cache_path):  # the first answer recorded for a request is its answer
            self._cache.setdefault(r["key"], r)
        self._lock = threading.Lock()
        self._inflight = {}  # key -> Event, so that identical requests sent at once are fetched once
        self.stats = {"replayed": 0, "fetched": 0, "failed": 0}

    def key_of(self, request) -> str:
        return sha256_text(canonical({"backend": self.backend.name, "request": request}))

    def call(self, task: str, messages, schema_name: str, schema: dict,
             temperature: float = 0.0, seed: int = 7, max_tokens: int = 2000):
        request = self.backend.build_request(messages, schema_name, schema, temperature, seed, max_tokens)
        key = self.key_of(request)
        while True:
            with self._lock:
                hit = self._cache.get(key)
                if hit is not None:
                    self.stats["replayed"] += 1
                    return _parse(hit["content"]), key
                if self.mode == "replay":
                    raise MissingCall("%s call %s is not in %s" % (task, key[:12], self.cache_path))
                waiting = self._inflight.get(key)
                if waiting is None:  # this thread fetches; any other with the same request waits
                    self._inflight[key] = threading.Event()
                    break
            waiting.wait()
        try:
            return self._fetch(task, request, key)
        finally:
            with self._lock:
                self._inflight.pop(key).set()

    def _fetch(self, task, request, key):
        content, usage, meta, t0 = None, {}, {}, time.time()
        last_err = None
        for attempt in range(self.retries):
            try:
                content, usage, meta = self.backend.send(request)
                break
            except urllib.error.HTTPError as e:
                last_err = "HTTP %s: %s" % (e.code, e.read()[:300].decode("utf-8", "replace"))
                if e.code not in (408, 409, 429, 500, 502, 503, 504):
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last_err = repr(e)
            time.sleep(min(60, 2 ** attempt))
        if content is None:
            with self._lock:
                self.stats["failed"] += 1
            raise BackendError("%s failed: %s" % (task, last_err))
        record = {"key": key, "task": task, "backend": self.backend.name, "model": self.backend.model,
                  "request": request, "content": content, "usage": usage, "meta": meta,
                  "latency_s": round(time.time() - t0, 3), "created": now_iso()}
        with self._lock:
            self._cache[key] = record
            append_jsonl(self.cache_path, record)
            self.stats["fetched"] += 1
        return _parse(content), key


def _parse(content: str):
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return {"_unparsed": content}


def ollama_inventory(host: str = "http://localhost:11434") -> dict:
    """Version, installed models and their capabilities (empty dict if Ollama is not running)."""
    try:
        version = _get_json(host + "/api/version", timeout=5).get("version")
    except Exception:
        return {}
    models = []
    for m in _get_json(host + "/api/tags", timeout=10).get("models", []):
        entry = {"name": m.get("name"), "size_gb": round((m.get("size") or 0) / 1e9, 2),
                 "parameter_size": m.get("details", {}).get("parameter_size"),
                 "quantization": m.get("details", {}).get("quantization_level"),
                 "family": m.get("details", {}).get("family")}
        try:
            show = _post_json(host + "/api/show", {"model": m.get("name")}, {}, 20)
            entry["capabilities"] = show.get("capabilities")
        except Exception:
            entry["capabilities"] = None
        models.append(entry)
    return {"version": version, "models": models}
