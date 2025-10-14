# app_whatsapp_bot.py
# ✅ WhatsApp Cloud API (Meta) – Flask webhook
# ✅ Flujos: Ticket (zona/depto/prioridad), Alta correo (nuevo ingreso),
#    Problemas de correo (búsqueda / envío-recibo), Impresora (cable/Wi-Fi)
# ✅ Documentación + embeddings (SentenceTransformers) para respuestas base
# ✅ Guardado en CSV, cierre cordial, reinicio simple
# ⚠️ Estado en memoria (para producción considera Redis/DB)

import os
import re
import csv
import json
import time
import random
import string
import requests
import unicodedata
from datetime import datetime
from flask import Flask, request, jsonify

# =====================
# CONFIG
# =====================
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "REEMPLAZA_TOKEN")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "REEMPLAZA_NUM_ID")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "mi_verify_token")
CSV_TICKETS_PATH = os.getenv("CSV_TICKETS_PATH", "tickets.csv")
CSV_SOLIC_CORREO_PATH = os.getenv("CSV_SOLIC_CORREO_PATH", "solicitudes_correos.csv")

# Intenta cargar embeddings (opcional). Si falla, seguimos con lógica por árbol.
USE_EMBEDDINGS = True
try:
    from sentence_transformers import SentenceTransformer, util
    modelo = SentenceTransformer('all-MiniLM-L6-v2')
except Exception:
    USE_EMBEDDINGS = False
    modelo = None

# =====================
# DOCUMENTOS + EMBEDDINGS
# =====================
documentos = {
    "correo": (
        "CONFIGURACIÓN DE CORREO ELECTRÓNICO EN OUTLOOK\n"
        "- Abrir Outlook\n"
        "- Archivo > Agregar cuenta\n"
        "- Ingresar correo y contraseña\n\n"
        "PROBLEMAS CON LA BÚSQUEDA DE CORREOS:\n"
        "- Panel de control > Opciones de indización\n"
        "- Verifica que Outlook esté marcado\n"
        "- Opciones avanzadas > Reconstruir índice\n"
    ),
    "red": (
        "CONFIGURACIÓN DE RED\n"
        "- Panel de control > Redes\n"
        "- Configurar adaptador\n"
        "- Verificar dirección IP"
    ),
    "impresora": (
        "CONFIGURACIÓN DE IMPRESORA\n"
        "- Verificar cable/USB o Wi-Fi\n"
        "- Reinstalar driver\n"
        "- Imprimir página de prueba"
    ),
    "equipo": (
        "CONFIGURACIÓN DE EQUIPO\n"
        "- Cierra apps no usadas\n"
        "- Reinicia el equipo"
    ),
}
docs_keys = list(documentos.keys())
if USE_EMBEDDINGS:
    docs_embeddings = modelo.encode(list(documentos.values()), convert_to_tensor=True)
else:
    docs_embeddings = None

# =====================
# UTILIDADES
# =====================
def _strip_accents(s: str) -> str:
    s = s or ""
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

def _n(txt: str) -> str:
    return (txt or "").strip()

def _nl(txt: str) -> str:
    return _strip_accents((txt or "").strip()).lower()

