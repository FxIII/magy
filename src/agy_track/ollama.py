from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import AiAnalysis, Conversation
from .source import DEFAULT_AGY_DIR, load_conversation_excerpt

DEFAULT_OLLAMA_URL = os.environ.get("MAGY_OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_OLLAMA_MODEL = os.environ.get("MAGY_OLLAMA_MODEL", "qwen3.5:9b")


class OllamaError(RuntimeError):
    """Raised when Ollama is unreachable or returns an invalid response."""


RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "goal": {"type": "string"},
        "status": {"type": "string"},
        "next_step": {"type": "string"},
        "suggested_status": {"type": "string", "enum": ["keep", "done"]},
    },
    "required": ["title", "goal", "status", "next_step", "suggested_status"],
}

SYSTEM_PROMPT = """\
Sei un assistente che analizza trascrizioni di sessioni di lavoro con un agente AI (Antigravity / agy).
Devi restituire SOLO un oggetto JSON valido in italiano, conciso e fattuale, basato esclusivamente sul testo fornito.
Regole:
- title: SOSTITUISCE COMPLETAMENTE il titolo della sessione in un elenco con decine di progetti diversi. Deve essere auto-esplicativo da solo e includere sempre sia il progetto/contesto principale sia l'argomento reale della sessione (formato consigliato: "Progetto: argomento principale", max 58 caratteri, niente virgolette). NON scrivere sottotitoli, note o frammenti che danno per scontato di conoscere già il progetto o il titolo precedente.
- goal: obiettivo principale della sessione in una frase breve (max 110 caratteri).
- status: ultimo punto raggiunto o risultato ottenuto in una frase breve (max 110 caratteri).
- next_step: cosa resta aperto o prossimo passo concreto (max 110 caratteri; se conclusa scrivi "Nessuno (attività conclusa)").
- suggested_status: "keep" se ci sono attività ancora aperte, debugging/sviluppo in corso o contesto utile da riprendere; "done" se il task sembra completato o superato.
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_analysis_json(raw_text: str) -> dict[str, str]:
    """Parse structured JSON response from Ollama, tolerating code fences or extra text."""
    text = raw_text.strip()
    # Strip optional <think>...</think> blocks if present
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    # Strip markdown code fences if present
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()

    data: Any = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise OllamaError("Risposta del modello non in formato JSON valido")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise OllamaError(f"JSON non valido dal modello: {exc}") from exc

    if not isinstance(data, dict):
        raise OllamaError("Risposta del modello non è un oggetto JSON")

    suggested = str(data.get("suggested_status") or "").strip().lower()
    if suggested not in ("keep", "done"):
        suggested = ""

    return {
        "title": str(data.get("title") or "").strip()[:70],
        "goal": str(data.get("goal") or "").strip()[:160],
        "status": str(data.get("status") or "").strip()[:160],
        "next_step": str(data.get("next_step") or "").strip()[:160],
        "suggested_status": suggested,
    }


def _post_ollama_chat(
    *,
    base_url: str,
    payload: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/chat"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        if exc.code == 404:
            model = payload.get("model", "")
            raise OllamaError(
                f"Modello '{model}' non trovato in Ollama (esegui: ollama pull {model})"
            ) from exc
        raise OllamaError(f"Errore Ollama HTTP {exc.code}: {err_body[:160]}") from exc
    except urllib.error.URLError as exc:
        raise OllamaError(
            f"Ollama non raggiungibile su {base_url} (verifica che ollama sia attivo)"
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise OllamaError(
            f"Timeout dopo {int(timeout)}s durante l'analisi con {payload.get('model', 'Ollama')}"
        ) from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Risposta HTTP non valida da Ollama: {exc}") from exc


def analyze_conversation(
    conversation: Conversation,
    *,
    agy_dir: Path = DEFAULT_AGY_DIR,
    model: str = DEFAULT_OLLAMA_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 90.0,
) -> AiAnalysis:
    """Analyze a conversation locally using Ollama and return a structured AiAnalysis."""
    excerpt = load_conversation_excerpt(conversation.conversation_id, agy_dir=agy_dir)
    if not excerpt:
        parts = []
        if conversation.title.strip():
            parts.append(f"Titolo: {conversation.title.strip()}")
        if conversation.preview.strip():
            parts.append(f"Anteprima: {conversation.preview.strip()}")
        excerpt = "\n".join(parts) or "(nessun testo disponibile)"

    cwd = conversation.primary_cwd or ""
    project_name = Path(cwd).name if cwd else "sconosciuto"

    user_prompt = (
        f"Metadati sessione:\n"
        f"- Progetto (cartella): {project_name}\n"
        f"- Percorso completo: {cwd or 'sconosciuto'}\n"
        f"- Numero step: {conversation.step_count}\n"
        f"- Ultima modifica: {conversation.last_modified_time.isoformat()}\n\n"
        f"Estratto conversazione (inizio e fine):\n"
        f"{excerpt}"
    )

    payload: dict[str, Any] = {
        "model": model,
        "stream": False,
        "think": False,
        "format": RESPONSE_SCHEMA,
        "options": {"temperature": 0.2},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }

    try:
        resp = _post_ollama_chat(base_url=base_url, payload=payload, timeout=timeout)
    except OllamaError as exc:
        # Older Ollama builds may reject the `think` field with HTTP 400
        if "HTTP 400" in str(exc) and "think" in payload:
            fallback_payload = dict(payload)
            fallback_payload.pop("think", None)
            resp = _post_ollama_chat(base_url=base_url, payload=fallback_payload, timeout=timeout)
        else:
            raise

    content = str(resp.get("message", {}).get("content") or "").strip()
    if not content:
        raise OllamaError("Ollama ha restituito una risposta vuota")

    parsed = parse_analysis_json(content)
    return AiAnalysis(
        title=parsed["title"] or conversation.display_title,
        goal=parsed["goal"],
        status=parsed["status"],
        next_step=parsed["next_step"],
        suggested_status=parsed["suggested_status"],
        model=model,
        analyzed_step_count=conversation.step_count,
        analyzed_at=_now_iso(),
    )
