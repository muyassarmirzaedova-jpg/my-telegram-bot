import asyncio
import logging
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
import secrets

from aiohttp import web
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
)

# =====================================================
# 1. SOZLAMALAR
# =====================================================

TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("BOT_TOKEN topilmadi. Render Environment Variables bo'limiga kiriting.")

REMINDER_HOUR = 9
TIMEZONE = ZoneInfo("Asia/Tashkent")

# Render Persistent Disk ulansa DB_PATH=/var/data/homekeeper.db deb belgilang.
DB_NAME = os.getenv("DB_PATH", "homekeeper.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("homekeeper")

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())


# =====================================================
# 2. DATABASE
# =====================================================

def get_connection():
    folder = os.path.dirname(DB_NAME)
    if folder:
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(DB_NAME, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                quantity TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                last_reminder TEXT
            )
        """)


def add_user(user_id: int):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
            (user_id,),
        )


def add_product(user_id: int, name: str, quantity: str):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO products (user_id, name, quantity) VALUES (?, ?, ?)",
            (user_id, name, quantity),
        )


def get_products(user_id: int):
    with get_connection() as conn:
        return conn.execute("""
            SELECT id, name, quantity, status
            FROM products
            WHERE user_id = ?
            ORDER BY id
        """, (user_id,)).fetchall()


def get_pending_products(user_id: int):
    with get_connection() as conn:
        return conn.execute("""
            SELECT id, name, quantity
            FROM products
            WHERE user_id = ? AND status = 'pending'
            ORDER BY id
        """, (user_id,)).fetchall()


def mark_bought(product_id: int, user_id: int):
    with get_connection() as conn:
        conn.execute("""
            UPDATE products
            SET status = 'bought'
            WHERE id = ? AND user_id = ?
        """, (product_id, user_id))


def delete_product(product_id: int, user_id: int):
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM products WHERE id = ? AND user_id = ?",
            (product_id, user_id),
        )


def get_users_with_pending():
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT DISTINCT user_id
            FROM products
            WHERE status = 'pending'
        """).fetchall()
    return [row[0] for row in rows]


