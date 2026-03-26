import asyncio
import logging
import os
from datetime import datetime, timedelta
from collections import defaultdict

from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import ChatMemberUpdated, ChatPermissions, BotCommand
from aiogram.enums import ChatType

# --- Конфигурация ---
BOT_TOKEN = os.environ.get('BOT_TOKEN', "8387931402:AAF6j-tpSMfi5pgE6zXhd7ZXZ5r1t6ANZew")
RAID_TIMEOUT = 10
RAID_JOINS_LIMIT = 3
SPAM_LIMIT = 5
SPAM_WINDOW = 60
MUTE_DURATION = 300

# Хранилища
user_join_tracker = defaultdict(list)
raid_tracker = defaultdict(list)
spam_tracker = defaultdict(lambda: defaultdict(list))
admin_cache = defaultdict(set)  # Кэш администраторов

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# --- Функция для получения списка администраторов ---
async def get_admins(chat_id: int) -> set:
    """Получает список ID администраторов чата"""
    try:
        admins = await bot.get_chat_administrators(chat_id)
        admin_ids = {admin.user.id for admin in admins}
        # Обновляем кэш
        admin_cache[chat_id] = admin_ids
        return admin_ids
    except Exception as e:
        logging.error(f"Ошибка получения списка админов: {e}")
        return admin_cache.get(chat_id, set())


# --- Простая проверка админа через кэш ---
async def is_admin_simple(chat_id: int, user_id: int) -> bool:
    """Простая проверка, является ли пользователь администратором"""
    # Если пользователь - сам бот, считаем админом для проверок
    if user_id == bot.id:
        return True
    
    admins = await get_admins(chat_id)
    return user_id in admins


# --- Защита от рейда ---
@dp.chat_member()
async def anti_raid_handler(event: ChatMemberUpdated):
    """Автоматическая защита от рейда"""
    # Проверяем, что это новый участник
    if event.new_chat_member.status == "member" and event.old_chat_member.status in ["left", "kicked"]:
        chat_id = event.chat.id
        user = event.new_chat_member.user
        current_time = datetime.now()
        
        # Проверяем, не админ ли это
        if await is_admin_simple(chat_id, user.id):
            logging.info(f"Администратор {user.id} зашел в чат, игнорируем")
            return
        
        # Сохраняем время входа
        user_join_tracker[chat_id].append((user.id, current_time))
        
        # Очищаем старые записи
        hour_ago = current_time - timedelta(hours=1)
        user_join_tracker[chat_id] = [(uid, ts) for uid, ts in user_join_tracker[chat_id] if ts > hour_ago]
        
        # Проверка на рейд
        raid_tracker[chat_id].append((user.id, current_time))
        threshold = current_time - timedelta(seconds=RAID_TIMEOUT)
        raid_tracker[chat_id] = [(uid, ts) for uid, ts in raid_tracker[chat_id] if ts > threshold]
        
        if len(raid_tracker[chat_id]) >= RAID_JOINS_LIMIT:
            logging.warning(f"Рейд в чате {chat_id}! {len(raid_tracker[chat_id])} входов")
            
            banned_count = 0
            for uid, _ in raid_tracker[chat_id]:
                try:
                    await bot.ban_chat_member(chat_id, uid)
                    await bot.unban_chat_member(chat_id, uid)
                    banned_count += 1
                    logging.info(f"Забанен {uid} при рейде")
                except Exception as e:
                    logging.error(f"Не удалось забанить {uid}: {e}")
            
            try:
                await bot.send_message(
                    chat_id,
                    f"🛡️ **Raid Killer**\nЗаблокировано участников: {banned_count}",
                    parse_mode="Markdown"
                )
            except:
                pass
            
            raid_tracker[chat_id].clear()


