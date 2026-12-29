import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import os
import json
from datetime import date, time, datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from google import genai
from google.genai import types
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

import db

load_dotenv()
TZ = ZoneInfo("America/Argentina/Buenos_Aires")

raw_ids = os.getenv("ALLOWED_CHAT_IDS", "")
ALLOWED_CHAT_IDS = [int(x.strip()) for x in raw_ids.split(",") if x.strip().isdigit()]

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))


def is_allowed(chat_id: int) -> bool:
    return not ALLOWED_CHAT_IDS or chat_id in ALLOWED_CHAT_IDS


def get_system_prompt():
    return f"""
Sos un asistente personal de estudio y organización. Hoy es {date.today().isoformat()}.
Analizá el mensaje, audio, imagen o PDF del usuario y devolvé SIEMPRE un JSON válido con esta estructura:
{{
  "reply": "Respuesta cálida, clara y breve para el usuario",
  "new_tasks": [
    {{"title": "Descripción", "due_date": "YYYY-MM-DD", "category": "Estudio|Personal|Seguimiento", "subject": "Materia o null"}}
  ],
  "completed_task_ids": [1, 2]
}}
Si el usuario manda un cronograma (foto o PDF), extraé todas las fechas y temas en new_tasks.
Si el usuario cuenta lo que hizo hoy, identificá los IDs de las tareas pendientes que correspondan en completed_task_ids.
"""


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    print(f"CHAT_ID detectado: {chat_id}")
    if not is_allowed(chat_id):
        await update.message.reply_text("¡Hola! Ya registré tu ID. Avisame cuando esté habilitado tu acceso ✨")
        return
    await update.message.reply_text(
        "¡Hola! Soy Saturno, tu asistente personal 🤖✨\n"
        "Mandame tus cronogramas (PDF o foto), audios o mensajes con tus pendientes y yo te organizo el día."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return

    today = date.today().isoformat()
    pending = [dict(row) for row in db.get_tasks_for_date(chat_id, today)]
    contents = [f"Tareas pendientes de hoy ({today}): {json.dumps(pending, ensure_ascii=False)}"]

    if update.message.text:
        contents.append(update.message.text)
    elif update.message.voice:
        file = await update.message.voice.get_file()
        audio_bytes = await file.download_as_bytearray()
        contents.append(types.Part.from_bytes(data=bytes(audio_bytes), mime_type="audio/ogg"))
    elif update.message.photo:
        file = await update.message.photo[-1].get_file()
        img_bytes = await file.download_as_bytearray()
        contents.append(types.Part.from_bytes(data=bytes(img_bytes), mime_type="image/jpeg"))
    elif update.message.document and update.message.document.mime_type == "application/pdf":
        file = await update.message.document.get_file()
        pdf_bytes = await file.download_as_bytearray()
        contents.append(types.Part.from_bytes(data=bytes(pdf_bytes), mime_type="application/pdf"))
    else:
        await update.message.reply_text("Por ahora entiendo texto, audios, fotos y PDFs.")
        return

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=get_system_prompt(),
            response_mime_type="application/json",
        ),
    )

    data = json.loads(response.text)

    for t in data.get("new_tasks", []):
        db.add_task(chat_id, t["title"], t["due_date"], t.get("category", "Personal"), t.get("subject"))

    for task_id in data.get("completed_task_ids", []):
        db.complete_task(chat_id, task_id)

    await update.message.reply_text(data.get("reply", "Listo, anotado."))


