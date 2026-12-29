import os
import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from prompts import SYSTEM_PROMPT, nettoyer

app = FastAPI()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")

class Question(BaseModel):
    message: str
    image_base64: str | None = None

@app.post("/api/ask")
async def api_ask(q: Question):
    if not OPENROUTER_API_KEY:
        return {"reply": "Erreur : OPENROUTER_API_KEY manquante sur Render."}

    content = [{"type": "text", "text": q.message}]
    if q.image_base64:
        content.append({
            "type": "image_url",
            "image_url": {"url": q.image_base64},
        })

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        "temperature": 0.5,
        "max_tokens": 1500,
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            r = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
            reply = data["choices"][0]["message"]["content"]
            return {"reply": nettoyer(reply or "")}
    except Exception as e:
        return {"reply": f"Erreur OpenRouter : {e}"}

app.mount("/", StaticFiles(directory="webapp", html=True), name="web")
