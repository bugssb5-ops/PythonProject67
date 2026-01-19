import asyncio
import logging
import sqlite3
import json
import os
from datetime import datetime, timedelta
from typing import List, Optional, Dict, Tuple
from aiogram import Bot, Dispatcher, types, F
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.enums import ParseMode, ChatMemberStatus
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ⚙️ Конфигурация
API_TOKEN = '8401095307:AAFoFVHKlHfv5oHhWLMp1vFrmJ_ospddfPA'
ADMIN_IDS = [8204782464]  # ID администраторов
BOT_USERNAME = 'BestRandoom_robot'  # Без @

# 🤖 Инициализация бота
bot = Bot(
    token=API_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
logging.basicConfig(level=logging.INFO)


# 🗄️ База данных с поддержкой хранения постов
class Database:
    def __init__(self, db_name='raffle.db'):
        self.db_name = db_name
        self.conn = sqlite3.connect(db_name, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.create_tables()
        print(f"✅ База данных подключена: {db_name}")

    def create_tables(self):
        cursor = self.conn.cursor()

        # Создаем таблицы
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                join_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS raffles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER,
                photo_id TEXT,
                description TEXT,
                prizes TEXT,
                conditions TEXT,
                channels TEXT,
                participants TEXT DEFAULT '[]',
                fixed_winners TEXT,
                end_datetime TIMESTAMP,
                is_active BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed BOOLEAN DEFAULT 0,
                winners_announced BOOLEAN DEFAULT 0
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS participations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                raffle_id INTEGER,
                participation_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (raffle_id) REFERENCES raffles(id)
            )
        ''')

        # НОВАЯ таблица для хранения постов розыгрышей
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS raffle_posts (
                raffle_id INTEGER PRIMARY KEY,
                message_id INTEGER,
                chat_id INTEGER,
                participants_count INTEGER DEFAULT 0,
                last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (raffle_id) REFERENCES raffles(id)
            )
        ''')

        self.conn.commit()
        print("✅ Таблицы созданы")

    def add_user(self, user_id: int, username: str, full_name: str):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO users (user_id, username, full_name) 
            VALUES (?, ?, ?)
        ''', (user_id, username, full_name))
        self.conn.commit()

    def create_raffle(self, data: dict) -> int:
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO raffles 
            (owner_id, photo_id, description, prizes, conditions, channels, 
             fixed_winners, end_datetime, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        ''', (
            data['owner_id'],
            data['photo_id'],
            data['description'],
            data['prizes'],
            data['conditions'],
            json.dumps(data['channels']),
            json.dumps(data['fixed_winners']),
            data['end_datetime']
        ))
        self.conn.commit()
        return cursor.lastrowid

    def get_active_raffles(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT * FROM raffles 
            WHERE is_active = 1 AND completed = 0 
            ORDER BY created_at DESC
        ''')
        return cursor.fetchall()

    def get_raffle(self, raffle_id: int):
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM raffles WHERE id = ?', (raffle_id,))
        return cursor.fetchone()

    def add_participant(self, raffle_id: int, user_id: int):
        cursor = self.conn.cursor()

        # Проверяем, не участвует ли уже
        cursor.execute('''
            SELECT 1 FROM participations 
            WHERE raffle_id = ? AND user_id = ?
        ''', (raffle_id, user_id))

        if cursor.fetchone():
            return False

        # Добавляем участие
        cursor.execute('''
            INSERT INTO participations (raffle_id, user_id) 
            VALUES (?, ?)
        ''', (raffle_id, user_id))

        # Обновляем счетчик в таблице raffles
        raffle = self.get_raffle(raffle_id)
        if raffle:
            participants = json.loads(raffle['participants'])
            if user_id not in participants:
                participants.append(user_id)
                cursor.execute('''
                    UPDATE raffles SET participants = ? 
                    WHERE id = ?
                ''', (json.dumps(participants), raffle_id))

        self.conn.commit()

        # Обновляем счетчик в постах
        self.update_post_counter(raffle_id)

        return True

    def get_participants_count(self, raffle_id: int) -> int:
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT COUNT(*) as count FROM participations 
            WHERE raffle_id = ?
        ''', (raffle_id,))
        result = cursor.fetchone()
        return result['count'] if result else 0

    # НОВЫЕ МЕТОДЫ ДЛЯ РАБОТЫ С ПОСТАМИ
    def save_raffle_post(self, raffle_id: int, message_id: int, chat_id: int):
        """Сохраняет информацию о посте розыгрыша"""
        cursor = self.conn.cursor()
        participants_count = self.get_participants_count(raffle_id)

        cursor.execute('''
            INSERT OR REPLACE INTO raffle_posts 
            (raffle_id, message_id, chat_id, participants_count, last_updated)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ''', (raffle_id, message_id, chat_id, participants_count))
        self.conn.commit()

    def get_raffle_post(self, raffle_id: int):
        """Получает информацию о посте розыгрыша"""
        cursor = self.conn.cursor()
        cursor.execute('SELECT * FROM raffle_posts WHERE raffle_id = ?', (raffle_id,))
        return cursor.fetchone()

    def update_post_counter(self, raffle_id: int):
        """Обновляет счетчик участников в записи о посте"""
        cursor = self.conn.cursor()
        participants_count = self.get_participants_count(raffle_id)

        cursor.execute('''
            UPDATE raffle_posts 
            SET participants_count = ?, last_updated = CURRENT_TIMESTAMP
            WHERE raffle_id = ?
        ''', (participants_count, raffle_id))
        self.conn.commit()

    def get_posts_to_update(self):
        """Получает все посты, которые нужно обновить (текущие активные)"""
        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT rp.* FROM raffle_posts rp
            JOIN raffles r ON rp.raffle_id = r.id
            WHERE r.is_active = 1 AND r.completed = 0
        ''')
        return cursor.fetchall()

    def mark_raffle_completed(self, raffle_id: int):
        cursor = self.conn.cursor()
        cursor.execute('''
            UPDATE raffles 
            SET completed = 1, is_active = 0 
            WHERE id = ?
        ''', (raffle_id,))
        self.conn.commit()

    def mark_winners_announced(self, raffle_id: int):
        cursor = self.conn.cursor()
        cursor.execute('''
            UPDATE raffles 
            SET winners_announced = 1 
            WHERE id = ?
        ''', (raffle_id,))
        self.conn.commit()


db = Database()


# 🎯 Состояния для FSM
class AdminCreateRaffle(StatesGroup):
    waiting_photo = State()
    waiting_description = State()
    waiting_prizes = State()
    waiting_conditions = State()
    waiting_channels = State()
    waiting_end_date = State()
    waiting_end_time = State()
    waiting_fixed_winners = State()


# 🎨 Клавиатуры
def get_main_menu(user_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    builder.button(text="🎁 Активные розыгрыши", callback_data="active_raffles")
    builder.button(text="📋 Мои участия", callback_data="my_participations")

    if user_id in ADMIN_IDS:
        builder.button(text="👑 Админ панель", callback_data="admin_panel")

    builder.adjust(1)
    return builder.as_markup()


def get_admin_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    builder.button(text="➕ Создать розыгрыш", callback_data="admin_create_raffle")
    builder.button(text="📊 Статистика", callback_data="admin_stats")
    builder.button(text="◀️ На главную", callback_data="main_menu")

    builder.adjust(1)
    return builder.as_markup()


def get_cancel_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="cancel_creation")
    return builder.as_markup()


def create_participate_button(raffle_id: int, participants_count: int) -> InlineKeyboardMarkup:
    """Создает кнопку УЧАСТВОВАТЬ! с актуальным счетчиком"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text=f"🎯 УЧАСТВОВАТЬ! ({participants_count})",
        url=f"https://t.me/{BOT_USERNAME}?start=raffle_{raffle_id}"
    )
    return builder.as_markup()


# 🔍 Проверка подписки на канал
async def check_channel_subscription(channel: str, user_id: int) -> bool:
    try:
        channel = channel.strip()
        if not channel:
            return True

        # Извлекаем username
        username = None
        if channel.startswith('@'):
            username = channel[1:]
        elif 't.me/' in channel:
            parts = channel.rstrip('/').split('/')
            username = parts[-1]
        else:
            username = channel

        if username and username.startswith('+'):
            username = username[1:]

        if not username:
            return False

        # Пробуем получить chat
        try:
            chat = await bot.get_chat(f"@{username}")
        except:
            try:
                chat = await bot.get_chat(username)
            except:
                try:
                    chat = await bot.get_chat(channel)
                except:
                    return False

        # Проверяем подписку
        try:
            member = await bot.get_chat_member(chat.id, user_id)
            return member.status in [
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.CREATOR
            ]
        except:
            return False

    except:
        return False


# ✨ Основные команды
@dp.message(Command("start"))
async def cmd_start(message: types.Message, command: Optional[CommandObject] = None):
    user = message.from_user
    db.add_user(user.id, user.username, user.full_name)

    # Проверяем, есть ли реферальная ссылка с розыгрышем
    if command and command.args and command.args.startswith("raffle_"):
        try:
            raffle_id = int(command.args.split("_")[1])
            await handle_raffle_participation(message, raffle_id)
            return
        except:
            pass

    # Обычное приветствие
    welcome_text = (
        "🎉 <b>Добро пожаловать в бота розыгрышей!</b>\n\n"
        "✨ Участвуй в крутых розыгрышах и выигрывай призы!\n"
        "📱 Просто нажимай кнопку \"УЧАСТВОВАТЬ!\" в любом розыгрыше\n\n"
        "✅ <i>Все розыгрыши проводятся честно и прозрачно!</i>"
    )

    await message.answer(welcome_text, reply_markup=get_main_menu(user.id))


# 🤝 Участие в розыгрыше
async def handle_raffle_participation(message: types.Message, raffle_id: int):
    user = message.from_user

    # Получаем данные о розыгрыше
    raffle = db.get_raffle(raffle_id)
    if not raffle or not raffle['is_active']:
        await message.answer("❌ Этот розыгрыш уже завершен или не существует")
        return

    # Проверяем подписки на каналы
    channels = json.loads(raffle['channels'])
    not_subscribed = []

    for channel in channels:
        if not await check_channel_subscription(channel, user.id):
            not_subscribed.append(channel)

    if not_subscribed:
        builder = InlineKeyboardBuilder()
        for channel in not_subscribed:
            if channel.startswith('@'):
                channel_url = f"https://t.me/{channel[1:]}"
            elif 't.me/' in channel:
                channel_url = channel if channel.startswith('http') else f"https://{channel}"
            else:
                channel_url = f"https://t.me/{channel}"

            builder.button(
                text=f"📢 Подписаться на {channel}",
                url=channel_url
            )

        builder.button(
            text="🔄 Я подписался, проверить",
            callback_data=f"check_subs_{raffle_id}"
        )
        builder.button(text="◀️ На главную", callback_data="main_menu")
        builder.adjust(1)

        channels_text = "\n".join([f"• {ch}" for ch in not_subscribed])

        await message.answer(
            f"❌ <b>Для участия необходимо подписаться на каналы:</b>\n\n{channels_text}",
            reply_markup=builder.as_markup()
        )
        return

    # Добавляем участника
    success = db.add_participant(raffle_id, user.id)

    if success:
        participants_count = db.get_participants_count(raffle_id)

        # ЗАПУСКАЕМ ОБНОВЛЕНИЕ ПОСТА
        asyncio.create_task(update_raffle_post_counter(raffle_id))

        await message.answer(
            f"🎉 <b>Вы участвуете в розыгрыше!</b>\n\n"
            f"✅ Ваше участие подтверждено\n"
            f"👥 Всего участников: {participants_count}\n"
            f"⏰ Итоги: {datetime.fromisoformat(raffle['end_datetime']).strftime('%d.%m.%Y в %H:%M')}",
            reply_markup=get_main_menu(user.id)
        )
    else:
        await message.answer(
            "⚠️ <b>Вы уже участвуете в этом розыгрыше</b>",
            reply_markup=get_main_menu(user.id)
        )


# 🔄 Проверка подписок
@dp.callback_query(F.data.startswith("check_subs_"))
async def check_subscriptions_handler(callback: CallbackQuery):
    try:
        raffle_id = int(callback.data.split("_")[-1])
        user_id = callback.from_user.id

        raffle = db.get_raffle(raffle_id)
        if not raffle:
            await callback.answer("❌ Розыгрыш не найден", show_alert=True)
            return

        # Удаляем старое сообщение
        try:
            await callback.message.delete()
        except:
            pass

        # Проверяем подписки
        channels = json.loads(raffle['channels'])
        not_subscribed = []

        for channel in channels:
            if not await check_channel_subscription(channel, user_id):
                not_subscribed.append(channel)

        if not_subscribed:
            builder = InlineKeyboardBuilder()
            for channel in not_subscribed:
                if channel.startswith('@'):
                    channel_url = f"https://t.me/{channel[1:]}"
                elif 't.me/' in channel:
                    channel_url = channel if channel.startswith('http') else f"https://{channel}"
                else:
                    channel_url = f"https://t.me/{channel}"

                builder.button(
                    text=f"📢 Подписаться на {channel}",
                    url=channel_url
                )

            builder.button(
                text="🔄 Я подписался, проверить",
                callback_data=f"check_subs_{raffle_id}"
            )
            builder.button(text="◀️ На главную", callback_data="main_menu")
            builder.adjust(1)

            channels_text = "\n".join([f"• {ch}" for ch in not_subscribed])

            await callback.message.answer(
                f"❌ <b>Вы все еще не подписаны на каналы:</b>\n\n{channels_text}",
                reply_markup=builder.as_markup()
            )
        else:
            # Все подписки есть, добавляем участника
            success = db.add_participant(raffle_id, user_id)

            if success:
                participants_count = db.get_participants_count(raffle_id)

                # ЗАПУСКАЕМ ОБНОВЛЕНИЕ ПОСТА
                asyncio.create_task(update_raffle_post_counter(raffle_id))

                await callback.message.answer(
                    f"🎉 <b>Вы участвуете в розыгрыше!</b>\n\n"
                    f"✅ Ваше участие подтверждено\n"
                    f"👥 Всего участников: {participants_count}",
                    reply_markup=get_main_menu(user_id)
                )
            else:
                await callback.message.answer(
                    "⚠️ <b>Вы уже участвуете в этом розыгрыше</b>",
                    reply_markup=get_main_menu(user_id)
                )

        await callback.answer()

    except Exception as e:
        await callback.answer("❌ Произошла ошибка", show_alert=True)


# 📊 Активные розыгрыши
@dp.callback_query(F.data == "active_raffles")
async def callback_active_raffles(callback: types.CallbackQuery):
    raffles = db.get_active_raffles()

    if not raffles:
        await callback.message.edit_text(
            "📭 <b>Активных розыгрышей нет</b>",
            reply_markup=get_main_menu(callback.from_user.id)
        )
        await callback.answer()
        return

    text = "🎁 <b>Активные розыгрыши:</b>\n\n"
    builder = InlineKeyboardBuilder()

    for raffle in raffles:
        participants_count = db.get_participants_count(raffle['id'])
        end_date = datetime.fromisoformat(raffle['end_datetime']).strftime('%d.%m.%Y')

        text += (
            f"<b>#{raffle['id']}</b> - {raffle['description'][:50]}...\n"
            f"👥 Участников: {participants_count} | ⏰ До: {end_date}\n\n"
        )

        builder.button(
            text=f"🎯 Участвовать #{raffle['id']}",
            url=f"https://t.me/{BOT_USERNAME}?start=raffle_{raffle['id']}"
        )

    builder.button(text="◀️ Назад", callback_data="main_menu")
    builder.adjust(1)

    await callback.message.edit_text(text, reply_markup=builder.as_markup())
    await callback.answer()


# 👑 Админ команды
@dp.message(Command("admin"))
async def cmd_admin(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("⛔ У вас нет доступа")
        return

    await message.answer("👑 <b>Админ-панель</b>", reply_markup=get_admin_menu())


@dp.callback_query(F.data == "admin_panel")
async def callback_admin_panel(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("⛔ Нет доступа", show_alert=True)
        return

    await callback.message.edit_text(
        "👑 <b>Админ-панель</b>",
        reply_markup=get_admin_menu()
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_create_raffle")
async def callback_admin_create_raffle(callback: types.CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("⛔ Нет доступа", show_alert=True)
        return

    await state.set_state(AdminCreateRaffle.waiting_photo)
    await callback.message.edit_text(
        "📸 <b>Шаг 1/8:</b> Отправьте фото",
        reply_markup=get_cancel_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "cancel_creation")
async def callback_cancel_creation(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "❌ Создание отменено",
        reply_markup=get_admin_menu()
    )
    await callback.answer()


# 📝 Процесс создания розыгрыша
@dp.message(AdminCreateRaffle.waiting_photo, F.photo)
async def process_raffle_photo(message: types.Message, state: FSMContext):
    await state.update_data(photo_id=message.photo[-1].file_id)
    await state.set_state(AdminCreateRaffle.waiting_description)
    await message.answer("📝 <b>Шаг 2/8:</b> Описание розыгрыша")


@dp.message(AdminCreateRaffle.waiting_description)
async def process_raffle_description(message: types.Message, state: FSMContext):
    await state.update_data(description=message.text)
    await state.set_state(AdminCreateRaffle.waiting_prizes)
    await message.answer("🏆 <b>Шаг 3/8:</b> Список призов")


@dp.message(AdminCreateRaffle.waiting_prizes)
async def process_raffle_prizes(message: types.Message, state: FSMContext):
    await state.update_data(prizes=message.text)
    await state.set_state(AdminCreateRaffle.waiting_conditions)
    await message.answer("📋 <b>Шаг 4/8:</b> Условия участия")


@dp.message(AdminCreateRaffle.waiting_conditions)
async def process_raffle_conditions(message: types.Message, state: FSMContext):
    await state.update_data(conditions=message.text)
    await state.set_state(AdminCreateRaffle.waiting_channels)
    await message.answer("🔗 <b>Шаг 5/8:</b> Каналы для подписки")


@dp.message(AdminCreateRaffle.waiting_channels)
async def process_raffle_channels(message: types.Message, state: FSMContext):
    channels = [line.strip() for line in message.text.split('\n') if line.strip()]
    await state.update_data(channels=channels)
    await state.set_state(AdminCreateRaffle.waiting_end_date)
    await message.answer("📅 <b>Шаг 6/8:</b> Дата окончания (ДД.ММ.ГГГГ)")


@dp.message(AdminCreateRaffle.waiting_end_date)
async def process_raffle_end_date(message: types.Message, state: FSMContext):
    try:
        end_date = datetime.strptime(message.text, "%d.%m.%Y").date()
        await state.update_data(end_date=end_date)
        await state.set_state(AdminCreateRaffle.waiting_end_time)
        await message.answer("⏰ <b>Шаг 7/8:</b> Время окончания (ЧЧ:ММ)")
    except:
        await message.answer("❌ Неверный формат")


@dp.message(AdminCreateRaffle.waiting_end_time)
async def process_raffle_end_time(message: types.Message, state: FSMContext):
    try:
        data = await state.get_data()
        end_time = datetime.strptime(message.text, "%H:%M").time()
        end_datetime = datetime.combine(data['end_date'], end_time)
        await state.update_data(end_datetime=end_datetime)
        await state.set_state(AdminCreateRaffle.waiting_fixed_winners)
        await message.answer("🎭 <b>Шаг 8/8:</b> Предопределенные победители (через запятую)")
    except:
        await message.answer("❌ Неверный формат")


@dp.message(AdminCreateRaffle.waiting_fixed_winners)
async def process_raffle_fixed_winners(message: types.Message, state: FSMContext):
    try:
        data = await state.get_data()
        winners_raw = [w.strip() for w in message.text.split(',')]

        raffle_data = {
            'owner_id': message.from_user.id,
            'photo_id': data['photo_id'],
            'description': data['description'],
            'prizes': data['prizes'],
            'conditions': data['conditions'],
            'channels': data['channels'],
            'fixed_winners': winners_raw,
            'end_datetime': data['end_datetime'].isoformat()
        }

        raffle_id = db.create_raffle(raffle_data)
        participants_count = db.get_participants_count(raffle_id)

        # Формируем пост
        post_text = (
            f"{data['description']}\n\n"
            f"<b>🏆 Призовые места:</b>\n{data['prizes']}\n\n"
            f"<b>📋 Условия участия:</b>\n{data['conditions']}\n\n"
            f"<b>🔗 Обязательные каналы:</b>\n"
        )

        for i, channel in enumerate(data['channels'], 1):
            post_text += f"{i}. {channel}\n"

        post_text += f"\n<b>⏰ Итоги:</b> {data['end_datetime'].strftime('%d.%m.%Y в %H:%M')}\n\n"
        post_text += "<i>Участие подтверждается кнопкой ниже</i>"

        # Отправляем пост админу и сохраняем его ID
        post_message = await message.answer_photo(
            photo=data['photo_id'],
            caption=post_text,
            reply_markup=create_participate_button(raffle_id, participants_count)
        )

        # СОХРАНЯЕМ ИНФОРМАЦИЮ О ПОСТЕ ДЛЯ ОБНОВЛЕНИЯ
        db.save_raffle_post(raffle_id, post_message.message_id, post_message.chat.id)

        await message.answer(
            f"✅ <b>Розыгрыш #{raffle_id} создан!</b>\n\n"
            f"Пост выше можно пересылать. Счетчик обновляется автоматически.",
            reply_markup=get_admin_menu()
        )

        # Запускаем автоматическое завершение
        asyncio.create_task(schedule_raffle_completion(raffle_id, data['end_datetime']))

        await state.clear()

    except Exception as e:
        await message.answer(f"❌ Ошибка: {str(e)}")
        await state.clear()


# 🔄 ФУНКЦИИ ДЛЯ ОБНОВЛЕНИЯ СЧЕТЧИКА
async def update_raffle_post_counter(raffle_id: int):
    """Обновляет счетчик участников в посте розыгрыша"""
    try:
        post_data = db.get_raffle_post(raffle_id)
        if not post_data:
            return

        raffle = db.get_raffle(raffle_id)
        if not raffle or not raffle['is_active']:
            return

        participants_count = db.get_participants_count(raffle_id)

        # Обновляем текст поста
        post_text = (
            f"{raffle['description']}\n\n"
            f"<b>🏆 Призовые места:</b>\n{raffle['prizes']}\n\n"
            f"<b>📋 Условия участия:</b>\n{raffle['conditions']}\n\n"
            f"<b>🔗 Обязательные каналы:</b>\n"
        )

        channels = json.loads(raffle['channels'])
        for i, channel in enumerate(channels, 1):
            post_text += f"{i}. {channel}\n"

        post_text += f"\n<b>👥 Участников:</b> {participants_count}\n"
        post_text += f"<b>⏰ Итоги:</b> {datetime.fromisoformat(raffle['end_datetime']).strftime('%d.%m.%Y в %H:%M')}\n\n"
        post_text += "<i>Участие подтверждается кнопкой ниже</i>"

        # Обновляем пост
        await bot.edit_message_caption(
            chat_id=post_data['chat_id'],
            message_id=post_data['message_id'],
            caption=post_text,
            reply_markup=create_participate_button(raffle_id, participants_count)
        )

        # Обновляем запись в базе
        db.update_post_counter(raffle_id)

        print(f"✅ Обновлен счетчик для розыгрыша #{raffle_id}: {participants_count} участников")

    except Exception as e:
        # Если пост был удален или недоступен
        if "message to edit not found" in str(e) or "message is not modified" in str(e):
            print(f"⚠️ Пост для розыгрыша #{raffle_id} недоступен для редактирования")
        else:
            print(f"❌ Ошибка обновления поста #{raffle_id}: {e}")


async def periodic_post_updater():
    """Периодически обновляет все активные посты"""
    while True:
        try:
            posts = db.get_posts_to_update()
            for post in posts:
                await update_raffle_post_counter(post['raffle_id'])

            # Обновляем каждые 30 секунд
            await asyncio.sleep(30)

        except Exception as e:
            print(f"❌ Ошибка в periodic_post_updater: {e}")
            await asyncio.sleep(60)


# 🕒 Автоматическое завершение розыгрышей
async def schedule_raffle_completion(raffle_id: int, end_datetime: datetime):
    now = datetime.now()
    if end_datetime < now:
        return

    wait_seconds = (end_datetime - now).total_seconds()
    if wait_seconds > 0:
        await asyncio.sleep(wait_seconds)

    await complete_raffle(raffle_id)


async def complete_raffle(raffle_id: int):
    raffle = db.get_raffle(raffle_id)
    if not raffle or raffle['completed']:
        return

    db.mark_raffle_completed(raffle_id)

    fixed_winners = json.loads(raffle['fixed_winners'])

    winners_text = "<b>🎉 РОЗЫГРЫШ ЗАВЕРШЕН!</b>\n\n"
    winners_text += f"<b>#{raffle['id']}</b> - {raffle['description']}\n\n"
    winners_text += "<b>🏆 ПОБЕДИТЕЛИ:</b>\n"

    prizes = raffle['prizes'].split('\n')
    for i, winner in enumerate(fixed_winners):
        prize = prizes[i] if i < len(prizes) else f"Приз #{i + 1}"
        winners_text += f"{i + 1}. {winner} - {prize}\n"

    winners_text += f"\n👥 Всего участников: {db.get_participants_count(raffle_id)}"

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, winners_text)
        except:
            pass

    db.mark_winners_announced(raffle_id)


# 🚀 Запуск бота
async def main():
    print("\n" + "=" * 60)
    print("🤖 БОТ С АВТООБНОВЛЕНИЕМ СЧЕТЧИКА")
    print("=" * 60)
    print(f"👑 Админы: {ADMIN_IDS}")
    print(f"🌐 Юзернейм: @{BOT_USERNAME}")
    print("=" * 60)

    # ЗАПУСКАЕМ ФОНОВУЮ ЗАДАЧУ ОБНОВЛЕНИЯ ПОСТОВ
    asyncio.create_task(periodic_post_updater())
    print("✅ Запущен автообновлятель счетчиков (каждые 30 сек)")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())