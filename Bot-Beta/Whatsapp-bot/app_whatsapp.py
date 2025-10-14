# app_whatsapp.py
import os
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, JSONResponse
import httpx
from typing import Dict, Any

# =====================
# CONFIG
# =====================
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "REEMPLAZA_ME")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "REEMPLAZA_ME")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "mi_verify_token")

WA_URL = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"

app = FastAPI()

# =====================
# ESTADO EN MEMORIA (usa Redis o DB en prod)
# =====================
user_states: Dict[str, Dict[str, Any]] = {}  # { user_id: {"state": "...", "ctx": {...}} }

# =====================
# ENVÍO DE MENSAJES
# =====================
async def send_text(to: str, text: str):
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": text},
    }
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(WA_URL, json=payload, headers=headers)
        r.raise_for_status()
        return r.json()

# =====================
# TU LÓGICA DE NEGOCIO (core) – EJEMPLO ADAPTADO
# =====================
# Reemplaza esto importando tus propias funciones.
# Idea: mover desde tu archivo telegram a un "core.py"
# con funciones puras (sin Update/Context) que devuelvan texto y el siguiente estado.

from datetime import datetime
import re
import csv
import os

CSV_TICKETS_PATH = os.getenv("CSV_TICKETS_PATH", "tickets.csv")

def guardar_csv(ruta: str, encabezados: list, fila: list):
    existe = os.path.isfile(ruta)
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not existe: w.writerow(encabezados)
        w.writerow(fila)

def generar_ticket_id():
    return f"TCK-{datetime.now().strftime('%Y%m%d%H%M%S')}"

# Estados simples de ejemplo (ajusta con los tuyos)
PREGUNTA, TICKET_NOMBRE, TICKET_CORREO, TICKET_DESC, TICKET_FIN = range(5)

def get_user(user_id: str):
    if user_id not in user_states:
        user_states[user_id] = {"state": PREGUNTA, "ctx": {}}
    return user_states[user_id]

def set_user(user_id: str, state: int, ctx: Dict[str, Any]):
    user_states[user_id] = {"state": state, "ctx": ctx}

def es_correo_valido(correo: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (correo or "").strip()))

def core_handle_message(user_id: str, text: str) -> str:
    """
    Devuelve el texto de respuesta de bot y actualiza el estado del usuario.
    Reemplaza este ejemplo con tu árbol de decisión real, impresora/correo, etc.
    """
    u = get_user(user_id)
    state = u["state"]
    ctx = u["ctx"]

    t = (text or "").strip().lower()

    # Comandos tipo Telegram: permite /start o /ticket como texto normal
    if t in ("/start", "start"):
        set_user(user_id, PREGUNTA, {})
        return "🤖 Hola, soy Beta-Bot por WhatsApp. Cuéntame tu problema o escribe 'ticket' para crear uno."

    if "ticket" in t and state == PREGUNTA:
        set_user(user_id, TICKET_NOMBRE, {})
        return "🧾 Perfecto, levantemos un ticket.\n👤 Tu *nombre*:"
    
    if state == PREGUNTA:
        # Aquí podrías llamar a tu función 'responder(text)' y devolver recomendaciones.
        # Si no hay solución:
        set_user(user_id, PREGUNTA, ctx)
        return "🤖 De momento no encontré solución automática. Escribe 'ticket' para generar un reporte."

    if state == TICKET_NOMBRE:
        ctx["nombre"] = text.strip()
        set_user(user_id, TICKET_CORREO, ctx)
        return "📧 Ingresa tu *correo*:"
    
    if state == TICKET_CORREO:
        if not es_correo_valido(text):
            return "⚠️ El formato del correo no parece válido. Intenta de nuevo, por favor."
        ctx["correo"] = text.strip()
        set_user(user_id, TICKET_DESC, ctx)
        return "📝 Describe tu *problema*:"
    
    if state == TICKET_DESC:
        ctx["descripcion"] = text.strip()
        # Guardar CSV simple (amplía con zona, depto, prioridad, etc.)
        tid = generar_ticket_id()
        guardar_csv(
            CSV_TICKETS_PATH,
            ["TicketID", "Fecha", "Nombre", "Correo", "Descripcion"],
            [tid, datetime.now().isoformat(timespec="seconds"), ctx.get("nombre",""), ctx.get("correo",""), ctx.get("descripcion","")]
        )
        set_user(user_id, TICKET_FIN, {})
        return f"✅ Ticket generado: {tid}\nGracias. Para iniciar otra conversación, escribe 'start'."
    
    if state == TICKET_FIN:
        set_user(user_id, PREGUNTA, {})
        return "🔁 Conversación reiniciada. Cuéntame tu nuevo problema."

    # Fallback
    return "🤖 No entendí. Escribe 'start' para reiniciar o 'ticket' para crear un reporte."

# =====================
# WEBHOOK VERIFY (GET)
# =====================
@app.get("/webhook")
async def verify(request: Request):
    params = dict(request.query_params)
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return PlainTextResponse(challenge)
    return PlainTextResponse("error", status_code=403)

# =====================
# WEBHOOK RECEIVER (POST)
# =====================
@app.post("/webhook")
async def webhook(request: Request):
    data = await request.json()
    # WhatsApp envía estructura "entry[0].changes[0].value.messages[0]"
    try:
        entry = data["entry"][0]
        changes = entry["changes"][0]
        value = changes["value"]
        messages = value.get("messages", [])
        if not messages:
            return JSONResponse({"status": "no_messages"})
        msg = messages[0]
        from_id = msg["from"]  # número del usuario
        msg_type = msg.get("type")
        text = ""
        if msg_type == "text":
            text = msg["text"]["body"]
        else:
            text = "[Mensaje no-texto]"

        # Procesar con tu core
        reply = core_handle_message(from_id, text)

        # Responder
        await send_text(from_id, reply)
        return JSONResponse({"status": "ok"})
    except Exception as e:
        # Log básico
        return JSONResponse({"status": "error", "detail": str(e)}, status_code=200)
