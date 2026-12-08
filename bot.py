"""Family menu Telegram bot. Python 3.10+, standard library only."""
import argparse
import contextlib
import generation_jobs
from datetime import date, datetime, timedelta, timezone
import json
import mimetypes
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
MOSCOW = timezone(timedelta(hours=3), "Europe/Moscow")
def load_env(path):
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, sep, val = line.partition("=")
                if sep:
                    os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

def ai_label():
    return 'OpenAI' if os.getenv('AI_PROVIDER','anthropic')=='openai' else 'Claude'

def expiry_setting():
    return 'openai_key_expires_on' if os.getenv('AI_PROVIDER','anthropic')=='openai' else 'key_expires_on'

def split_text(text, limit=3500):
    chunks = []
    while text:
        units, cut = 0, 0
        for char in text:
            size = len(char.encode("utf-16-le")) // 2
            if units + size > limit:
                break
            units += size
            cut += 1
        if not cut:
            raise ValueError("Text limit is too small.")
        if cut < len(text):
            for separator in ("\n\n", "\n", " "):
                boundary = text.rfind(separator, 0, cut)
                if boundary >= cut // 2:
                    cut = boundary + len(separator)
                    break
        chunks.append(text[:cut])
        text = text[cut:]
    return chunks

class APIError(Exception):
    def __init__(self, code=0, uncertain=False):
        self.code, self.uncertain = code, uncertain
        super().__init__(f"Telegram request failed (code {code or 'network'}).")

class API:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot" + token + "/"

    def call(self, method, data=None, upload=None):
        data = data or {}
        if upload:
            field, path = upload
            boundary = "meal-" + secrets.token_hex(12)
            parts = []
            for key, value in data.items():
                if isinstance(value, (dict, list, bool)):
                    value = json.dumps(value, ensure_ascii=False)
                parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n").encode())
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"asset{path.suffix}\"\r\nContent-Type: {mime}\r\n\r\n").encode())
            parts.extend([path.read_bytes(), f"\r\n--{boundary}--\r\n".encode()])
            body, content_type = b"".join(parts), f"multipart/form-data; boundary={boundary}"
        else:
            body = json.dumps(data, ensure_ascii=False).encode()
            content_type = "application/json"
        request = urllib.request.Request(self.base + method, body, {"Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            raise APIError(exc.code, uncertain=exc.code >= 500) from None
        except (OSError, ValueError):
            raise APIError(uncertain=True) from None
        if not result.get("ok"):
            raise APIError(result.get("error_code", 0))
        return result["result"]

class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, status TEXT, detail TEXT)")
        self.db.commit()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))
        self.db.commit()

    def delivery(self, key):
        row = self.db.execute("SELECT status FROM deliveries WHERE id=?", (key,)).fetchone()
        return row[0] if row else None

    def mark(self, key, status, detail=""):
        self.db.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?)", (key, status, detail))
        self.db.commit()

@contextlib.contextmanager
def single_instance(path):
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError("Another bot process is using this state directory.") from None
    try:
        yield
    finally:
        handle.close()

def safe_asset(content_dir, relative):
    if not isinstance(relative, str) or not relative:
        raise ValueError("Missing asset path.")
    candidate = (content_dir / relative).resolve()
    if not candidate.is_relative_to(content_dir.resolve()) or not candidate.is_file():
        raise ValueError("Missing asset or path outside content directory.")
    return candidate

def load_pack(content_dir):
    pack = json.loads((content_dir / "current.json").read_text(encoding="utf-8"))
    for field in ("id", "title", "menu", "shopping", "recipes", "document"):
        if not pack.get(field):
            raise ValueError("Incomplete content: " + field)
    if type(pack.get("demo")) is not bool or type(pack.get("approved")) is not bool:
        raise ValueError("Content needs explicit demo and approved flags.")
    if not pack["demo"]:
        date = datetime.strptime(pack["week_start"], "%Y-%m-%d").date()
        if date.weekday() != 0:
            raise ValueError("week_start must be a Monday.")
    safe_asset(content_dir, pack["document"])
    ids = set()
    for recipe in pack["recipes"]:
        rid = recipe.get("id", "")
        if not rid.isalnum() or len(rid) > 24 or rid in ids:
            raise ValueError("Invalid recipe ID.")
        ids.add(rid)
        if not recipe.get("title") or not recipe.get("text"):
            raise ValueError("Recipe is empty.")
        safe_asset(content_dir, recipe["image"])
        if recipe.get("pdf"):
            safe_asset(content_dir, recipe["pdf"])
    return pack

