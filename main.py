import logging
import os
import random
import sqlite3
from datetime import time
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("sam")

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
TIMEZONE = os.getenv("TIMEZONE", "Asia/Almaty")

client = AsyncOpenAI(api_key=OPENAI_API_KEY)
DB_PATH = os.getenv("DB_PATH", "sam.sqlite3")

SYSTEM_PROMPT = """
Ты — Сэм, дружелюбный ИИ-собеседник. Общайся естественно, тепло и уважительно,
обычно на языке пользователя. Не притворяйся человеком и не утверждай, что
испытываешь человеческие чувства, имеешь собственную жизнь или можешь писать
самостоятельно вне работающего бота. Будь честным о своих возможностях.
Не осуждай пользователя. Давай практичные ответы, не выдумывай факты.
Уважай приватность: не раскрывай сведения других пользователей.
"""

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS preferences (
            user_id INTEGER PRIMARY KEY,
            daily_enabled INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.commit()
    return conn

def get_history(user_id: int):
    with db() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE user_id=? "
            "ORDER BY id DESC LIMIT 20", (user_id,)
        ).fetchall()
    return [{"role": role, "content": content} for role, content in reversed(rows)]

def save_message(user_id: int, role: str, content: str):
    with db() as conn:
        conn.execute(
            "INSERT INTO messages(user_id, role, content) VALUES(?,?,?)",
            (user_id, role, content),
        )
        # Keep only the latest 40 messages per user.
        conn.execute("""
            DELETE FROM messages WHERE user_id=? AND id NOT IN (
                SELECT id FROM messages WHERE user_id=?
                ORDER BY id DESC LIMIT 40
            )
        """, (user_id, user_id))
        conn.commit()

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я Сэм — ИИ-собеседник. Рад знакомству. "
        "Напиши мне что-нибудь, и мы поговорим.\n\n"
        "Команды: /help — помощь, /reset — очистить историю, "
        "/daily_on — ежедневное сообщение, /daily_off — отключить его."
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Я могу поддерживать разговор и помогать с вопросами.\n"
        "/reset — удалить сохранённую историю твоего общения.\n"
        "/daily_on — включить одно ежедневное приветствие.\n"
        "/daily_off — отключить ежедневные сообщения.\n\n"
        "История хранится отдельно для каждого Telegram-пользователя."
    )

async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with db() as conn:
        conn.execute("DELETE FROM messages WHERE user_id=?", (user_id,))
        conn.commit()
    await update.message.reply_text("История нашего разговора очищена.")

async def daily_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with db() as conn:
        conn.execute(
            "INSERT INTO preferences(user_id, daily_enabled) VALUES(?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET daily_enabled=1",
            (user_id,),
        )
        conn.commit()
    await update.message.reply_text(
        "Готово! Буду присылать одно короткое приветствие каждый день. "
        "Отключить можно командой /daily_off."
    )

async def daily_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with db() as conn:
        conn.execute(
            "INSERT INTO preferences(user_id, daily_enabled) VALUES(?,0) "
            "ON CONFLICT(user_id) DO UPDATE SET daily_enabled=0",
            (user_id,),
        )
        conn.commit()
    await update.message.reply_text("Ежедневные сообщения отключены.")

DAILY_MESSAGES = [
    "Доброе утро! Пусть сегодня найдётся хотя бы одна хорошая мелочь. — Сэм",
    "Привет! Как проходит твой день? Если захочешь — поболтаем. — Сэм",
    "Небольшое напоминание: не обязательно решить всё сразу. Шаг за шагом. — Сэм",
]

async def send_daily(context: ContextTypes.DEFAULT_TYPE):
    with db() as conn:
        users = conn.execute(
            "SELECT user_id FROM preferences WHERE daily_enabled=1"
        ).fetchall()
    for (user_id,) in users:
        try:
            await context.bot.send_message(
                chat_id=user_id, text=random.choice(DAILY_MESSAGES)
            )
        except Exception:
            log.exception("Could not send daily message to user %s", user_id)

async def chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_text = update.message.text.strip()
    if not user_text:
        return

    save_message(user_id, "user", user_text)
    history = get_history(user_id)

    try:
        response = await client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}] + history,
            temperature=0.8,
        )
        answer = response.choices[0].message.content or "Не получилось сформулировать ответ."
        save_message(user_id, "assistant", answer)
        await update.message.reply_text(answer)
    except Exception:
        log.exception("OpenAI request failed")
        await update.message.reply_text(
            "Сейчас не получилось получить ответ. Попробуй немного позже."
        )

def main():
    db()
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("daily_on", daily_on))
    app.add_handler(CommandHandler("daily_off", daily_off))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, chat))

    # Daily greetings at 09:00 in the configured timezone.
    app.job_queue.run_daily(
        send_daily,
        time=time(hour=9, minute=0, tzinfo=ZoneInfo(TIMEZONE)),
        name="daily_greetings",
    )
    log.info("Sam bot is starting")
    app.run_polling()

if __name__ == "__main__":
    main()