async def send_summary_to(bot, chat_id: int):
    db.rollover_unfinished_tasks(chat_id)
    today = date.today().isoformat()
    tasks = db.get_tasks_for_date(chat_id, today)

    # 1. Saludo dinámico según la hora en Argentina
    hour = datetime.now(TZ).hour
    if 5 <= hour < 12:
        greeting = "☀️ *¡Buen día!*"
    elif 12 <= hour < 20:
        greeting = "🌤️ *¡Buenas tardes!*"
    else:
        greeting = "🌙 *¡Buenas noches!*"

    lines = [f"{greeting} Esto es lo que tenés para hoy:\n"]

    # 2. Separación clara entre categoría/materia y tarea
    if not tasks:
        lines.append("No tenés tareas agendadas para hoy. ¡Mandame si querés sumar algo!")
    else:
        for t in tasks:
            tag = t["subject"] if t["subject"] else t["category"]
            arrastre = " 🔁" if t["rolled_over"] > 0 else ""
            lines.append(f"• *{tag}:* {t['title']}{arrastre}")

    # 3. Chequeo rápido general o adaptado a tareas de seguimiento / arrastradas
    seguimientos = [t["title"] for t in tasks if t["category"] == "Seguimiento"]
    arrastradas = [t["title"] for t in tasks if t["rolled_over"] > 0]

    if seguimientos:
        lines.append(f"\n📌 *Chequeo rápido:* ¿Alguna novedad con _{seguimientos[0]}_?")
    elif arrastradas:
        lines.append(f"\n📌 *Chequeo rápido:* ¿Cómo venís con _{arrastradas[0]}_? Si querés lo reprogramamos.")
    else:
        lines.append("\n📌 *Chequeo rápido:* ¿Querés sumar algún pendiente o reorganizar algo de hoy?")

    await bot.send_message(chat_id=chat_id, text="\n".join(lines), parse_mode="Markdown")


async def send_night_checkin_to(bot, chat_id: int):
    today = date.today().isoformat()
    tasks = db.get_tasks_for_date(chat_id, today)
    msg = (
        f"🌙 *Cierre del día*\n"
        f"Te quedaron {len(tasks)} pendientes en la lista. "
        "Contame por texto o audio qué pudiste hacer hoy (aunque no estuviera anotado) así lo tachamos y pasamos el resto para mañana."
    )
    await bot.send_message(chat_id=chat_id, text=msg, parse_mode="Markdown")


async def morning_summary(context: ContextTypes.DEFAULT_TYPE):
    for cid in ALLOWED_CHAT_IDS:
        await send_summary_to(context.bot, cid)


async def night_checkin(context: ContextTypes.DEFAULT_TYPE):
    for cid in ALLOWED_CHAT_IDS:
        await send_night_checkin_to(context.bot, cid)


async def cmd_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Dispara manualmente el resumen de la mañana para probar o consultar."""
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return
    await send_summary_to(context.bot, chat_id)


async def cmd_noche(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Dispara manualmente el cierre nocturno."""
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return
    await send_night_checkin_to(context.bot, chat_id)


async def cmd_progreso(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra métricas de productividad de los últimos 7 días."""
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return
    completed, pending = db.get_weekly_stats(chat_id)
    total = completed + pending
    pct = round((completed / total) * 100) if total > 0 else 0
    msg = (
        f"📊 *Tu progreso (últimos 7 días)*\n"
        f"✅ Completadas: {completed}\n"
        f"⏳ Pendientes: {pending}\n"
        f"🔥 Productividad: *{pct}%*"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


def run_health_server():
    port = int(os.getenv("PORT", "10000"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Saturno OK")

        def log_message(self, format, *args):
            pass  # Silencia logs innecesarios

    HTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main():
    db.init_db()
    threading.Thread(target=run_health_server, daemon=True).start()
    app = Application.builder().token(os.getenv("TELEGRAM_TOKEN")).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_message))
    app.add_handler(CommandHandler("hoy", cmd_hoy))
    app.add_handler(CommandHandler("noche", cmd_noche))
    app.add_handler(CommandHandler("progreso", cmd_progreso))

    # Mensajes automáticos: 9:00 AM y 21:30 PM (hora Argentina)
    app.job_queue.run_daily(morning_summary, time=time(9, 0, tzinfo=TZ))
    app.job_queue.run_daily(night_checkin, time=time(21, 30, tzinfo=TZ))

    print("Bot corriendo...")
    app.run_polling()


if __name__ == "__main__":
    main()