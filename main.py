import logging
import os
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from prompts import SYSTEM_PROMPT, nettoyer_reponse

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("cyber-assistant")

OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
APP_URL = os.environ.get("APP_URL", "").rstrip("/")

# Renseigne l'identifiant exact du modèle Particle-1 (free) dans Render
MODEL_PRIMARY = os.environ.get("MODEL_PRIMARY", "openrouter/free")
MODEL_FALLBACK = os.environ.get("MODEL_FALLBACK", "openrouter/free")

# Venice.ai (compatible OpenAI). Clé à créer sur venice.ai/settings/api,
# stockée dans Render sous VENICE_API_KEY.
VENICE_KEY = os.environ.get("VENICE_API_KEY", "")
VENICE_MODEL = os.environ.get("VENICE_MODEL", "")  # vide = auto-détection via /models/traits
VENICE_URL = "https://api.venice.ai/api/v1/chat/completions"
VENICE_TRAITS_URL = "https://api.venice.ai/api/v1/models/traits"

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}" if TELEGRAM_TOKEN else ""

app = FastAPI(title="Cyber Assistant")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mémoire courte en RAM par chat_id Telegram (bornée pour éviter OOM sur Render)
tg_sessions: dict[int, list[dict[str, str]]] = {}
MAX_TURNS = 12


