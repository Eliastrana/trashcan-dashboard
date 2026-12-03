"""
title: IVAR
author: trashcan
description: Renders the model's own chat template (config/ivar-chat-template.jinja), adds a default system prompt, and sends the prompt raw to Ollama.
version: 1.0
"""

import json
import re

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
        OLLAMA_MODEL: str = "ivar-grpo"
        TEMPERATURE: float = 0.2
        TOP_P: float = 0.9
        NUM_CTX: int = 8192
        NUM_PREDICT: int = 300
        REPEAT_PENALTY: float = 1.2
        REPEAT_LAST_N: int = 256
        SYSTEM_PROMPT: str = "Nynorsk."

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
        if self.valves.SYSTEM_PROMPT and (not clean or clean[0]["role"] != "system"):
            clean.insert(0, {"role": "system", "content": self.valves.SYSTEM_PROMPT})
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
                "repeat_penalty": v.REPEAT_PENALTY,
                "repeat_last_n": v.REPEAT_LAST_N,
                "stop": ["</s>", "</instruction>", "<instruction>", "<system_prompt>"],
            },
        }

        async def raw():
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

        async def stream():
            # Hold text back one sentence at a time; stop as soon as a sentence repeats.
            seen, buf = set(), ""
            async for piece in raw():
                buf += piece
                while True:
                    m = re.search(r"[.!?]+(\s+|$)|\n", buf)
                    if not m or m.end() == len(buf) and not buf.endswith((" ", "\n")):
                        break
                    sent, buf = buf[: m.end()], buf[m.end():]
                    key = re.sub(r"\W+", " ", sent).strip().lower()
                    if len(key) > 12 and key in seen:
                        return
                    seen.add(key)
                    yield sent
            key = re.sub(r"\W+", " ", buf).strip().lower()
            if buf and not (len(key) > 12 and key in seen):
                yield buf

        if body.get("stream", True):
            return stream()
        return "".join([chunk async for chunk in stream()])