def reminder_sent(user_id: int, today: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT last_reminder FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return bool(row and row[0] == today)


def save_reminder_date(user_id: int, today: str):
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO users (user_id, last_reminder)
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET last_reminder = excluded.last_reminder
        """, (user_id, today))


# =====================================================
# 3. FSM HOLATLARI
# =====================================================

class AddProduct(StatesGroup):
    name = State()
    quantity = State()


# =====================================================
# 4. ASOSIY MENYU
# =====================================================

def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="➕ Mahsulot qo‘shish"),
                KeyboardButton(text="🛒 Xaridni boshlash"),
            ],
            [
                KeyboardButton(text="📋 Mahsulotlar ro‘yxati"),
                KeyboardButton(text="📊 Hisobot"),
            ],
            [KeyboardButton(text="🗑 Mahsulotni o‘chirish")],
        ],
        resize_keyboard=True,
    )


# =====================================================
# 5. START VA BEKOR QILISH
# =====================================================

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    add_user(message.from_user.id)
    await message.answer(
        "🏠 Assalomu alaykum!\n\n"
        "HomeKeeper Botga xush kelibsiz!\n\n"
        "Bu bot uy-ro‘zg‘or mahsulotlaringizni hisobga oladi "
        "va har kuni eslatib turadi.\n\n"
        "Kerakli bo‘limni tanlang:",
        reply_markup=main_menu(),
    )


@dp.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Amal bekor qilindi.", reply_markup=main_menu())


# =====================================================
# 6. MAHSULOT QO‘SHISH
# =====================================================

@dp.message(F.text == "➕ Mahsulot qo‘shish")
async def add_product_start(message: Message, state: FSMContext):
    await state.set_state(AddProduct.name)
    await message.answer("🛒 Mahsulot nomini kiriting:\n\nMasalan: Guruch")


@dp.message(AddProduct.name)
async def get_product_name(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, mahsulot nomini matn ko‘rinishida yuboring.")
        return

    name = message.text.strip()
    if not name or len(name) > 100:
        await message.answer("Mahsulot nomini to‘g‘ri kiriting (1–100 belgi).")
        return

    await state.update_data(name=name)
    await state.set_state(AddProduct.quantity)
    await message.answer(
        "📦 Mahsulot miqdorini kiriting:\n\nMasalan:\n5 kg\n2 litr\n10 dona"
    )


@dp.message(AddProduct.quantity)
async def get_product_quantity(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, miqdorni matn ko‘rinishida yuboring.")
        return

    quantity = message.text.strip()
    if not quantity or len(quantity) > 50:
        await message.answer("Miqdorni to‘g‘ri kiriting (1–50 belgi).")
        return

    data = await state.get_data()
    add_product(message.from_user.id, data["name"], quantity)
    await state.clear()
    await message.answer(
        f"✅ Mahsulot muvaffaqiyatli saqlandi!\n\n"
        f"📦 {data['name']} — {quantity}",
        reply_markup=main_menu(),
    )


# =====================================================
# 7. XARID JARAYONI
# =====================================================

async def ask_next_product(message: Message, user_id: int, after_id: int = 0):
    with get_connection() as conn:
        product = conn.execute("""
            SELECT id, name, quantity
            FROM products
            WHERE user_id = ? AND status = 'pending' AND id > ?
            ORDER BY id
            LIMIT 1
        """, (user_id, after_id)).fetchone()

    if product is None:
        pending = get_pending_products(user_id)
        if pending:
            await message.answer(
                "🎉 Ro‘yxatdagi mahsulotlar ko‘rib chiqildi!\n\n"
                "Ba'zi mahsulotlar hali olinmagan. Ular xarid qilinmagan deb saqlandi.",
                reply_markup=main_menu(),
            )
        else:
            await message.answer(
                "🎉 Barcha mahsulotlar xarid qilindi! Ajoyib!",
                reply_markup=main_menu(),
            )
        return

    product_id, name, quantity = product
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Ha, oldim", callback_data=f"buy:{product_id}")],
        [InlineKeyboardButton(text="❌ Yo‘q, olmadim", callback_data=f"next:{product_id}")],
    ])
    await message.answer(
        f"🛒 {name} — {quantity}. Xarid qildingizmi?",
        reply_markup=keyboard,
    )


@dp.message(F.text == "🛒 Xaridni boshlash")
async def shopping_start(message: Message):
    user_id = message.from_user.id
    if not get_pending_products(user_id):
        await message.answer(
            "📭 Xarid qilinmagan mahsulotlar yo‘q. Avval mahsulot qo‘shing!",
            reply_markup=main_menu(),
        )
        return
    await message.answer("🚀 Xarid jarayoni boshlandi!")
    await ask_next_product(message, user_id)


@dp.callback_query(F.data.startswith("buy:"))
async def bought_callback(callback: CallbackQuery):
    product_id = int(callback.data.split(":", 1)[1])
    user_id = callback.from_user.id

    with get_connection() as conn:
        product = conn.execute("""
            SELECT name, quantity FROM products
            WHERE id = ? AND user_id = ? AND status = 'pending'
        """, (product_id, user_id)).fetchone()

    if not product:
        await callback.answer("Bu mahsulot allaqachon ko‘rib chiqilgan.", show_alert=True)
        return

    mark_bought(product_id, user_id)
    await callback.answer("Xarid saqlandi!")
    await callback.message.edit_text(
        f"✅ {product[0]} — {product[1]} muvaffaqiyatli xarid qilindi!"
    )
    await ask_next_product(callback.message, user_id, product_id)


@dp.callback_query(F.data.startswith("next:"))
async def not_bought_callback(callback: CallbackQuery):
    product_id = int(callback.data.split(":", 1)[1])
    user_id = callback.from_user.id

    with get_connection() as conn:
        product = conn.execute("""
            SELECT name, quantity FROM products
            WHERE id = ? AND user_id = ? AND status = 'pending'
        """, (product_id, user_id)).fetchone()

    if not product:
        await callback.answer("Bu mahsulot allaqachon ko‘rib chiqilgan.", show_alert=True)
        return

    await callback.answer("Xarid qilinmagan deb saqlandi.")
    await callback.message.edit_text(
        f"❌ {product[0]} — {product[1]} hali olinmadi. Keyinroq yana eslatamiz."
    )
    await ask_next_product(callback.message, user_id, product_id)


# =====================================================
# 8. MAHSULOTLAR RO‘YXATI
# =====================================================

@dp.message(F.text == "📋 Mahsulotlar ro‘yxati")
async def product_list(message: Message):
    products = get_products(message.from_user.id)
    if not products:
        await message.answer("📭 Hozircha mahsulotlar mavjud emas.")
        return

    text = "📋 <b>MAHSULOTLAR RO‘YXATI</b>\n\n"
    for _, name, quantity, status in products:
        mark = "✅" if status == "bought" else "⏳"
        text += f"{mark} {name} — {quantity}\n"
    await message.answer(text, parse_mode="HTML")


# =====================================================
# 9. HISOBOT
# =====================================================

@dp.message(F.text == "📊 Hisobot")
async def report(message: Message):
    products = get_products(message.from_user.id)
    total = len(products)
    bought = sum(1 for product in products if product[3] == "bought")
    pending = total - bought
    await message.answer(
        "📊 <b>UY-RO‘ZG‘OR HISOBOTI</b>\n\n"
        f"📦 Jami mahsulotlar: {total} ta\n"
        f"✅ Xarid qilingan: {bought} ta\n"
        f"⏳ Xarid qilinmagan: {pending} ta\n\n"
        "HomeKeeper Bot xizmatda!",
        parse_mode="HTML",
    )


# =====================================================
# 10. MAHSULOTNI O‘CHIRISH
# =====================================================

@dp.message(F.text == "🗑 Mahsulotni o‘chirish")
async def delete_menu(message: Message):
    products = get_products(message.from_user.id)
    if not products:
        await message.answer("O‘chirish uchun mahsulot yo‘q.")
        return

    buttons = []
    for product_id, name, quantity, _ in products:
        buttons.append([
            InlineKeyboardButton(
                text=f"🗑 {name} — {quantity}",
                callback_data=f"del:{product_id}",
            )
        ])

    await message.answer(
        "Qaysi mahsulotni o‘chirmoqchisiz?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@dp.callback_query(F.data.startswith("del:"))
async def delete_callback(callback: CallbackQuery):
    product_id = int(callback.data.split(":", 1)[1])
    delete_product(product_id, callback.from_user.id)
    await callback.answer("Mahsulot o‘chirildi!")
    await callback.message.edit_text("🗑 Mahsulot muvaffaqiyatli o‘chirildi.")


# =====================================================
# 11. KUNLIK ESLATMA (TOSHKENT VAQTI)
# =====================================================

async def reminder_loop():
    last_checked_minute = None

    while True:
        now = datetime.now(TIMEZONE)
        current_minute = now.strftime("%Y-%m-%d %H:%M")

        if now.hour >= REMINDER_HOUR and current_minute != last_checked_minute:
            last_checked_minute = current_minute
            today = now.strftime("%Y-%m-%d")

            for user_id in get_users_with_pending():
                if reminder_sent(user_id, today):
                    continue

                products = get_pending_products(user_id)
                if not products:
                    continue

                reminder_text = "🔔 <b>UY-RO‘ZG‘OR ESLATMASI</b>\n\n"
                for _, name, quantity in products:
                    reminder_text += f"⏳ {name} — {quantity}\n"
                reminder_text += "\nUshbu mahsulotlarni xarid qilishni unutmang!"

                try:
                    await bot.send_message(user_id, reminder_text, parse_mode="HTML")
                    save_reminder_date(user_id, today)
                except Exception:
                    logger.exception("Eslatma yuborilmadi. user_id=%s", user_id)

        await asyncio.sleep(20)


# =====================================================
# 12. RENDER WEB SERVICE (WEBHOOK)
# =====================================================

WEBHOOK_PATH = "/telegram-webhook"
WEBHOOK_SECRET = secrets.token_urlsafe(32)


async def health_check(request: web.Request):
    return web.Response(text="HomeKeeper Bot ishlayapti!")


async def on_startup(bot: Bot):
    init_db()
    hostname = os.getenv("RENDER_EXTERNAL_HOSTNAME")
    if not hostname:
        raise RuntimeError("RENDER_EXTERNAL_HOSTNAME topilmadi. Render Web Service muhitida ishga tushiring.")

    webhook_url = f"https://{hostname}{WEBHOOK_PATH}"
    await bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
    )
    dp.workflow_data["reminder_task"] = asyncio.create_task(reminder_loop())
    logger.info("HomeKeeper Bot webhook bilan ishga tushdi: %s", webhook_url)


async def on_shutdown(bot: Bot):
    task = dp.workflow_data.get("reminder_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    await bot.delete_webhook()
    await bot.session.close()


async def main():
    app = web.Application()
    app.router.add_get("/", health_check)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=WEBHOOK_SECRET,
    ).register(app, path=WEBHOOK_PATH)

    setup_application(app, dp, bot=bot)

    port = int(os.getenv("PORT", "10000"))
    web.run_app(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
