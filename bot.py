"""
PNG -> Sticker Telegram Bot (to'liq avtomatik sticker to'plami bilan)
----------------------------------------------------------------------
Bu bot:
  1. Foydalanuvchidan PNG/rasm oladi
  2. Uni Telegram sticker talablariga moslaydi (512x512, <512KB, shaffof fon)
  3. Foydalanuvchidan shu rasm uchun EMOJI so'raydi
  4. Botning o'zi Telegram Bot API orqali (create_new_sticker_set /
     add_sticker_to_set) sticker to'plamini yaratadi yoki unga qo'shadi
     — @Stickers botga qo'lda borish shart emas!

Har bir foydalanuvchi uchun bitta shaxsiy sticker to'plami avtomatik
yaratiladi: nomi masalan "u123456789_by_MeningBotim_bot"
(Telegram talabi: nom "by_<bot_username>" bilan tugashi kerak).

O'RNATISH:
    pip install python-telegram-bot pillow --break-system-packages

ISHGA TUSHIRISH:
    export BOT_TOKEN="123456:ABC-your-token-here"
    python3 bot.py

Token olish: Telegram'da @BotFather ga yozing -> /newbot
"""

import io
import os
import re
import logging

from PIL import Image
from telegram import Update, InputSticker
from telegram.constants import StickerFormat
from telegram.ext import (
    Application,
    MessageHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

MAX_SIZE_BYTES = 512 * 1024
TARGET_DIM = 512

# Conversation state
WAITING_EMOJI = 1

EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]+",
    flags=re.UNICODE,
)


def convert_to_sticker_bytes(raw_bytes: bytes) -> bytes:
    """Rasmni Telegram sticker talablariga moslab, PNG bytes qaytaradi."""
    img = Image.open(io.BytesIO(raw_bytes))

    if img.mode != "RGBA":
        img = img.convert("RGBA")

    w, h = img.size
    if w >= h:
        new_w = TARGET_DIM
        new_h = max(1, round(h * TARGET_DIM / w))
    else:
        new_h = TARGET_DIM
        new_w = max(1, round(w * TARGET_DIM / h))

    img = img.resize((new_w, new_h), Image.LANCZOS)

    canvas = Image.new("RGBA", (TARGET_DIM, TARGET_DIM), (0, 0, 0, 0))
    offset = ((TARGET_DIM - new_w) // 2, (TARGET_DIM - new_h) // 2)
    canvas.paste(img, offset, img)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()

    if len(data) > MAX_SIZE_BYTES:
        for colors in (256, 128, 64, 32, 16):
            quant = canvas.quantize(colors=colors, method=Image.MEDIANCUT)
            buf = io.BytesIO()
            quant.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            if len(data) <= MAX_SIZE_BYTES:
                break

    return data


def sticker_set_name(user_id: int, bot_username: str) -> str:
    """Telegram qoidasi: nom lotin harf/raqam bilan boshlanadi,
    faqat harf/raqam/pastki chiziq, va aynan '_by_<bot_username>' bilan tugaydi."""
    return f"u{user_id}_by_{bot_username}"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Salom! Menga PNG (yoki istalgan) rasm yuboring.\n\n"
        "Men uni sticker formatiga moslab, so'ng sizning shaxsiy sticker "
        "to'plamingizga avtomatik qo'shib qo'yaman — @Stickers botga "
        "borishingiz shart emas!"
    )


async def handle_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message

    if msg.document:
        file_obj = await msg.document.get_file()
    elif msg.photo:
        file_obj = await msg.photo[-1].get_file()
    else:
        await msg.reply_text("Iltimos PNG yoki boshqa rasm fayl yuboring.")
        return ConversationHandler.END

    raw = await file_obj.download_as_bytearray()

    try:
        sticker_bytes = convert_to_sticker_bytes(bytes(raw))
    except Exception as e:
        logger.exception("Konvertatsiyada xatolik")
        await msg.reply_text(f"Xatolik yuz berdi: {e}")
        return ConversationHandler.END

    # Keyingi bosqichda ishlatish uchun saqlab qo'yamiz
    context.user_data["pending_sticker_bytes"] = sticker_bytes

    await msg.reply_text(
        "Tayyor! Endi shu sticker uchun bitta emoji yuboring "
        "(masalan: 😄). Shu emoji sticker to'plamida uni topishga yordam beradi."
    )
    return WAITING_EMOJI


async def handle_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    found = EMOJI_PATTERN.findall(text)
    emoji = "".join(found)[:1] if found else None

    if not emoji:
        await update.message.reply_text(
            "Bu emojiga o'xshamayapti 🙂 Iltimos faqat bitta emoji yuboring, "
            "masalan: 😄"
        )
        return WAITING_EMOJI

    sticker_bytes = context.user_data.get("pending_sticker_bytes")
    if not sticker_bytes:
        await update.message.reply_text(
            "Avval menga rasm yuboring, keyin emoji so'rayman."
        )
        return ConversationHandler.END

    user = update.effective_user
    bot = context.bot
    bot_username = (await bot.get_me()).username
    set_name = sticker_set_name(user.id, bot_username)
    set_title = f"{user.first_name}'ning stikerlari"

    sticker_file = io.BytesIO(sticker_bytes)
    sticker_file.name = "sticker.png"

    input_sticker = InputSticker(
        sticker=sticker_file,
        emoji_list=[emoji],
        format=StickerFormat.STATIC,
    )

    try:
        # Avval mavjud to'plamga qo'shishga urinamiz
        try:
            await bot.add_sticker_to_set(
                user_id=user.id,
                name=set_name,
                sticker=input_sticker,
            )
            action = "qo'shildi"
        except Exception as add_err:
            # To'plam mavjud bo'lmasa -> yangi to'plam yaratamiz
            # (Telegram xato matnini har xil holatda qaytarishi mumkin,
            # shuning uchun kichik harflarga o'tkazib tekshiramiz)
            err_text = str(add_err).lower()
            if "invalid" in err_text or "not found" in err_text:
                sticker_file.seek(0)
                await bot.create_new_sticker_set(
                    user_id=user.id,
                    name=set_name,
                    title=set_title,
                    stickers=[input_sticker],
                )
                action = "yaratildi"
            else:
                raise

    except Exception as e:
        logger.exception("Sticker to'plamiga qo'shishda xatolik")
        await update.message.reply_text(
            f"Sticker to'plamiga qo'shib bo'lmadi: {e}\n\n"
            f"Eslatma: to'plam avval boshqa emoji/nom bilan band bo'lishi "
            f"yoki hajm/format cheklovlari sabab bo'lishi mumkin."
        )
        context.user_data.pop("pending_sticker_bytes", None)
        return ConversationHandler.END

    pack_link = f"https://t.me/addstickers/{set_name}"
    await update.message.reply_text(
        f"Bajarildi! Sticker to'plamingizga {action}.\n"
        f"To'plamni shu yerdan ochishingiz mumkin:\n{pack_link}"
    )
    context.user_data.pop("pending_sticker_bytes", None)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("pending_sticker_bytes", None)
    await update.message.reply_text("Bekor qilindi.")
    return ConversationHandler.END


def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit(
            "BOT_TOKEN environment variable topilmadi. "
            "export BOT_TOKEN='...' qilib qayta ishga tushiring."
        )

    app = Application.builder().token(token).build()

    conv = ConversationHandler(
        entry_points=[MessageHandler(filters.PHOTO | filters.Document.IMAGE, handle_image)],
        states={
            WAITING_EMOJI: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_emoji)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv)

    logger.info("Bot ishga tushdi...")
    app.run_polling()


if __name__ == "__main__":
    main()