def es_correo_valido(correo: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", _n(correo)))

def guardar_csv(ruta: str, encabezados: list, fila: list):
    existe = os.path.isfile(ruta)
    with open(ruta, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not existe:
            w.writerow(encabezados)
        w.writerow(fila)

def generar_ticket_id(prefix: str = "TCK") -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    rand = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    return f"{prefix}-{ts}-{rand}"

def send_text(to_number: str, body: str):
    url = f"https://graph.facebook.com/v20.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json"
    }
    data = {
        "messaging_product": "whatsapp",
        "to": to_number,
        "type": "text",
        "text": {"body": body}
    }
    resp = requests.post(url, headers=headers, json=data, timeout=20)
    # (Opcional) log de errores:
    if resp.status_code >= 300:
        print("ERROR WA:", resp.status_code, resp.text)
    return resp

def despedir_y_cerrar(user_id: str):
    # Limpia estado y manda despedida
    USERS.pop(user_id, None)
    # La respuesta de cierre la envían los flujos directamente.

# =====================
# INTENCIONES
# =====================
PATRONES_CORREO_ALTA = [
    r"\b(nuevo|nueva)\s+(correo|email|cuenta)\b",
    r"\b(crear|creacion|alta|provisionar)\b.*\b(correo|email|cuenta)\b",
    r"\b(nuevo ingreso|alta de (usuario|colaborador))\b.*\b(correo|email|cuenta)\b",
    r"\b(correo|email)\s+(para|de)\s+(nuevo ingreso|colaborador|usuario)\b",
]
PATRONES_TICKET = [
    r"\b(levantar|crear|abrir|generar|registrar)\s+(un\s+)?(ticket|reporte|incidencia)\b",
    r"\b(necesito|quiero|puedes)\s+(levantar|crear|abrir|generar)\s+(un\s+)?ticket\b",
    r"\babrir\s+(un\s+)?ticket\b",
]

def arbol_decision(pregunta: str):
    p = _nl(pregunta)

    if any(re.search(pat, p) for pat in PATRONES_TICKET):
        return "flujo_ticket"
    if any(re.search(pat, p) for pat in PATRONES_CORREO_ALTA):
        return "flujo_correo"

    if any(w in p for w in ["no tengo red","sin red","no hay internet","internet","red"]):
        return "no_red"
    if any(w in p for w in ["impresora","printer"]):
        return "flujo_impresora"
    if any(w in p for w in ["problemas","correo","outlook","email","e-mail"]):
        return "flujo_correo_problemas"
    if any(w in p for w in ["equipo","computadora","pc","lento","se congela"]):
        return (
            "👉 ¿El equipo no responde o está lento?\n"
            "- Cierra apps no usadas.\n"
            "- Reinicia el equipo."
        )
    return None

def responder_base(pregunta: str):
    r = arbol_decision(pregunta)
    if r: return r
    if USE_EMBEDDINGS and modelo is not None and docs_embeddings is not None:
        pregunta_emb = modelo.encode(pregunta, convert_to_tensor=True)
        import torch
        similitudes = util.cos_sim(pregunta_emb, docs_embeddings)
        idx_max = int(torch.argmax(similitudes).item())
        score = float(similitudes[0, idx_max].item())
        if score > 0.5:
            clave = docs_keys[idx_max]
            return f"📄 Basado en la documentación de {clave.capitalize()}:\n\n{documentos[clave]}"
    return None

# =====================
# ESTADO POR USUARIO
# =====================
USERS = {}
# Cada usuario tendrá: {"state": "PREGUNTA"/..., "data": {...}}

# Estados
(
    PREGUNTA,
    PREGUNTAR_CONEXION,
    PREGUNTAR_REVISION,
    CONFIRMAR,
    CONFIRMAR_TICKET,
    OTRO_PROBLEMA,
    # Ticket:
    TICKET_NOMBRE,
    TICKET_CORREO,
    TICKET_ZONA,
    TICKET_DEPTO,
    TICKET_DESC,
    TICKET_PRIORIDAD,
    # Alta correo:
    C_NOMBRE,
    C_APELLIDO,
    C_AREA,
    C_PUESTO,
    C_JEFE,
    C_FECHA_INGRESO,
    C_CONTACTO,
    C_CONFIRMAR,
    # Impresora:
    IMP_TIPO,
    IMP_CONFIRMA,
    # Correo problemas:
    COR_TIPO,
    COR_CONFIRMA,
) = range(24)

# =====================
# HANDLERS DE ESTADO
# =====================
def set_state(user_id, state):
    USERS.setdefault(user_id, {"state": PREGUNTA, "data": {}})
    USERS[user_id]["state"] = state

def get_state(user_id):
    return USERS.get(user_id, {}).get("state", PREGUNTA)

def get_data(user_id):
    USERS.setdefault(user_id, {"state": PREGUNTA, "data": {}})
    return USERS[user_id]["data"]

def manejar_pregunta(user_id, text):
    r = responder_base(text)

    # Interceptar intención de ticket
    if any(re.search(pat, _nl(text)) for pat in PATRONES_TICKET):
        set_state(user_id, TICKET_NOMBRE)
        return "🧾 Perfecto, levantemos un ticket.\n👤 Tu *nombre*:"

    if r == "flujo_ticket":
        set_state(user_id, TICKET_NOMBRE)
        return "🧾 Perfecto, levantemos un ticket.\n👤 Tu *nombre*:"

    if r == "flujo_correo":
        set_state(user_id, C_NOMBRE)
        d = get_data(user_id)
        d["alta"] = {}
        return "✉️ Alta de correo para nuevo ingreso.\nNombre(s) del nuevo colaborador:"

    if r == "no_red":
        set_state(user_id, PREGUNTAR_CONEXION)
        return "👉 ¿Tu conexión es por *cable* o *wifi*?"

    if r == "flujo_impresora":
        set_state(user_id, IMP_TIPO)
        return "🖨️ ¿Tu impresora está conectada por *cable* o *wifi*?"

    if r == "flujo_correo_problemas":
        set_state(user_id, COR_TIPO)
        return ("✉️ Problemas de correo.\n"
                "¿Qué tipo de problema presentas?\n"
                "- *Búsqueda de correos antiguos*\n"
                "- *Envío y recibo de correos*\n\n"
                "Escribe una de las dos opciones.")

    if r:
        d = get_data(user_id)
        d["ultima_respuesta"] = r
        set_state(user_id, CONFIRMAR)
        return f"{r}\n\n🤖 ¿Se solucionó tu problema? (si/no)"

    set_state(user_id, CONFIRMAR_TICKET)
    return "🤖 No encontré solución en mis manuales. ¿Quieres levantar un ticket? (si/no)"

def preguntar_conexion(user_id, text):
    t = _nl(text)
    set_state(user_id, PREGUNTAR_REVISION)
    if "cable" in t:
        return "🔌 Revisa que el cable esté bien conectado. ¿Ya lo revisaste? (si/no)"
    if "wifi" in t or "wi-fi" in t:
        return "📡 Verifica que el Wi-Fi esté encendido y conectado. ¿Ya lo probaste? (si/no)"
    set_state(user_id, PREGUNTAR_CONEXION)
    return "Responde *cable* o *wifi*."

def preguntar_revision(user_id, text):
    t = _nl(text)
    if t == "si":
        set_state(user_id, CONFIRMAR)
        return ("🛠️ Si aún falla, prueba:\n"
                "A) Deshabilitar y habilitar el *adaptador de red*.\n"
                "B) Probar otro puerto o cable.\n"
                "🤖 ¿Se solucionó? (si/no)")
    if t == "no":
        set_state(user_id, CONFIRMAR_TICKET)
        return ("👉 Realiza primero las verificaciones indicadas. "
                "Si persiste, puedo levantar un ticket para redes. ¿Deseas hacerlo? (si/no)")
    return "Responde 'si' o 'no'."

def confirmar_solucion(user_id, text):
    t = _nl(text)
    if t == "si":
        set_state(user_id, OTRO_PROBLEMA)
        return "🤖 ¿Tienes *otro* problema? (si/no)"
    if t == "no":
        set_state(user_id, CONFIRMAR_TICKET)
        return "¿Deseas levantar un ticket? (si/no)"
    return "Responde 'si' o 'no'."

def confirmar_ticket(user_id, text):
    t = _nl(text)
    if t == "si":
        set_state(user_id, TICKET_NOMBRE)
        return "👤 Tu *nombre*:"
    if t == "no":
        despedir_y_cerrar(user_id)
        return "👌 Sin problema. No generaremos ticket.\n👋 Gracias por contactarme. Para iniciar de nuevo escribe *menu*."
    return "Responde 'si' o 'no'."

# ===== TICKET =====
def ticket_nombre(user_id, text):
    d = get_data(user_id)
    d["nombre"] = _n(text)
    set_state(user_id, TICKET_CORREO)
    return "📧 Ingresa tu *correo*:"

def ticket_correo(user_id, text):
    d = get_data(user_id)
    correo = _n(text)
    if not es_correo_valido(correo):
        return "⚠️ El formato del correo no parece válido. Intenta de nuevo, por favor."
    d["correo"] = correo
    set_state(user_id, TICKET_ZONA)
    return "🌎 Indica tu *zona* (ej.: Norte, Centro, Sur):"

def ticket_zona(user_id, text):
    d = get_data(user_id)
    d["zona"] = _n(text)
    set_state(user_id, TICKET_DEPTO)
    return "🏢 Indica tu *departamento* (ej.: Ventas, TI, Finanzas):"

def ticket_depto(user_id, text):
    d = get_data(user_id)
    d["departamento"] = _n(text)
    set_state(user_id, TICKET_DESC)
    return "📝 Describe tu *problema*:"

def ticket_desc(user_id, text):
    d = get_data(user_id)
    d["descripcion"] = _n(text)
    set_state(user_id, TICKET_PRIORIDAD)
    return "⚡ Prioridad (*baja*/*media*/*alta*):"

def ticket_prioridad(user_id, text):
    d = get_data(user_id)
    pr = _nl(text)
    if pr not in {"baja","media","alta"}:
        return "Por favor escribe exactamente: baja / media / alta"
    d["prioridad"] = pr

    ticket_id = generar_ticket_id()
    created_at = datetime.now().isoformat(timespec='seconds')
    guardar_csv(
        CSV_TICKETS_PATH,
        ["TicketID", "CreatedAt", "Nombre", "Correo", "Zona", "Departamento", "Descripción", "Prioridad"],
        [ticket_id, created_at, d.get("nombre",""), d.get("correo",""), d.get("zona",""),
         d.get("departamento",""), d.get("descripcion",""), d.get("prioridad","")]
    )

    despedir_y_cerrar(user_id)
    return (
        "✅ Ticket generado y guardado.\n\n"
        f"- TicketID: {ticket_id}\n"
        f"- Fecha: {created_at}\n"
        f"- Nombre: {d.get('nombre')}\n"
        f"- Correo: {d.get('correo')}\n"
        f"- Zona: {d.get('zona')}\n"
        f"- Departamento: {d.get('departamento')}\n"
        f"- Descripción: {d.get('descripcion')}\n"
        f"- Prioridad: {d.get('prioridad')}\n\n"
        "👋 Gracias por contactarme. Para iniciar de nuevo escribe *menu*."
    )

# ===== IMPRESORA =====
def impresora_tipo(user_id, text):
    d = get_data(user_id)
    t = _nl(text)
    set_state(user_id, IMP_CONFIRMA)
    if "cable" in t:
        d["imp_tipo"] = "cable"
        return ("🔌 Pasos para impresora por **cable**:\n"
                "1) Verifica el cable USB/Red y prueba otro puerto.\n"
                "2) Panel de control → Dispositivos e impresoras → Agregar impresora.\n"
                "3) Reinstala/actualiza el driver del fabricante.\n"
                "4) Imprime página de prueba.\n\n"
                "🤖 ¿Se solucionó? (si/no)")
    if "wifi" in t or "wi-fi" in t:
        d["imp_tipo"] = "wifi"
        return ("📡 Pasos para impresora por **Wi-Fi**:\n"
                "1) Asegúrate que impresora y PC estén en la **misma red**.\n"
                "2) Revisa la IP de la impresora.\n"
                "3) Agregar por dirección TCP/IP con la IP.\n"
                "4) Reinstala/actualiza el driver si no la detecta.\n\n"
                "🤖 ¿Se solucionó? (si/no)")
    set_state(user_id, IMP_TIPO)
    return "Responde *cable* o *wifi*."

def impresora_confirmar(user_id, text):
    d = get_data(user_id)
    t = _nl(text)
    if t == "si":
        set_state(user_id, OTRO_PROBLEMA)
        return "✅ ¡Excelente! ¿Tienes *otro* problema? (si/no)"
    if t == "no":
        set_state(user_id, CONFIRMAR_TICKET)
        tip_extra = ""
        if d.get("imp_tipo") == "wifi":
            tip_extra = "\n🔎 Extra: Revisa firewall/puertos y reserva DHCP para que la IP no cambie."
        elif d.get("imp_tipo") == "cable":
            tip_extra = "\n🔎 Extra: Prueba otro cable/puerto y limpia la cola de impresión."
        return "😕 Entendido. Puedo ayudarte a **levantar un ticket**." + tip_extra + "\n\n¿Deseas levantar un ticket? (si/no)"
    return "Responde 'si' o 'no'."

# ===== CORREO – PROBLEMAS =====
def correo_prob_tipo(user_id, text):
    d = get_data(user_id)
    t = _nl(text)
    if "busqueda" in t or "antigu" in t or "viejo" in t:
        d["correo_prob"] = "busqueda"
        set_state(user_id, COR_CONFIRMA)
        return ("🔎 **Búsqueda de correos antiguos** – Pasos:\n"
                "1) Cierra Outlook.\n"
                "2) Panel de control → Opciones de indización.\n"
                "3) Marca **Microsoft Outlook**.\n"
                "4) Opciones avanzadas → Reconstruir índice.\n"
                "5) En Outlook: Archivo → Opciones → Buscar (verifica filtros).\n\n"
                "🤖 ¿Se solucionó? (si/no)")
    if "envio" in t or "envío" in t or "recibo" in t or "enviar" in t or "recibir" in t:
        d["correo_prob"] = "envio_recibo"
        set_state(user_id, COR_CONFIRMA)
        return ("📤 **Envío y recibo de correos** – Pasos:\n"
                "1) Verifica usuario y contraseña.\n"
                "2) Revisa cuota y Bandeja de salida.\n"
                "3) Servidores:\n"
                "   - SMTP: 587/TLS (o 465/SSL)\n"
                "   - IMAP: 993/SSL (o POP3 995)\n"
                "4) Prueba antivirus/firewall.\n"
                "5) Conectividad a hosts SMTP/IMAP (ping/telnet).\n\n"
                "🤖 ¿Se solucionó? (si/no)")
    return ("Por favor escribe exactamente una de estas opciones:\n"
            "- *Búsqueda de correos antiguos*\n"
            "- *Envío y recibo de correos*")

def correo_prob_confirmar(user_id, text):
    d = get_data(user_id)
    t = _nl(text)
    if t == "si":
        set_state(user_id, OTRO_PROBLEMA)
        return "✅ ¡Excelente! ¿Tienes *otro* problema? (si/no)"
    if t == "no":
        set_state(user_id, CONFIRMAR_TICKET)
        extra = ""
        if d.get("correo_prob") == "envio_recibo":
            extra = "\n🔎 Extra: Verifica autenticación SMTP y registros SPF/DKIM/DMARC."
        elif d.get("correo_prob") == "busqueda":
            extra = "\n🔎 Extra: Reconstruye el OST y activa modo caché en Outlook."
        return "😕 Entendido. Puedo ayudarte a **levantar un ticket**." + extra + "\n\n¿Deseas levantar un ticket? (si/no)"
    return "Responde 'si' o 'no'."

# ===== ALTA CORREO (NUEVO INGRESO) =====
def correo_alta_nombre(user_id, text):
    d = get_data(user_id)
    d.setdefault("alta", {})
    d["alta"]["nombres"] = _n(text)
    set_state(user_id, C_APELLIDO)
    return "Apellido(s):"

def correo_alta_apellido(user_id, text):
    d = get_data(user_id)
    d["alta"]["apellidos"] = _n(text)
    set_state(user_id, C_AREA)
    return "Área/Departamento:"

def correo_alta_area(user_id, text):
    d = get_data(user_id)
    d["alta"]["area"] = _n(text)
    set_state(user_id, C_PUESTO)
    return "Puesto:"

def correo_alta_puesto(user_id, text):
    d = get_data(user_id)
    d["alta"]["puesto"] = _n(text)
    set_state(user_id, C_JEFE)
    return "Jefe directo (nombre):"

def correo_alta_jefe(user_id, text):
    d = get_data(user_id)
    d["alta"]["jefe"] = _n(text)
    set_state(user_id, C_FECHA_INGRESO)
    return "Fecha de ingreso (YYYY-MM-DD):"

def correo_alta_fecha(user_id, text):
    d = get_data(user_id)
    d["alta"]["fecha_ingreso"] = _n(text)
    set_state(user_id, C_CONTACTO)
    return "Correo alterno o teléfono de contacto (para enviar credenciales):"

def correo_alta_contacto(user_id, text):
    d = get_data(user_id)
    d["alta"]["contacto"] = _n(text)
    a = d["alta"]
    set_state(user_id, C_CONFIRMAR)
    return ("¿Confirmas la solicitud de creación de correo? (si/no)\n"
            f"- Nombre: {a.get('nombres','')} {a.get('apellidos','')}\n"
            f"- Área: {a.get('area','')} | Puesto: {a.get('puesto','')}\n"
            f"- Jefe: {a.get('jefe','')} | Ingreso: {a.get('fecha_ingreso','')}\n"
            f"- Contacto: {a.get('contacto','')}")

def correo_alta_confirmar(user_id, text):
    t = _nl(text)
    d = get_data(user_id)
    if t == "si":
        a = d.get("alta", {})
        guardar_csv(
            CSV_SOLIC_CORREO_PATH,
            ["Nombres", "Apellidos", "Área", "Puesto", "Jefe", "FechaIngreso", "Contacto"],
            [a.get("nombres",""), a.get("apellidos",""), a.get("area",""), a.get("puesto",""),
             a.get("jefe",""), a.get("fecha_ingreso",""), a.get("contacto","")]
        )
        despedir_y_cerrar(user_id)
        return "✅ Solicitud de creación de correo registrada. ¡Gracias!\n👋 Para iniciar de nuevo escribe *menu*."
    if t == "no":
        set_state(user_id, PREGUNTA)
        return "❌ Solicitud cancelada. Puedes iniciar otra escribiendo *nuevo correo*."
    return "Responde 'si' o 'no'."

# =====================
# RUTEO POR ESTADO
# =====================
def route_message(user_id: str, text: str) -> str:
    # Atajos globales
    if _nl(text) in {"start", "inicio", "menu", "/start", "/reset"}:
        USERS[user_id] = {"state": PREGUNTA, "data": {}}
        return ("🤖 Hola, soy Beta-Bot (WhatsApp).\n"
                "Cuéntame tu problema o escribe *ticket* para crear uno.")

    state = get_state(user_id)

    if state == PREGUNTA:
        return manejar_pregunta(user_id, text)

    if state == PREGUNTAR_CONEXION:
        return preguntar_conexion(user_id, text)

    if state == PREGUNTAR_REVISION:
        return preguntar_revision(user_id, text)

    if state == CONFIRMAR:
        return confirmar_solucion(user_id, text)

    if state == CONFIRMAR_TICKET:
        return confirmar_ticket(user_id, text)

    if state == OTRO_PROBLEMA:
        t = _nl(text)
        if t == "si":
            set_state(user_id, PREGUNTA)
            return "Cuéntame tu siguiente problema:"
        if t == "no":
            despedir_y_cerrar(user_id)
            return "👋 ¡Listo! Gracias por contactarme. Para iniciar de nuevo escribe *menu*."
        return "Responde 'si' o 'no'."

    # Ticket
    if state == TICKET_NOMBRE:
        set_state(user_id, TICKET_CORREO)
        return ticket_nombre(user_id, text)
    if state == TICKET_CORREO:
        return ticket_correo(user_id, text)
    if state == TICKET_ZONA:
        return ticket_zona(user_id, text)
    if state == TICKET_DEPTO:
        return ticket_depto(user_id, text)
    if state == TICKET_DESC:
        return ticket_desc(user_id, text)
    if state == TICKET_PRIORIDAD:
        return ticket_prioridad(user_id, text)

    # Impresora
    if state == IMP_TIPO:
        return impresora_tipo(user_id, text)
    if state == IMP_CONFIRMA:
        return impresora_confirmar(user_id, text)

    # Correo problemas
    if state == COR_TIPO:
        return correo_prob_tipo(user_id, text)
    if state == COR_CONFIRMA:
        return correo_prob_confirmar(user_id, text)

    # Alta correo nuevo ingreso
    if state == C_NOMBRE:
        return correo_alta_nombre(user_id, text)
    if state == C_APELLIDO:
        return correo_alta_apellido(user_id, text)
    if state == C_AREA:
        return correo_alta_area(user_id, text)
    if state == C_PUESTO:
        return correo_alta_puesto(user_id, text)
    if state == C_JEFE:
        return correo_alta_jefe(user_id, text)
    if state == C_FECHA_INGRESO:
        return correo_alta_fecha(user_id, text)
    if state == C_CONTACTO:
        return correo_alta_contacto(user_id, text)
    if state == C_CONFIRMAR:
        return correo_alta_confirmar(user_id, text)

    # Fallback
    set_state(user_id, PREGUNTA)
    return "No entendí bien. Cuéntame tu problema o escribe *menu* para reiniciar."

# =====================
# FLASK APP (WEBHOOK)
# =====================
app = Flask(__name__)

@app.route("/webhook", methods=["GET"])
def verify():
    # Verificación de webhook de Meta (cuando configuras la suscripción)
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge, 200
    return "Error de verificación", 403

@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json()
    # Descomentar para ver payload:
    # print(json.dumps(data, indent=2, ensure_ascii=False))

    entry = (data or {}).get("entry", [])
    if not entry:
        return jsonify({"status": "ignored"}), 200

    changes = entry[0].get("changes", [])
    if not changes:
        return jsonify({"status": "ignored"}), 200

    value = changes[0].get("value", {})
    messages = value.get("messages", [])
    if not messages:
        # Puede ser un status message (ack de entrega, etc.)
        return jsonify({"status": "ok"}), 200

    msg = messages[0]
    from_number = msg.get("from")            # Ej: "5215555555555"
    msg_type = msg.get("type")

    if msg_type == "text":
        text = msg["text"]["body"]
    else:
        # Para simplicidad, manejamos solo texto aquí.
        text = "(Contenido no textual recibido)"

    # Ruteo y respuesta
    respuesta = route_message(from_number, text)
    send_text(from_number, respuesta)

    return jsonify({"status": "sent"}), 200

if __name__ == "__main__":
    # Ejecuta:  python app_whatsapp_bot.py
    # Expone en puerto 3000 (cámbialo si gustas)
    app.run(host="0.0.0.0", port=3000, debug=True)
