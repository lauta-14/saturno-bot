import calendar
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import os
import json
from datetime import time, datetime, timedelta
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

DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
RECURRENCIA_LABELS = {"daily": "diario", "weekly": "semanal", "monthly": "mensual"}


def now_ar() -> datetime:
    return datetime.now(TZ)


def today_ar() -> str:
    return now_ar().date().isoformat()


def is_allowed(chat_id: int) -> bool:
    return not ALLOWED_CHAT_IDS or chat_id in ALLOWED_CHAT_IDS


def add_one_month(dt: datetime) -> datetime:
    year = dt.year + (dt.month // 12)
    month = (dt.month % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return dt.replace(year=year, month=month, day=min(dt.day, last_day))


def next_occurrence(dt: datetime, recurrence: str) -> datetime:
    if recurrence == "daily":
        return dt + timedelta(days=1)
    if recurrence == "weekly":
        return dt + timedelta(weeks=1)
    if recurrence == "monthly":
        return add_one_month(dt)
    return dt


def cancel_scheduled_reminder(job_queue, task_id: int):
    if not job_queue:
        return
    for job in job_queue.get_jobs_by_name(f"reminder_{task_id}"):
        job.schedule_removal()


def schedule_reminder(job_queue, task_id: int, chat_id: int, remind_at: datetime):
    cancel_scheduled_reminder(job_queue, task_id)
    remind_dt = remind_at.astimezone(TZ) if remind_at.tzinfo else remind_at.replace(tzinfo=TZ)
    when = 5 if remind_dt <= now_ar() else remind_dt
    job_queue.run_once(
        send_reminder,
        when=when,
        data={"task_id": task_id, "chat_id": chat_id},
        name=f"reminder_{task_id}",
    )


async def send_reminder(context: ContextTypes.DEFAULT_TYPE):
    task_id = context.job.data["task_id"]
    task = db.get_task_by_id(task_id)

    if not task or task["status"] != "pendiente" or task["reminded"]:
        return

    tag = task["subject"] if task["subject"] else task["category"]
    msg = f"⏰ *Recordatorio*\n• *{tag}:* {task['title']}"

    recurrence = task.get("recurrence")
    if recurrence in RECURRENCIA_LABELS:
        msg += f"\n🔁 _Repetición {RECURRENCIA_LABELS[recurrence]}_"

    await context.bot.send_message(chat_id=task["chat_id"], text=msg, parse_mode="Markdown")

    if recurrence in RECURRENCIA_LABELS and task["remind_at"]:
        next_dt = next_occurrence(task["remind_at"].astimezone(TZ), recurrence)
        while next_dt <= now_ar():
            next_dt = next_occurrence(next_dt, recurrence)
        db.reschedule_reminder(task_id, next_dt, next_dt.date().isoformat())
        schedule_reminder(context.job_queue, task_id, task["chat_id"], next_dt)
    else:
        db.mark_reminded(task_id)


def get_system_prompt():
    now = now_ar()
    dia_semana = DIAS_SEMANA[now.weekday()]
    return f"""
Sos Saturno, un asistente personal de estudio y organización.
Fecha y hora actual (Argentina): {dia_semana} {now.strftime("%Y-%m-%d %H:%M")}.

Analizá el mensaje, audio, imagen o PDF del usuario y devolvé SIEMPRE un JSON válido con esta estructura:
{{
  "reply": "Respuesta cálida, clara y breve para el usuario",
  "new_tasks": [
    {{
      "title": "Descripción",
      "due_date": "YYYY-MM-DD",
      "category": "Estudio|Personal|Seguimiento",
      "subject": "Materia o null",
      "remind_at": "YYYY-MM-DD HH:MM o null",
      "recurrence": "daily|weekly|monthly o null"
    }}
  ],
  "completed_task_ids": [1, 2]
}}

Reglas para recordatorios y fechas:
- Si el usuario pide que le avises a una hora exacta o en X minutos/horas, calculá "remind_at" en formato "YYYY-MM-DD HH:MM" (hora Argentina).
- Si dice que algo "tiene que estar listo para las HH:MM", agendá "remind_at" 30 o 60 minutos antes y aclarale en "reply" a qué hora le vas a avisar.
- Si pide un recordatorio para un día de la semana o del mes sin indicar horario (ej. "recordame el viernes" o "recordame el 15 del mes que viene"), usá las 09:00 de ese día en "remind_at" y confirmale fecha y hora en "reply".
- Si pide que sea repetitivo ("todos los días", "todas las semanas", "cada lunes", "todos los meses"), completá "recurrence" con "daily", "weekly" o "monthly". Si es de una sola vez, dejalo en null.
- Si es una tarea común sin pedido de alerta horaria, dejá "remind_at" en null.
- Si el usuario manda un cronograma (foto o PDF), extraé todas las fechas y temas en new_tasks.
- Si el usuario cuenta lo que ya hizo o pide cancelar un pendiente/recordatorio, devolvé los IDs correspondientes en completed_task_ids.
"""


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    print(f"CHAT_ID detectado: {chat_id}")
    if not is_allowed(chat_id):
        await update.message.reply_text("¡Hola! Ya registré tu ID. Avisame cuando esté habilitado tu acceso ✨")
        return
    await update.message.reply_text(
        "¡Hola! Soy Saturno, tu asistente personal 🤖✨\n"
        "Mandame tus cronogramas (PDF o foto), audios, pendientes o pedime recordatorios para hoy, la semana o el mes."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return

    pending = [dict(row) for row in db.get_all_pending_tasks(chat_id)]
    contents = [
        f"Tareas y recordatorios pendientes actuales: {json.dumps(pending, ensure_ascii=False, default=str)}"
    ]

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
        remind_dt = None
        remind_raw = t.get("remind_at")
        if remind_raw:
            try:
                remind_dt = datetime.strptime(remind_raw, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            except ValueError:
                remind_dt = None

        recurrence = t.get("recurrence")
        if recurrence not in RECURRENCIA_LABELS:
            recurrence = None

        due_date = t.get("due_date") or (remind_dt.date().isoformat() if remind_dt else today_ar())
        task_id = db.add_task(
            chat_id=chat_id,
            title=t["title"],
            due_date=due_date,
            category=t.get("category", "Personal"),
            subject=t.get("subject"),
            remind_at=remind_dt,
            recurrence=recurrence,
        )

        if remind_dt:
            schedule_reminder(context.job_queue, task_id, chat_id, remind_dt)

    for task_id in data.get("completed_task_ids", []):
        if db.complete_task(chat_id, task_id):
            cancel_scheduled_reminder(context.job_queue, task_id)

    await update.message.reply_text(data.get("reply", "Listo, anotado."))


async def send_summary_to(bot, chat_id: int):
    db.rollover_unfinished_tasks(chat_id)
    today = today_ar()
    tasks = db.get_tasks_for_date(chat_id, today)

    hour = now_ar().hour
    if 5 <= hour < 12:
        greeting = "☀️ *¡Buen día!*"
    elif 12 <= hour < 20:
        greeting = "🌤️ *¡Buenas tardes!*"
    else:
        greeting = "🌙 *¡Buenas noches!*"

    lines = [f"{greeting} Esto es lo que tenés para hoy:\n"]

    if not tasks:
        lines.append("No tenés tareas agendadas para hoy. ¡Mandame si querés sumar algo!")
    else:
        for t in tasks:
            tag = t["subject"] if t["subject"] else t["category"]
            hora = f" ⏰ {t['remind_at'].astimezone(TZ).strftime('%H:%M')}" if t.get("remind_at") else ""
            arrastre = " 🔁" if t["rolled_over"] > 0 else ""
            lines.append(f"• *{tag}:* {t['title']}{hora}{arrastre}")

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
    today = today_ar()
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
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return
    await send_summary_to(context.bot, chat_id)


async def cmd_agenda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra tareas y recordatorios programados para los próximos 30 días."""
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return

    tasks = db.get_upcoming_tasks(chat_id, days=30)
    if not tasks:
        await update.message.reply_text("📅 No tenés pendientes ni recordatorios para los próximos 30 días.")
        return

    lines = ["📅 *Tu agenda (próximos 30 días):*\n"]
    last_date = None
    for t in tasks:
        if t["due_date"] != last_date:
            d = datetime.strptime(t["due_date"], "%Y-%m-%d")
            dia = DIAS_SEMANA[d.weekday()].capitalize()
            lines.append(f"\n*{dia} {d.strftime('%d/%m')}*")
            last_date = t["due_date"]

        tag = t["subject"] if t["subject"] else t["category"]
        hora = f" ⏰ {t['remind_at'].astimezone(TZ).strftime('%H:%M')}" if t.get("remind_at") else ""
        rec = f" 🔁 ({RECURRENCIA_LABELS[t['recurrence']]})" if t.get("recurrence") in RECURRENCIA_LABELS else ""
        lines.append(f"• *{tag}:* {t['title']}{hora}{rec}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_noche(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not is_allowed(chat_id):
        return
    await send_night_checkin_to(context.bot, chat_id)


async def cmd_progreso(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
            pass

    HTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main():
    db.init_db()
    threading.Thread(target=run_health_server, daemon=True).start()
    app = Application.builder().token(os.getenv("TELEGRAM_TOKEN")).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_message))
    app.add_handler(CommandHandler("hoy", cmd_hoy))
    app.add_handler(CommandHandler("agenda", cmd_agenda))
    app.add_handler(CommandHandler("noche", cmd_noche))
    app.add_handler(CommandHandler("progreso", cmd_progreso))

    # Mensajes automáticos: 9:00 AM y 21:30 PM (hora Argentina)
    app.job_queue.run_daily(morning_summary, time=time(9, 0, tzinfo=TZ))
    app.job_queue.run_daily(night_checkin, time=time(21, 30, tzinfo=TZ))

    # Restaurar recordatorios pendientes tras un reinicio/deploy
    restored = db.get_pending_reminders()
    for r in restored:
        schedule_reminder(app.job_queue, r["id"], r["chat_id"], r["remind_at"])
    print(f"Bot corriendo... ({len(restored)} recordatorios restaurados)")

    app.run_polling()


if __name__ == "__main__":
    main()