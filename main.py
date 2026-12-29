import os
import httpx
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from groq import Groq
from prompts import SYSTEM_PROMPT, nettoyer

app = FastAPI()

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MODEL = os.getenv("MODEL", "openai/gpt-oss-20b")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "600"))
client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

class Question(BaseModel):
    message: str

def ask_ia(message: str) -> str:
    if client is None:
        return "Erreur : GROQ_API_KEY manquante sur Render."
    try:
        r = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": message},
            ],
            temperature=0.7,
            max_tokens=MAX_TOKENS,
        )
        return nettoyer(r.choices[0].message.content or "")
    except Exception as e:
        return f"Erreur Groq : {e}"

# ---------- API pour le site web ----------
@app.post("/api/ask")
def api_ask(q: Question):
    return {"reply": ask_ia(q.message)}

# ---------- API pour Telegram Webhook ----------
@app.post("/telegram")
async def telegram_webhook(request: Request):
    token = os.getenv("TELEGRAM_TOKEN")
    if not token:
        return {"ok": False, "error": "TELEGRAM_TOKEN manquant"}
    data = await request.json()
    msg = data.get("message", {})
    text = msg.get("text")
    chat_id = msg.get("chat", {}).get("id")
    if text and chat_id:
        reponse = ask_ia(text)
        async with httpx.AsyncClient(timeout=30) as c:
            await c.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": reponse},
            )
    return {"ok": True}

# ---------- Servir le site ----------
app.mount("/", StaticFiles(directory="webapp", html=True), name="web")