def next_monday(now):
    return (now.date() + timedelta(days=(7 - now.weekday()) % 7 or 7)).isoformat()

def schedule_due(now, hour, minute):
    # Send Friday after configured time; allow recovery until Sunday evening.
    return now.weekday() >= 4 and (now.weekday() != 4 or (now.hour, now.minute) >= (hour, minute))

class Bot:
    def __init__(self, api, store, content_dir, pairing_code, hour=18, minute=0):
        self.api, self.store, self.content_dir = api, store, content_dir
        self.pairing_code, self.hour, self.minute = pairing_code, hour, minute
        self.last_click = {}

    def send(self, chat, text, keyboard=None):
        chunks = split_text(text)
        for i, chunk in enumerate(chunks):
            args = {"chat_id": chat, "text": chunk}
            if keyboard and i == len(chunks) - 1:
                args["reply_markup"] = {"inline_keyboard": keyboard}
            self.api.call("sendMessage", args)
            if len(chunks) > 1:
                time.sleep(1.1)

    def help(self, chat):
        self.send(chat, (
            "КАК ПОЛЬЗОВАТЬСЯ БОТОМ\n\n"
            "1. /menu — открыть главное меню и кнопки.\n"
            "2. «Покупки» — общий список продуктов.\n"
            "3. «Рецепты» — выбрать блюдо, увидеть картинку и подробное приготовление.\n"
            "4. «PDF рецептов» — выбрать отдельный рецепт для телефона.\n\n"
            "Можно также написать /recipes, /shopping или /document.\n"
            "/status — проверить состояние расписания.\n"
            "/help — снова открыть эту инструкцию.\n\n"
            "Для владельца: /test повторно отправляет тестовый комплект — меню, покупки и рецепты.\n\n"
            "СЕЙЧАС ИДЁТ ПРОВЕРКА ПЕРВОЙ ВЕРСИИ\n"
            "ИИ составляет 3 основных блюда в сумме примерно на три дня и отдельные завтраки владельцу и ребёнку. Дни готовки не назначаются.\n"
            "Новый комплект приходит по пятницам в 12:00 Москвы. /status показывает, включена ли отправка.\n"
            "Для владельца: /generate — новый комплект сейчас; /schedule_off — остановить пятничную отправку; /schedule_on — включить.\n"
            "Генерация занимает несколько минут. При ошибке прежние рецепты сохраняются.\n\n"
            "Обычную переписку с Анной бот не обрабатывает. Кнопки доступны вам обоим; ответы появляются в общей группе.\n\n"
            "КАК ПРОВЕРИТЬ\n"
            "Откройте один рецепт, прочитайте ингредиенты и шаги, откройте PDF блюда. Отметьте, что неудобно на телефоне и чего не хватает для готовки. Обратную связь пока присылайте в чат Codex."
        ))

    def menu(self, chat, pack=None):
        pack = pack or load_pack(self.content_dir)
        keyboard = [
            [{"text": "🛒 Покупки", "callback_data": "shopping"}, {"text": "🍽 Рецепты", "callback_data": "recipes"}],
            [{"text": "📱 PDF рецептов", "callback_data": "document"}],
            [{"text": "❓ Как пользоваться", "callback_data": "help"}],
        ]
        self.send(chat, ("ТЕСТОВЫЙ КОМПЛЕКТ\n" if pack["demo"] else "") + pack["title"] + "\n\n" + pack["menu"], keyboard)

    def recipe(self, chat, recipe, mode="sections"):
        keyboard = [[{"text": "🧾 Ингредиенты", "callback_data": "ingredients:" + recipe["id"]},
                     {"text": "👩‍🍳 Шаги", "callback_data": "steps:" + recipe["id"]}],
                    [{"text": "Весь рецепт текстом", "callback_data": "full:" + recipe["id"]},
                     {"text": "📄 Word", "callback_data": "document"}]]
        if recipe.get("pdf"):
            keyboard[1][1] = {"text": "📱 PDF для телефона", "callback_data": "pdf:" + recipe["id"]}
        caption = recipe["title"] + "\n\n" + "\n".join(recipe["text"].splitlines()[1:3])
        caption = split_text(caption, 800)[0] + "\n\n" + recipe.get("image_note", "Иллюстрация блюда, созданная ИИ.")
        self.api.call("sendPhoto", {"chat_id": chat, "caption": caption,
                      "reply_markup": {"inline_keyboard": keyboard}},
                      ("photo", safe_asset(self.content_dir, recipe["image"])))
        if mode == "full":
            time.sleep(1.1)
            self.send(chat, recipe["text"])

    def recipe_pdf(self, chat, recipe):
        self.api.call("sendDocument", {"chat_id": chat, "caption": recipe["title"] + "\nПолный рецепт для телефона: продукты, вода и каждый шаг на отдельной странице."}, ("document", safe_asset(self.content_dir, recipe["pdf"])))

    def document(self, chat, pack):
        if all(r.get("pdf") for r in pack["recipes"]):
            self.send(chat, "Выберите PDF для телефона:", [[{"text": r["title"], "callback_data": "pdf:" + r["id"]}] for r in pack["recipes"]])
            return
        self.api.call("sendDocument", {"chat_id": chat, "caption": "Подробные рецепты в Word"}, ("document", safe_asset(self.content_dir, pack["document"])))

    def publish(self, pack, prefix):
        chat = self.store.get("chat_id")
        tasks = [
            ("menu", lambda: self.menu(chat, pack)),
            ("shopping", lambda: self.send(chat, "🛒 Покупки\n\n" + pack["shopping"])),
            ("document", lambda: self.document(chat, pack)),
        ]
        for part, action in tasks:
            key = prefix + ":" + part
            status = self.store.delivery(key)
            if status == "sent":
                continue
            if status in ("sending", "uncertain"):
                raise RuntimeError("Delivery needs manual review: " + part)
            self.store.mark(key, "sending")
            try:
                action()
            except APIError as exc:
                # Timeout might mean Telegram accepted the message; do not blindly resend.
                self.store.mark(key, "uncertain" if exc.uncertain else "failed", str(exc.code))
                raise
            self.store.mark(key, "sent")
            time.sleep(1.1)

    def image_task(self, chat, pack):
        rid = pack['id']
        if not all(c.isalnum() or c in '-_' for c in rid):
            raise ValueError('Unsafe pack id')
        titles = '\n'.join(str(i) + '. ' + r['title'] for i, r in enumerate(pack['recipes'], 1))
        task = (
            'Скопируй сообщение целиком в новый чат Codex. После просмотра картинок напиши там: ОК, подтверждаю.\n\n$menu-images\n\n'
            'Используй собственные инструкции проекта и настройки окружения. '
            'Работай с подборкой ' + rid + '.\n'
            'На сервере ' + os.getenv('DEPLOY_SSH_TARGET','demo@example.invalid') + ' работай только в ' + os.getenv('DEPLOY_PROJECT_DIR','/srv/demo-content-bot') + '. '
            'Исходные рецепты: content/packs/' + rid + '/source.json; описание комплекта: content/packs/' + rid + '/pack.json. '
            'Скачай эти исходники в локальную папку проекта, не полагайся на старую копию current.json.\n\n'
            'Сгенерируй встроенным инструментом изображений Codex по одной реалистичной иллюстрации готового блюда для каждого рецепта. '
            'Не используй платный Image API. Состав, нарезка, гарнир и способ приготовления должны совпадать с рецептом. '
            'Без текста на картинке, посторонних ингредиентов и декоративной зелени, которой нет в рецепте. '
            'Сохрани изображения в проекте по ID рецепта, покажи мне результат. Рецепты и граммовки не меняй.\n\n'
            'Блюда:\n' + titles + '\n\n'
            'После моего сообщения «ОК, подтверждаю»: '
            'собери отдельный PDF каждого блюда с выбранной картинкой, сохрани весь текст, проверь страницы и полноту текста. '
            'Загрузи файлы в папку ЭТОЙ подборки на сервере, обнови image/pdf/image_note в pack.json. '
            'current.json обновляй атомарно только если его id всё ещё равен ' + rid + '. '
            'Отметь images_ready=true только после проверки всех картинок и PDF. '
            'Не запускай генерацию меню, не меняй расписание и не отправляй комплект в группу раньше пятницы. '
            'Ключи и парольные фразы не выводи. Сообщи результат загрузки и проверки.'
        )
        self.send(chat, task)

    def check_key_expiry(self, now):
        expiry = self.store.get(expiry_setting())
        chat = self.store.get("owner_private_chat_id")
        if not expiry or not chat or now.hour < 10:
            return
        remaining = (date.fromisoformat(expiry) - now.date()).days
        stage = "expired" if remaining <= 0 else ("1" if remaining <= 1 else ("3" if remaining <= 3 else ("7" if remaining <= 7 else None)))
        if stage is None:
            return
        key = "key-reminder:" + ai_label() + ":" + expiry + ":" + stage
        if self.store.delivery(key) is not None:
            return
        self.store.mark(key, "sending")
        text = ("Срок ключа " + ai_label() + " истёк или заканчивается сегодня." if remaining <= 0 else "До окончания ключа " + ai_label() + " осталось дней: " + str(remaining) + ".")
        text += "\nПроверьте срок в кабинете " + ai_label() + " и при необходимости замените ключ в .env бота. Сам ключ в Telegram не отправляйте. После замены нужен перезапуск бота; меню и история сохранятся. Новую дату укажите командой /key_expiry ГГГГ-ММ-ДД."
        try:
            self.send(chat, text)
            self.store.mark(key, "sent")
        except APIError:
            self.store.mark(key, "uncertain")
            raise

    def check_generation(self, now):
        job = generation_jobs.read()
        if not job or job.get("notified"):
            return
        if job["status"] == "running":
            return
        if job["status"] == "failed":
            job["notified"] = True
            generation_jobs.write(job)
            reasons={
                "insufficient_balance": "На аккаунте Claude API недостаточно средств. Пополните баланс у поставщика ключа или замените ключ на рабочий с балансом. Затем отправьте /generate в личке боту.",
                "authentication": "Claude API отклонил ключ. Проверьте или замените ключ на сервере, затем отправьте /generate в личке боту.",
                "permission": "Claude API отказал в доступе. Проверьте права ключа и доступ к модели.",
                "rate_limit": "Claude API временно ограничил частоту запросов. Повторите /generate в личке позже.",
                "service_unavailable": "Сервис Claude API временно недоступен. Повторите /generate в личке позже.",
                "request_rejected": "Claude API отклонил запрос. Требуется проверка настроек генератора.",
            }
            reason=reasons.get(job.get("error_code"))
            if reason:
                label={"openai":"OpenAI","anthropic":"Claude"}.get(job.get("provider"),ai_label())
                reason=reason.replace("Claude API",label+" API")
            if reason is None:
                reason=("Рецепты не прошли автоматическую проверку. Отправьте /generate в личке для повторной подготовки." if job.get("error")=="ValueError" else "Не удалось подготовить меню. Требуется проверка причины сбоя.")
            self.store.set("schedule_note", reason+" Прежнее меню сохранено; нового задания на картинки пока нет.")
            private_chat = self.store.get("owner_private_chat_id")
            if private_chat:
                self.send(private_chat, self.store.get("schedule_note"))
            return
        if job.get("scheduled") and job.get("cycle") != next_monday(now):
            job["notified"] = True
            generation_jobs.write(job)
            return
        if job.get("scheduled"):
            self.store.set("schedule_note", "Подборка готова. Задание на картинки — в личке; отправка меню в пятницу по расписанию.")
        if job.get("scheduled") and self.store.get("owner_private_chat_id"):
            task_key = "image-task:" + job["id"]
            if self.store.delivery(task_key) is None:
                self.store.mark(task_key, "sending")
                self.image_task(self.store.get("owner_private_chat_id"), load_pack(self.content_dir))
                self.store.mark(task_key, "sent")
        if job.get("scheduled") and (not self.store.get("schedule_enabled") or not schedule_due(now, self.hour, self.minute)):
            return
        pack = load_pack(self.content_dir)
        if pack["id"] != job.get("pack_id"):
            job["notified"] = True
            generation_jobs.write(job)
            return
        # Mark before outbound calls; uncertain delivery is never replayed silently.
        job["notified"] = True
        generation_jobs.write(job)
        try:
            self.publish(pack, "generation:" + job["id"])
            self.store.set("generated_cycle_sent", job["cycle"])
            self.store.set("schedule_note", "Новый комплект составлен ИИ и отправлен. Готовьте в удобное время.")
        except (APIError, RuntimeError):
            self.store.set("schedule_enabled", False)
            self.store.set("schedule_note", "Ошибка доставки. Расписание остановлено до проверки.")
            raise

    def tick(self, now):
        self.check_key_expiry(now)
        if os.getenv("AI_ENABLED") == "1" and self.store.get("chat_id"):
            self.check_generation(now)
            if not self.store.get("schedule_enabled", False):
                return
            cycle = next_monday(now)
            prepare = now.weekday() >= 2 and (now.weekday() != 2 or now.hour * 60 + now.minute >= 12 * 60)
            if prepare and self.store.get("generation_attempt_cycle") != cycle and self.store.get("generated_cycle_sent") != cycle:
                job = generation_jobs.read()
                if not job or job["status"] != "running":
                    if generation_jobs.start(cycle, scheduled=True):
                        self.store.set("generation_attempt_cycle", cycle)
            return

        if not self.store.get("schedule_enabled", False) or not self.store.get("chat_id"):
            return
        if not schedule_due(now, self.hour, self.minute):
            return
        pack = load_pack(self.content_dir)
        if pack["demo"] or not pack["approved"] or pack.get("week_start") != next_monday(now):
            self.store.set("schedule_note", "Ожидается готовый комплект на следующую неделю. Старое меню повторно не отправляется.")
            return
        try:
            self.publish(pack, "week:" + pack["week_start"])
            self.store.set("schedule_note", "Комплект отправлен: " + pack["week_start"])
        except (APIError, RuntimeError):
            self.store.set("schedule_enabled", False)
            self.store.set("schedule_note", "Ошибка отправки. Расписание остановлено до проверки журнала, чтобы не отправлять дубли.")
            raise

    def handle(self, update):
        callback = update.get("callback_query")
        if callback:
            msg = callback.get("message", {})
            chat = msg.get("chat", {}).get("id")
            if chat != self.store.get("chat_id"):
                self.api.call("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "Эта группа не подключена."})
                return
            uid = callback["from"]["id"]
            if time.monotonic() - self.last_click.get(uid, -10) < 2:
                self.api.call("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "Подождите пару секунд."})
                return
            self.last_click[uid] = time.monotonic()
            self.api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
            data = callback.get("data", "")
            if data == "help":
                self.help(chat)
                return
            pack = load_pack(self.content_dir)
            if data == "shopping":
                self.send(chat, "🛒 Покупки\n\n" + pack["shopping"])
            elif data == "document":
                self.document(chat, pack)
            elif data == "recipes":
                self.send(chat, "Выберите блюдо:", [[{"text": r["title"], "callback_data": "recipe:" + r["id"]}] for r in pack["recipes"]])
            elif ":" in data:
                action, rid = data.split(":", 1)
                recipe = next((r for r in pack["recipes"] if r["id"] == rid), None)
                if recipe:
                    if action == "recipe":
                        self.recipe(chat, recipe, pack.get("recipe_view", "full"))
                    elif action == "pdf" and recipe.get("pdf"):
                        self.recipe_pdf(chat, recipe)
                    elif action == "full":
                        self.send(chat, recipe["text"])
                    elif action in ("ingredients", "steps"):
                        before, marker, after = recipe["text"].partition("Пошаговое приготовление")
                        section = before if action == "ingredients" else recipe["title"] + "\n\n" + marker + after
                        self.send(chat, section.strip() if marker else recipe["text"])
            return

        msg = update.get("message", {})
        chat = msg.get("chat", {})
        cid, uid = chat.get("id"), msg.get("from", {}).get("id")
        text = msg.get("text", "")
        if msg.get("migrate_to_chat_id") and cid == self.store.get("chat_id"):
            self.store.set("chat_id", msg["migrate_to_chat_id"])
            return
        if chat.get("type") == "private" and text.strip().lower() in ("старт", "запустить", "start"):
            text = "/start"
        if not text.startswith("/"):
            return
        command, _, arg = text.partition(" ")
        base, _, mention = command.partition("@")
        if mention and mention.lower() != self.store.get("bot_username", "").lower():
            return
        if base == "/connect":
            if chat.get("type") not in ("group", "supergroup") or self.store.get("chat_id"):
                return
            if not self.pairing_code or not secrets.compare_digest(arg.strip(), self.pairing_code):
                return
            # Only a group administrator holding the local setup code can bind the group.
            admins = self.api.call("getChatAdministrators", {"chat_id": cid})
            if not any(a["user"]["id"] == uid for a in admins):
                return
            self.store.set("chat_id", cid)
            self.store.set("owner_id", uid)
            self.send(cid, "Группа подключена. Здесь будут меню для владельца, пользователя и ребёнка.\n/menu — открыть меню\n/test — проверить полный комплект\n/status — состояние\nРасписание пока выключено.")
            return
        if chat.get("type") == "private":
            if uid != self.store.get("owner_id") or cid != uid:
                if base in ("/start", "/help"):
                    self.send(cid, "Личные уведомления доступны только владельцу семейного бота. Меню и рецепты открывайте в подключённой группе.")
                return
            if base in ("/start", "/help"):
                self.store.set("owner_private_chat_id", cid)
                self.send(cid, "Личный чат подключён. Напоминания о ключе и технические уведомления будут приходить сюда. Меню и рецепты останутся в семейной группе.\n\n/status — состояние бота\n/key_expiry ГГГГ-ММ-ДД — обновить срок ключа\n\nПо средам с 12:00 Москвы бот готовит подборку и присылает сюда задание на картинки. /image_task — получить задание для текущей подборки. В пятницу в 12:00 меню придёт в группу. Если картинки не подготовлены, останутся графические обложки.")
                return
            if cid != self.store.get("owner_private_chat_id"):
                return
            if base not in ("/status", "/key_expiry", "/schedule_on", "/schedule_off", "/image_task", "/generate"):
                self.send(cid, "Здесь доступны /generate, /image_task, /status, /key_expiry, /schedule_on и /schedule_off. Рецепты и меню — в семейной группе.")
                return
        elif cid != self.store.get("chat_id"):
            return
        if base in ("/menu", "/start"):
            self.menu(cid)
        elif base == "/help":
            self.help(cid)
        elif base == "/recipes":
            pack = load_pack(self.content_dir)
            self.send(cid, "Выберите блюдо:", [[{"text": r["title"], "callback_data": "recipe:" + r["id"]}] for r in pack["recipes"]])
        elif base == "/shopping":
            self.send(cid, "🛒 Покупки\n\n" + load_pack(self.content_dir)["shopping"])
        elif base == "/document":
            self.document(cid, load_pack(self.content_dir))
        elif base == "/status":
            self.send(cid, "Группа подключена.\nРасписание: " + ("включено" if self.store.get("schedule_enabled") else "выключено")
                      + f"\nПятница {self.hour:02d}:{self.minute:02d}, Москва.\n"
                      + self.store.get("schedule_note", "Работает тестовый комплект.")
                      + ("\nКлюч действует до: " + self.store.get(expiry_setting()) if self.store.get(expiry_setting()) else "\nДата окончания ключа пока не указана.")
                      + ("\nИИ: " + ai_label() + ". /generate — новый комплект." if os.getenv("AI_ENABLED") == "1" else ""))
        elif uid == self.store.get("owner_id"):
            if base == "/image_task":
                private_chat = self.store.get("owner_private_chat_id")
                if private_chat:
                    self.image_task(private_chat, load_pack(self.content_dir))
            elif base == "/key_expiry":
                try:
                    expiry = date.fromisoformat(arg.strip()).isoformat()
                    self.store.set(expiry_setting(), expiry)
                    self.send(cid, "Дата окончания ключа: " + expiry + ". Напомню за 7, 3 и 1 день. Сам ключ в чат не присылайте.")
                except ValueError:
                    self.send(cid, "Укажите дату так: /key_expiry 2026-12-13. Это только пример; нужна дата окончания текущего API-ключа, если она задана.")
            elif base == "/generate":
                if os.getenv("AI_ENABLED") != "1":
                    self.send(cid, "Генератор пока не подключён.")
                elif generation_jobs.start(next_monday(datetime.now(MOSCOW)), scheduled=chat.get("type") == "private"):
                    self.send(cid, "Готовлю подборку к пятнице. После проверки пришлю сюда задание на картинки; меню придёт в группу по расписанию." if chat.get("type") == "private" else "Составляю новый комплект: три основных блюда примерно на три дня и завтраки. Проверю рецепты, соберу PDF и пришлю в группу.")
                else:
                    self.send(cid, "Генерация уже выполняется или запуск был менее пяти минут назад. Подождите завершения.")
            elif base == "/test":
                self.publish(load_pack(self.content_dir), "test:" + str(update["update_id"]))
            elif base == "/schedule_on":
                self.store.set("schedule_enabled", True)
                self.send(cid, "Расписание включено. По пятницам в 12:00 Москвы придёт новый комплект после автоматических проверок. Дни готовки выбираете сами.")
            elif base == "/schedule_off":
                self.store.set("schedule_enabled", False)
                self.send(cid, "Расписание выключено.")

def main():
    load_env(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Validate local content without Telegram calls.")
    args = parser.parse_args()
    content = Path(os.getenv("CONTENT_DIR", str(ROOT / "content"))).resolve()
    pack = load_pack(content)
    if args.check:
        print(f"Content OK; recipes={len(pack['recipes'])}; demo={pack['demo']}. No messages sent.")
        return
    token = os.getenv("BOT_TOKEN", "")
    code = os.getenv("PAIRING_CODE", "")
    if ":" not in token or len(code) < 12:
        raise RuntimeError("Run setup.py first: BOT_TOKEN and PAIRING_CODE are required.")
    hour, minute = map(int, os.getenv("SEND_TIME", "18:00").split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("SEND_TIME must be HH:MM.")
    state = Path(os.getenv("STATE_DIR", str(ROOT / "state"))).resolve()
    state.mkdir(parents=True, exist_ok=True)
    with single_instance(state / "bot.lock"):
        store = Store(state / "bot.sqlite3")
        api = API(token)
        me = api.call("getMe")
        if api.call("getWebhookInfo").get("url"):
            raise RuntimeError("An existing webhook is configured. Resolve it before starting this polling bot.")
        store.set("bot_username", me["username"])
        bot = Bot(api, store, content, code, hour, minute)
        print("Bot ready: @" + me["username"], flush=True)
        while True:
            try:
                bot.tick(datetime.now(MOSCOW))
                updates = api.call("getUpdates", {"offset": store.get("offset", 0), "timeout": 25, "allowed_updates": ["message", "callback_query"]})
                for update in updates:
                    # Don't replay a button/command after an uncertain outbound result.
                    try:
                        bot.handle(update)
                    except (APIError, ValueError, OSError, RuntimeError) as exc:
                        store.set("last_error", type(exc).__name__)
                        print("Update failed: " + type(exc).__name__, flush=True)
                    finally:
                        store.set("offset", update["update_id"] + 1)
            except APIError as exc:
                print("Telegram unavailable; code=" + str(exc.code), flush=True)
                if exc.code in (401, 409):
                    return 1
                time.sleep(10)
            except (ValueError, OSError, RuntimeError) as exc:
                print("Local check failed: " + type(exc).__name__, flush=True)
                time.sleep(10)

if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Never print raw urllib errors (they can contain the token URL).
        print("Startup stopped: " + type(exc).__name__ + ". Check configuration and content.", file=sys.stderr)
        sys.exit(1)
