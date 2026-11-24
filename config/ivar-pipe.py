"""
title: IVAR
author: trashcan
description: Renders the IVAR chat template (config/ivar-chat-template.jinja) and sends the finished prompt raw to Ollama.
version: 1.0
"""

import json

import aiohttp
from jinja2 import Environment, nodes
from jinja2.ext import Extension
from pydantic import BaseModel

# Filled in by config/install-ivar.py from ivar-chat-template.jinja
TEMPLATE = __TEMPLATE__


class _GenerationTag(Extension):
    """{% generation %}...{% endgeneration %} only marks training tokens; at inference it just renders its body."""

    tags = {"generation"}

    def parse(self, parser):
        lineno = next(parser.stream).lineno
        body = parser.parse_statements(["name:endgeneration"], drop_needle=True)
        return nodes.CallBlock(self.call_method("_render", []), [], [], body).set_lineno(lineno)

    def _render(self, caller):
        return caller()


class Pipe:
    class Valves(BaseModel):
        OLLAMA_URL: str = "http://127.0.0.1:11434"
        OLLAMA_MODEL: str = "ivar-raw"
        TEMPERATURE: float = 0.5
        TOP_P: float = 0.9
        NUM_CTX: int = 8192
        NUM_PREDICT: int = 400

    def __init__(self):
        self.valves = self.Valves()
        self._template = Environment(extensions=[_GenerationTag]).from_string(TEMPLATE)

    def _prompt(self, messages):
        clean = []
        for m in messages:
            c = m.get("content", "")
            if isinstance(c, list):  # multimodal parts: keep only the text
                c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
            clean.append({"role": m.get("role"), "content": c})
        return self._template.render(messages=clean, bos_token="<s>")

    async def pipe(self, body: dict):
        v = self.valves
        payload = {
            "model": v.OLLAMA_MODEL,
            "prompt": self._prompt(body.get("messages", [])),
            "raw": True,
            "stream": True,
            "options": {
                "temperature": v.TEMPERATURE,
                "top_p": v.TOP_P,
                "num_ctx": v.NUM_CTX,
                "num_predict": v.NUM_PREDICT,
                "stop": ["</s>", "</instruction>"],
            },
        }

        async def stream():
            timeout = aiohttp.ClientTimeout(total=600)
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.post(f"{v.OLLAMA_URL}/api/generate", json=payload) as r:
                    if r.status != 200:
                        yield f"(feil frå Ollama: {r.status})"
                        return
                    async for line in r.content:
                        if not line.strip():
                            continue
                        d = json.loads(line)
                        if d.get("response"):
                            yield d["response"]
                        if d.get("done"):
                            break

        if body.get("stream", True):
            return stream()
        return "".join([chunk async for chunk in stream()])