def compact_history(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Garde les derniers échanges et compresse l'ancien contexte en 1 ligne."""
    if len(messages) <= MAX_TURNS:
        return messages
    older = messages[:-MAX_TURNS]
    recent = messages[-MAX_TURNS:]
    summary_parts = [f"{m['role']}: {m['content'][:120]}" for m in older[-6:]]
    summary_msg = {
        "role": "system",
        "content": "Résumé contexte précédent -> " + " | ".join(summary_parts),
    }
    return [summary_msg] + recent


async def call_openrouter(messages: list[dict[str, str]], model: str) -> str:
    if not OPENROUTER_KEY:
        raise RuntimeError("OPENROUTER_API_KEY manquante")

    headers = {
        "Authorization": f"Bearer {OPENROUTER_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": APP_URL or "https://localhost",
        "X-Title": "CyberAssistant",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.45,
        "top_p": 0.95,
        "max_tokens": 3000,
    }
    async with httpx.AsyncClient(timeout=90) as client:
        resp = await client.post(OPENROUTER_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"] or ""
        return nettoyer_reponse(content)


_venice_model_cache: str = ""


async def get_venice_model() -> str:
    """Modèle Venice : VENICE_MODEL si défini, sinon auto-détection (default_code),
    sinon un identifiant par défaut. Venice ajoute/retire souvent des modèles :
    la doc conseille de lire l'ID à l'exécution plutôt que de le coder en dur."""
    global _venice_model_cache
    if VENICE_MODEL:
        return VENICE_MODEL
    if _venice_model_cache:
        return _venice_model_cache
    default = "venice-uncensored-1-2"  # modèle officiel non censuré de Venice (vérifié live sur /models le 02/01/2027)
    if not VENICE_KEY:
        return default
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                VENICE_TRAITS_URL,
                headers={"Authorization": f"Bearer {VENICE_KEY}"},
            )
            resp.raise_for_status()
            data = resp.json()
        # Réponse réelle : {"data": {"default_code": "...", ...}, "object": "list"}
        raw = data.get("data") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            raw = data if isinstance(data, dict) else {}
        model_id = raw.get("default_code")
        if isinstance(model_id, str) and model_id:
            _venice_model_cache = model_id
        else:
            ids = [x for x in raw.values() if isinstance(x, str)]
            _venice_model_cache = ids[0] if ids else default
    except Exception as exc:
        log.warning("Auto-détection modèle Venice échouée (%s), modèle par défaut : %s", exc, default)
        _venice_model_cache = default
    return _venice_model_cache


async def call_venice(messages: list[dict[str, str]]) -> str:
    if not VENICE_KEY:
        raise RuntimeError("VENICE_API_KEY manquante")
    model = await get_venice_model()
    headers = {
        "Authorization": f"Bearer {VENICE_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.45,
        "top_p": 0.95,
        "max_tokens": 3000,
    }
    async with httpx.AsyncClient(timeout=90) as client:
        resp = await client.post(VENICE_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"] or ""
        return nettoyer_reponse(content)


async def chat_completion(history: list[dict[str, str]]) -> str:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + compact_history(history)
    erreurs: list[str] = []
    if VENICE_KEY:
        try:
            return await call_venice(messages)
        except Exception as exc:
            erreurs.append(f"venice: {exc}")
            log.warning("Venice failed (%s), fallback -> %s", exc, MODEL_PRIMARY)
    try:
        return await call_openrouter(messages, MODEL_PRIMARY)
    except Exception as exc:
        erreurs.append(f"primary: {exc}")
        log.warning("Primary model failed (%s), fallback -> %s", exc, MODEL_FALLBACK)
    try:
        return await call_openrouter(messages, MODEL_FALLBACK)
    except Exception as exc:
        erreurs.append(f"fallback: {exc}")
        raise RuntimeError("Tous les modèles ont échoué | " + " | ".join(erreurs)) from exc


@app.get("/")
async def index():
    return FileResponse("webapp/index.html")


@app.get("/health")
async def health():
    return {
        "ok": True,
        "model_primary": MODEL_PRIMARY,
        "venice_configured": bool(VENICE_KEY),
        "telegram_configured": bool(TELEGRAM_TOKEN),
    }


@app.post("/api/chat")
async def api_chat(req: Request):
    body = await req.json()
    raw_msgs = body.get("messages")
    if isinstance(raw_msgs, list) and raw_msgs:
        history = [
            {"role": m.get("role", "user"), "content": str(m.get("content", ""))}
            for m in raw_msgs
            if m.get("content")
        ]
    else:
        prompt = str(body.get("message", "")).strip()
        if not prompt:
            return JSONResponse({"error": "Message vide"}, status_code=400)
        history = [{"role": "user", "content": prompt}]

    try:
        reply = await chat_completion(history)
        return {"reply": reply}
    except Exception as exc:
        log.exception("api_chat error")
        return JSONResponse({"error": str(exc)}, status_code=500)


async def tg_send(chat_id: int, text: str) -> None:
    if not TG_API:
        return
    for i in range(0, len(text), 3900):
        chunk = text[i : i + 3900]
        async with httpx.AsyncClient(timeout=30) as client:
            await client.post(
                f"{TG_API}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    if WEBHOOK_SECRET:
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
            return Response(status_code=403)

    update = await request.json()
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return {"ok": True}

    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()

    if text in ("/start", "/help"):
        await tg_send(chat_id, "Bot actif. Envoie du code ou une question technique.")
        return {"ok": True}
    if text == "/reset":
        tg_sessions.pop(chat_id, None)
        await tg_send(chat_id, "Mémoire de session réinitialisée.")
        return {"ok": True}
    if not text:
        return {"ok": True}

    history = tg_sessions.setdefault(chat_id, [])
    history.append({"role": "user", "content": text})
    tg_sessions[chat_id] = compact_history(history)

    try:
        reply = await chat_completion(tg_sessions[chat_id])
        tg_sessions[chat_id].append({"role": "assistant", "content": reply})
    except Exception as exc:
        log.exception("telegram error")
        reply = f"Erreur modèle : {exc}"

    await tg_send(chat_id, reply)
    return {"ok": True}


@app.get("/telegram/set_webhook")
async def set_webhook():
    if not TG_API or not APP_URL:
        return JSONResponse({"error": "TELEGRAM_BOT_TOKEN ou APP_URL manquant"}, status_code=400)
    params: dict[str, str] = {"url": f"{APP_URL}/telegram/webhook"}
    if WEBHOOK_SECRET:
        params["secret_token"] = WEBHOOK_SECRET
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(f"{TG_API}/setWebhook", params=params)
    return r.json()