# --- Антиспам ---
@dp.message(lambda message: (message.sticker or message.animation) and message.chat.type != ChatType.PRIVATE)
async def anti_spam_media(message: types.Message):
    """Антиспам на GIF и стикеры"""
    user_id = message.from_user.id
    chat_id = message.chat.id
    current_time = datetime.now()
    
    # Пропускаем админов
    if await is_admin_simple(chat_id, user_id):
        return
    
    timestamps = spam_tracker[chat_id][user_id]
    
    # Очищаем старые
    threshold = current_time - timedelta(seconds=SPAM_WINDOW)
    spam_tracker[chat_id][user_id] = [ts for ts in timestamps if ts > threshold]
    
    # Добавляем текущее
    spam_tracker[chat_id][user_id].append(current_time)
    
    # Проверяем лимит
    if len(spam_tracker[chat_id][user_id]) >= SPAM_LIMIT:
        try:
            until_date = datetime.now() + timedelta(seconds=MUTE_DURATION)
            permissions = ChatPermissions(can_send_messages=False)
            await bot.restrict_chat_member(chat_id, user_id, permissions, until_date=until_date)
            
            await message.reply(
                f"🚫 {message.from_user.first_name} получил мут на 5 минут за спам"
            )
            
            spam_tracker[chat_id][user_id] = []
            logging.info(f"Мут {user_id} за спам")
        except Exception as e:
            logging.error(f"Ошибка мута: {e}")


# --- Команда /cleanup ---
@dp.message(Command("cleanup"))
async def cleanup_new_members(message: types.Message):
    """Чистка новеньких"""
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    # Проверяем, что в группе
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("❌ Команда работает только в группах")
        return
    
    # Проверяем админа
    if not await is_admin_simple(chat_id, user_id):
        await message.reply("❌ Только для администраторов")
        return
    
    # Проверяем аргументы
    args = message.text.split()
    if len(args) != 2:
        await message.reply("Использование: /cleanup 5-60\nПример: /cleanup 15")
        return
    
    try:
        minutes = int(args[1])
        if minutes < 5 or minutes > 60:
            await message.reply("Период от 5 до 60 минут")
            return
    except:
        await message.reply("Введите число минут")
        return
    
    # Проверяем права бота
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        if bot_member.status not in ["creator", "administrator"]:
            await message.reply("❌ Бот не администратор!")
            return
    except Exception as e:
        await message.reply(f"❌ Ошибка: {e}")
        return
    
    status_msg = await message.reply(f"🧹 Чистка за {minutes} минут...")
    
    cutoff_time = datetime.now() - timedelta(minutes=minutes)
    removed = 0
    
    # Получаем новичков из трекера
    if chat_id in user_join_tracker:
        for uid, join_time in user_join_tracker[chat_id]:
            if join_time >= cutoff_time:
                # Проверяем, не админ ли
                if not await is_admin_simple(chat_id, uid):
                    try:
                        await bot.ban_chat_member(chat_id, uid)
                        await bot.unban_chat_member(chat_id, uid)
                        removed += 1
                    except Exception as e:
                        logging.error(f"Не удалось удалить {uid}: {e}")
    
    await status_msg.edit_text(f"✅ Удалено новичков: {removed}")


# --- Команда /recent ---
@dp.message(Command("recent"))
async def show_recent(message: types.Message):
    """Показывает последних зашедших"""
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("❌ Команда работает только в группах")
        return
    
    if not await is_admin_simple(chat_id, user_id):
        await message.reply("❌ Только для администраторов")
        return
    
    if chat_id not in user_join_tracker or not user_join_tracker[chat_id]:
        await message.reply("📊 Нет данных о входах")
        return
    
    recent = user_join_tracker[chat_id][-10:]
    text = "📊 **Последние входы:**\n\n"
    
    for uid, ts in reversed(recent):
        try:
            user = await bot.get_chat(uid)
            name = user.first_name if hasattr(user, 'first_name') else f"User {uid}"
            time_str = ts.strftime("%H:%M:%S")
            text += f"• {name} — {time_str}\n"
        except:
            text += f"• {uid} — {ts.strftime('%H:%M:%S')}\n"
    
    await message.reply(text, parse_mode="Markdown")


# --- Команда /status ---
@dp.message(Command("status"))
async def show_status(message: types.Message):
    """Показывает статус"""
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("🤖 Бот работает!\nДобавьте в группу и дайте права администратора")
        return
    
    chat_id = message.chat.id
    
    # Проверяем статус бота
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        bot_status = bot_member.status
    except Exception as e:
        await message.reply(f"❌ Ошибка: {e}")
        return
    
    # Проверяем, админ ли пользователь
    is_user_admin = await is_admin_simple(chat_id, message.from_user.id)
    
    status_text = f"🛡️ **Raid Killer**\n\n"
    status_text += f"📊 **Статус бота:** {bot_status}\n"
    status_text += f"👥 **Ваш статус:** {'Администратор' if is_user_admin else 'Участник'}\n\n"
    
    if bot_status in ["creator", "administrator"]:
        status_text += "✅ **Защита активна:**\n"
        status_text += "• Анти-рейд: 3/10 сек\n"
        status_text += "• Анти-спам: 5/60 сек\n\n"
        status_text += f"📈 **Статистика:**\n"
        status_text += f"• Отслежено входов: {len(user_join_tracker.get(chat_id, []))}\n"
        status_text += f"• Администраторов в кэше: {len(admin_cache.get(chat_id, set()))}\n\n"
        status_text += "🔧 **Команды:**\n"
        status_text += "• /help — справка\n"
        status_text += "• /cleanup [мин] — чистка\n"
        status_text += "• /recent — последние входы"
    else:
        status_text += "❌ **Бот не администратор!**\n"
        status_text += "Выдайте права администратора для работы защиты"
    
    await message.reply(status_text, parse_mode="Markdown")


# --- Команда /start и /help ---
@dp.message(Command("start", "help"))
async def send_help(message: types.Message):
    """Справка"""
    help_text = (
        "🛡️ **Raid Killer Bot**\n\n"
        "**Возможности:**\n"
        "• Анти-рейд: 3+ входа за 10 сек → бан\n"
        "• Анти-спам: 5 GIF/стикеров за 60 сек → мут 5 мин\n"
        "• Ручная чистка: /cleanup [5-60]\n"
        "• Просмотр входов: /recent\n\n"
        "**Для админов:**\n"
        "/cleanup 15 - удалить новичков за 15 мин\n"
        "/recent - показать последние входы\n"
        "/status - статус защиты\n\n"
        "**Требования:**\n"
        "Бот должен быть администратором с правами:\n"
        "• Бан участников\n"
        "• Ограничение участников"
    )
    
    if message.chat.type != ChatType.PRIVATE:
        await message.reply("📩 Инструкция в личных сообщениях")
    
    await message.answer(help_text, parse_mode="Markdown")


# --- Обновление кэша админов ---
async def update_admin_cache():
    """Фоновое обновление кэша админов"""
    while True:
        try:
            # Получаем все чаты, где есть бот
            # Это упрощенная версия, можно расширить
            pass
        except:
            pass
        await asyncio.sleep(300)  # Обновляем каждые 5 минут


# --- Установка команд ---
async def set_commands():
    commands = [
        BotCommand(command="start", description="Информация о боте"),
        BotCommand(command="help", description="Помощь и команды"),
        BotCommand(command="status", description="Статус защиты"),
        BotCommand(command="cleanup", description="Чистка новичков (админ)"),
        BotCommand(command="recent", description="Последние входы (админ)"),
    ]
    await bot.set_my_commands(commands)


# --- Запуск ---
async def main():
    await set_commands()
    
    logging.info("🚀 Raid Killer запущен")
    bot_info = await bot.get_me()
    logging.info(f"🤖 {bot_info.full_name} (@{bot_info.username})")
    
    # Запускаем фоновую задачу обновления кэша
    asyncio.create_task(update_admin_cache())
    
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())