"""
Оконное меню для команд бота в беседе ВК.

Установка:  pip install playwright openpyxl
            playwright install chromium
Запуск:     python vk_moder.py   (в Windows можно через start.bat)
"""
import queue
import re
import threading
import time
import tkinter as tk
from datetime import date, timedelta
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

import openpyxl
from playwright.sync_api import sync_playwright

# ================= НАСТРОЙКИ =================
CHAT_URL = "https://vk.ru/im/convo/2000000091?entrypoint=list_all"
BOT_NAME = "SkyTime"                    # часть имени бота в беседе

# формат варнов: !warn yellow|red <ник> <причина>
WARN_FORMAT = "!{cmd} {color_word} {target} {reason}"
COLOR_WORDS = {"ж": "yellow", "к": "red"}
SEL_INPUT = ".ComposerInput__input"     # поле ввода сообщения
# =============================================

# (команда, название кнопки, поля, флаги)
# поля: T цель обязательна, t по желанию, E доп. обязательно, e по желанию
# флаги: s только чтение, c спросить подтверждение
MENU = {
    "Наказания": [
        ("warn:ж", "Жёлтый варн", "Te", "c"), ("warn:к", "Красный варн", "Te", "c"),
        ("unwarn:ж", "Снять жёлтый", "Te", "c"), ("unwarn:к", "Снять красный", "Te", "c"),
        ("mute", "Мут", "Te", ""), ("unmute", "Размут", "Te", ""),
        ("kick", "Кик", "Te", "c"), ("ban", "Бан", "Te", "c"),
        ("banip", "Бан по IP", "Te", "c"),
        ("unbanip", "Разбан по IP", "Te", "c"),
    ],
    "Проверка": [
        ("check", "Check", "t", ""), ("find", "Найти", "t", "s"),
        ("dupeip", "Твинки по IP", "Te", "s"), ("history", "История", "Te", "s"),
        ("staffhistory", "История модератора", "Te", "s"), ("online", "Онлайн", "", "s"),
    ],
    "Статистика": [
        ("stats", "Статистика", "t", "s"), ("stats-last-week", "За прошлую неделю", "t", "s"),
        ("stats-all-time", "За всё время", "t", "s"),
    ],
    "Персонал": [
        ("стажёр", "Стажёр", "T", "c"), ("млмодер", "Мл. модер", "T", "c"),
        ("модер", "Модер", "T", "c"), ("спецмодер", "Спец. модер", "T", "c"),
        ("понизить", "Понизить", "T", "c"),
        ("remove", "Снять", "T", "c"), ("clear-groups", "Очистить группы", "T", "c"),
    ],
    "Прочее": [
        ("balance", "Баланс", "", "s"),
        ("points", "Баллы", "", "s"),
    ],
}

tasks = queue.Queue()   # окно -> браузер
logs = queue.Queue()    # браузер -> окно
listening = threading.Event()   # включено ли слежение за просьбами
REQUEST = r"\bразбань(?:те)?\s+(?:(?:пожалуйста|плиз|пж|меня|игрока|ник)[\s,:]+)*((?=\w*[a-z_])\w{3,16})(?!\w)"   # ник: есть латиница или _


def short_error(error):
    """Убирает из ошибок Playwright длинный список аргументов Chromium и служебный шум."""
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    ignored = (
        "--", "-[pid=", "<launched>", "<gracefully", "<will force",
        "<process did", "call log:", "  - ",
    )
    useful = [
        line for line in lines
        if not line.startswith(ignored)
        and not re.fullmatch(r"\\[pid=\\d+\\].*", line)
    ]
    if useful:
        return useful[0][:300]
    return type(error).__name__


def in_chat(page):
    """Открыта ли в браузере именно беседа из CHAT_URL."""
    chat_id = re.search(r"\d{8,}", CHAT_URL).group()
    return re.search(rf"^https://(?:vk\.ru|vk\.com|web\.vk\.me)/im/convo/{chat_id}(?!\d)", page.url) is not None


def send_to_chat(page, message):
    """Единственное место, откуда что-либо отправляется в ВК сообщением."""
    box = page.locator(SEL_INPUT)
    if in_chat(page):
        box.fill(message)
    if not in_chat(page):   # проверка прямо перед Enter
        raise RuntimeError("Открыта не та беседа, ничего не отправляю.")
    box.press("Enter")


def new_text(page):
    """Текст всего, что появилось на странице после отправки команды."""
    return page.evaluate(
        """() => [...document.querySelectorAll('body *:not([data-seen])')]
            .filter(e => e.parentElement === document.body || e.parentElement.dataset.seen)
            .map(e => e.innerText || '').join('\\n')"""
    )


def extract_reply(text, command):
    """Ответ бота: всё после его имени, которое идёт ниже нашей команды."""
    text = text.replace("\xa0", " ")
    start = text.rfind(command.split()[0])
    if start < 0:
        return ""
    name = text.find(BOT_NAME, start)
    if name < 0:
        return ""
    lines = text[name:].split("\n")[1:]   # без строки с именем
    return "\n".join(
        line for line in lines
        if line.strip() and not re.fullmatch(r"\d{1,2}:\d{2}", line.strip())
    )


def ask_bot(page, command, timeout=20):
    if not in_chat(page):
        raise RuntimeError("Открыта не та беседа, команду не отправляю.")
    page.evaluate("() => document.querySelectorAll('body *').forEach(e => e.dataset.seen = '1')")
    send_to_chat(page, command)
    logs.put(f"> {command}")

    deadline = time.time() + timeout
    while time.time() < deadline:
        if extract_reply(new_text(page), command):
            page.wait_for_timeout(2000)   # вдруг ответ из нескольких сообщений
            reply = extract_reply(new_text(page), command)
            logs.put(reply)
            return reply
        page.wait_for_timeout(500)
    # Повторно не отправляем, чтобы не наказать дважды
    logs.put("Ответ не распознан. Новое на странице:\n" + (new_text(page)[-600:] or "(пусто)"))
    return ""


def heard_text(page):
    """Новое в чате с прошлого раза (поле ввода не считается)."""
    return page.evaluate(
        """() => {
            const text = [...document.querySelectorAll('body *:not([data-heard])')]
                .filter(e => e.parentElement === document.body || e.parentElement.dataset.heard)
                .filter(e => !e.closest('[contenteditable]'))
                .map(e => e.innerText || '').join('\\n');
            document.querySelectorAll('body *').forEach(e => e.dataset.heard = '1');
            return text;
        }"""
    )


def unban(page, nick):
    reply = ask_bot(page, f"!check {nick}")
    if nick.lower() not in reply.lower() or re.search("ошибка|не найден|нет прав", reply, re.I):
        logs.put("Не понял ответ по игроку, ничего не делаю.")
    elif re.search(r"(?<!не )забанен", reply, re.I):
        ask_bot(page, f"!unban {nick}")
    else:
        send_to_chat(page, f"{nick} не в бане")
        logs.put(f"Написал в беседу: {nick} не в бане")


# норма для снятия: (что считаем, сколько всего, из них банов)
NORMS = {
    "ж": {"стажёр": ("мут", 15, 0), "младший модератор": ("провер", 25, 20),
          "модератор": ("провер", 35, 25)},
    "к": {"младший модератор": ("провер", 45, 35), "модератор": ("провер", 60, 45)},
}


VK_NICKS = {}   # "id123" или короткий адрес -> ники из таблицы
NAMES = {}      # ник строчными -> как в таблице


def load_ranks():
    """Ник -> должности из таблицы, лежащей рядом со скриптом."""
    ranks = {}
    for path in Path(__file__).parent.glob("*Модерация*.xlsx"):
        if path.name.startswith("~$"):   # служебный файл открытого Excel
            continue
        for ws in openpyxl.load_workbook(path, data_only=True).worksheets:
            if ws.title != "Сотрудники" and not ws.title.startswith("Группа"):
                continue
            for row in ws.iter_rows(values_only=True):
                if len(row) > 1 and row[0] and row[1] and row[0] != "Ник":
                    nick = str(row[0]).strip()
                    NAMES[nick.lower()] = nick
                    vk = str((row[2] if len(row) > 2 else "") or "").strip().rstrip("/").split("/")[-1].lstrip("@").lower()
                    if re.fullmatch(r"[a-z0-9_.]+", vk):
                        VK_NICKS.setdefault(vk, set()).add(nick.lower())
                    ranks.setdefault(str(row[0]).strip().lower(), set()).add(
                        str(row[1]).strip().lower().replace("стажер", "стажёр"))
    return ranks


def find_requests(text, nicks):
    """Строки вида «сними ж Ник» -> (ник или None, цвет или None)."""
    found = []
    for line in text.lower().split("\n"):
        if line.startswith("!") or not re.search(r"\bсн(?:ять|ими|имите)\b", line):
            continue
        before = r"(?:сн(?:ять|ими|имите)(?:\s+(?:мне|пожалуйста|пж))?|варн\w*|пред\w*)\s+"
        colors = [c for c, word in (("ж", r"ж[её]лт"), ("к", r"красн"))
                  if re.search(rf"\b{word}|\b{before}{c}\b|\b{c}\s+(?:варн|пред)", line)]
        if not colors and not re.search(r"\bварн|\bпред(?:ы|а|упрежд\w*)?\b", line):
            continue
        words = [w.strip(".,!?:()«»") for w in line.split()]
        names = [w for w in words if w in nicks]
        found.append((names, colors[0] if len(colors) == 1 else None, line.strip()))
    return found


def author_of(page, line):
    """VK ID автора: последняя ссылка на профиль перед сообщением."""
    return page.evaluate(
        """line => {
            const all = [...document.querySelectorAll('body *')].filter(e =>
                !e.closest('[contenteditable]') && (e.innerText || '').toLowerCase().includes(line));
            const msg = all[all.length - 1];
            if (!msg) return '';
            const links = [...document.querySelectorAll('a[href]')].filter(a =>
                !msg.contains(a) && (a.compareDocumentPosition(msg) & 4) && a.innerText.trim()
                && !a.innerText.startsWith('@') && !a.matches('[mention_id], [class*=ention]'));
            const last = links.pop();
            return last ? new URL(last.href).pathname.slice(1).toLowerCase() : '';
        }""", line)


def resolve(vk, names, color):
    """Сверяет автора и ник. Возвращает (ник, None) или (None, причина отказа)."""
    own = VK_NICKS.get(vk, set())
    who = f"Просит vk.com/{vk or '?'}"
    if not own:
        return None, f"{who}: такого VK ID нет в таблице."
    if names and not (len(names) == 1 and names[0] in own):
        return None, f"{who} (в таблице {', '.join(own)}), а снять просят у {', '.join(names)}."
    if not names and len(own) > 1:
        return None, f"{who}: в таблице несколько ников ({', '.join(own)})."
    nick = names[0] if names else next(iter(own))
    return NAMES[nick], None


def number(reply, word):
    match = re.search(rf"(?<![а-яё]){word}[а-яё]*\s*[:\-—]?\s*(\d+)", reply, re.I)
    return int(match.group(1)) if match else None


def read_warns(reply):
    """{"к": сколько красных, "ж": сколько жёлтых} из строки «Предупреждения»."""
    found = {c: re.search(rf"{word}\s*:?\s*(\d+)\s*/", reply, re.I)
             for c, word in (("к", "красные"), ("ж", "ж[её]лтые"))}
    if not all(found.values()):
        return None
    return {c: int(m.group(1)) for c, m in found.items()}


def check_norm(page, nick, asked, ranks):
    """Возвращает (можно снять, пояснение, цвет, день статистики)."""
    rank = ranks.get(nick.lower(), set())
    if len(rank) != 1:
        return False, f"{nick}: должность в таблице не найдена или их несколько {sorted(rank)}.", None, None
    rank = next(iter(rank))
    reply = ask_bot(page, f"!stat {nick}")
    warns = read_warns(reply)
    have = {"провер": number(reply, "провер"), "мут": number(reply, "мут"), "бан": number(reply, "бан")}
    date = re.search(r"Статистика за (\d{2}\.\d{2}\.\d{4})", reply)
    if nick.lower() not in reply.lower() or warns is None or None in have.values() or not date:
        return False, f"{nick}: не смог прочитать статистику, посмотрите сами:\n{reply}", None, None
    colors = [c for c in ("к", "ж") if warns[c] and asked in (None, c)]   # сначала красный
    info = (f"{nick} ({rank}): проверок {have['провер']}, банов {have['бан']}, мутов {have['мут']}; "
            f"красных {warns['к']}, жёлтых {warns['ж']}")
    if not colors:
        return False, f"{info}. Такого варна у игрока нет.", None, None
    for color in colors:
        if rank in NORMS[color]:
            word, total, bans = NORMS[color][rank]
            if have[word] >= total and have["бан"] >= bans:
                return True, f"{info}. Норма на «{color}» выполнена.", color, date.group(1)
    return False, f"{info}. Нормы для снятия не хватает или она не предусмотрена.", None, None


REMOVED = Path(__file__).parent / "snyatye_varny.txt"   # журнал снятых варнов


def removed_today(nick, day):
    if not REMOVED.exists():
        return False
    return f"{day} {nick.lower()}" in REMOVED.read_text(encoding="utf-8").splitlines()


def remember_removed(nick, day):
    with REMOVED.open("a", encoding="utf-8") as file:
        file.write(f"{day} {nick.lower()}\n")


GROUPS = {
    "test": "https://vk.ru/im/convo/2000000099?entrypoint=list_all&rp=peer2000000099",
    "Отборочный этап": "https://vk.ru/im/convo/2000000080?entrypoint=list_all",
    "ДО": "https://vk.ru/im/convo/2000000081?entrypoint=list_all&rp=peer2000000081",
    "Команды": "https://vk.ru/im/convo/2000000088?entrypoint=list_all&rp=peer2000000088",
    "Общая": "https://vk.ru/im/convo/2000000082?entrypoint=list_all&rp=peer2000000082",
}


def get_profile_name(page):
    """Пытается получить имя профиля из разных вариантов разметки VK."""
    selectors = (
        '[class*="ProfileHeaderTitle"]',
        '[class*="OwnerName"]',
        'h1',
    )

    for selector in selectors:
        try:
            item = page.locator(selector).first
            item.wait_for(state="visible", timeout=2500)
            name = item.inner_text(timeout=2500).split("\n")[0].strip()
            if name and len(name) <= 100:
                return name
        except Exception:
            pass

    # Резервный вариант: метаданные страницы профиля.
    for selector, attribute in (
        ('meta[property="og:title"]', "content"),
        ("title", None),
    ):
        try:
            item = page.locator(selector).first
            value = item.get_attribute(attribute) if attribute else item.inner_text()
            if value:
                name = re.split(r"\s*[|—-]\s*(?:ВКонтакте|VK).*", value, maxsplit=1, flags=re.I)[0].strip()
                if name and name.lower() not in ("вконтакте", "vk"):
                    return name
        except Exception:
            pass

    raise RuntimeError("VK открыл профиль, но имя не удалось прочитать. Возможно, изменилась разметка страницы.")


def add_to_groups(context, vk, groups):
    """Добавляет человека в беседы, выполняя поиск в окне приглашения по VK ID."""
    page = context.new_page()
    page.set_default_timeout(10000)
    try:
        profile_url = f"https://vk.ru/{vk}"
        page.goto(profile_url, wait_until="domcontentloaded", timeout=10000)
        try:
            name = get_profile_name(page)
        except Exception as error:
            logs.put(f"{vk}: не удалось определить имя профиля. {short_error(error)}")
            return

        logs.put(f"{vk}: профиль открыт, имя «{name}». В окне приглашения ищу именно по VK ID.")
        for title, url in groups:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=10000)

                add = page.get_by_text("Добавить участников").first
                try:
                    add.wait_for(state="visible", timeout=10000)
                except Exception:
                    page.get_by_text(re.compile(r"\d+ участник")).first.click(timeout=10000)
                    add.wait_for(state="visible", timeout=10000)
                add.click(timeout=10000)

                dialog = page.get_by_role("dialog").last
                dialog.wait_for(state="visible", timeout=10000)
                search = dialog.locator(
                    'input[placeholder*="Введите имя"], '
                    'input[placeholder*="Поиск"], '
                    'input[aria-label*="Поиск"]'
                ).first
                search.wait_for(state="visible", timeout=10000)

                search.fill(vk)
                page.wait_for_timeout(8000)

                found = dialog.get_by_text(name, exact=True)
                try:
                    found.first.wait_for(state="visible", timeout=10000)
                except Exception:
                    logs.put(
                        f"{title}: VK не показал профиль «{name}» после поиска по ID «{vk}». "
                        "Не добавляю другого человека. Проверьте, поддерживает ли поиск ВК этот ID."
                    )
                    continue

                count = found.count()
                if count != 1:
                    logs.put(
                        f"{title}: после поиска по ID «{vk}» найдено совпадений имени "
                        f"«{name}»: {count}. Не добавляю, чтобы не выбрать другого человека."
                    )
                    continue

                found.click(timeout=10000)

                invite = dialog.get_by_role(
                    "button", name=re.compile(r"^(Пригласить|Добавить)(?:\s|$)", re.I)
                ).last
                invite.wait_for(state="visible", timeout=10000)
                invite.click(timeout=10000)
                page.wait_for_timeout(5000)
                logs.put(
                    f"{title}: нажал кнопку приглашения для «{name}» (VK ID: {vk}). "
                    "Проверьте, появился ли участник в беседе."
                )
            except Exception as error:
                logs.put(f"{title}: не получилось. {short_error(error)}")
    finally:
        page.close()


LINKS_JS = """() => [...document.querySelectorAll('a[href]')]
    .filter(a => a.innerText.trim() && !a.innerText.startsWith('@'))
    .map(a => [a.innerText.trim(), new URL(a.href).pathname.slice(1).toLowerCase()])"""

# результаты поиска: всё новое на странице, где есть искомое слово
RESULTS_JS = r"""word => {
    const re = new RegExp(word, 'i');
    const hit = e => !['SCRIPT', 'STYLE'].includes(e.tagName) && !e.dataset.old && re.test(e.innerText || '');
    const deep = [...document.querySelectorAll('body *')]
        .filter(e => hit(e) && ![...e.children].some(hit) && !e.closest('[contenteditable]'));
    return deep.map(found => {
        let text = found;   // подсветку слова поднимаем до всего сообщения
        while (['SPAN', 'MARK', 'B', 'EM', 'STRONG'].includes(text.tagName)) text = text.parentElement;
        let item = text;
        for (let i = 0; i < 5 && item.parentElement && !item.parentElement.dataset.old; i++) {
            if (deep.filter(d => item.parentElement.contains(d)).length > 1) break;
            item = item.parentElement;
        }
        const link = item.closest('a[href]') || item.querySelector('a[href]');
        return [item.innerText.trim().split('\n')[0], text.innerText.trim(),
                link ? new URL(link.href).pathname.slice(1).toLowerCase() : '', item.innerText];
    });
}"""

MARK_JS = "() => document.querySelectorAll('body *').forEach(e => e.dataset.old = '1')"


IM_URL = "https://vk.ru/im"   # поиск просьб идёт только на этой странице


def open_search(page):
    """Открывает vk.ru/im и возвращает поле поиска по сообщениям."""
    page.goto(IM_URL)
    if not re.match(r"https://vk\.ru/im(?![\w/])", page.url):
        raise RuntimeError("Не открылась страница vk.ru/im. Войдите в ВК и повторите.")
    # первым на странице идёт общий поиск ВК, поэтому берём последнее поле
    field = page.locator('input[placeholder*="оиск"]:visible').last
    try:
        field.wait_for(timeout=10000)
        page.wait_for_timeout(3000)   # ждём список диалогов
    except Exception:
        logs.put("Кликните в браузере в поле поиска сообщений, жду минуту.")
        field = page.locator("input:focus")
        field.wait_for(timeout=60000)
    return field


# беседы, сообщения из которых не показывать: номер и часть названия
SKIP_CHATS = {"2000000091": "[РУК] | Команды", "2000000081": "Доска объявлений",
              "2000000090": "Беседа руководителей КП"}


def from_skipped_chat(item, link):
    item = item.replace("\xa0", " ")
    return any(chat_id in link or (title and title in item) for chat_id, title in SKIP_CHATS.items())


KEEP_DAYS = 3   # сколько дней просьба остаётся в prosby.txt


def message_date(item, message):
    """Дата сообщения из строки результата поиска или None."""
    rest = item.replace(message, " ").lower()
    today = date.today()
    months = ("янв", "фев", "мар", "апр", "ма[йя]", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
    try:
        m = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})(?!\d)", rest)
        if m:
            year = int(m.group(3))
            return date(year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)))
        for number, month in enumerate(months, 1):
            m = re.search(rf"(?<!\d)(\d{{1,2}})\s+{month}[а-яё]*\.?(?:\s+(\d{{4}}))?", rest)
            if m:
                found = date(int(m.group(2) or today.year), number, int(m.group(1)))
                return found.replace(year=found.year - 1) if found > today else found
    except ValueError:
        return None
    if "позавчера" in rest:
        return today - timedelta(days=2)
    if "вчера" in rest:
        return today - timedelta(days=1)
    if "сегодня" in rest or re.search(r"(?<!\d)\d{1,2}:\d{2}(?!\d)", rest):
        return today
    return None


def refresh_requests(new_lines=()):
    """Обновляет prosby.txt: только просьбы, найденные за последние KEEP_DAYS дней."""
    folder = Path(__file__).parent
    history_file = folder / "prosby_istoriya.txt"   # чтобы удалённые не вернулись
    history = {}   # строка просьбы -> день, когда её нашли впервые
    if history_file.exists():
        for row in history_file.read_text(encoding="utf-8").splitlines():
            day, line = row.split("\t", 1)
            history[line] = day
    for line, day in new_lines:   # day: дата сообщения, если прочиталась
        history.setdefault(line.replace("\n", " ").replace("\t", " "), (day or date.today()).isoformat())
    history_file.write_text("".join(f"{d}\t{l}\n" for l, d in history.items()), encoding="utf-8")
    fresh = [l for l, d in history.items()
             if (date.today() - date.fromisoformat(d)).days < KEEP_DAYS and "нет в таблице" not in l]
    (folder / "prosby.txt").write_text("\n".join(fresh), encoding="utf-8")
    return fresh


def scan_requests(page, words=("варн", "отпуск")):
    """Ищет слова поиском по беседе. Ничего не отправляет."""
    logs.put("Ищу, не трогайте браузер...")
    page.goto(CHAT_URL)
    page.locator(SEL_INPUT).wait_for(timeout=15000)
    page.wait_for_timeout(3000)
    box = page.locator(SEL_INPUT).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] - 200
    page.mouse.move(x, y)
    profiles = {}   # имя в беседе -> VK ID
    for _ in range(12):
        profiles.update(dict(page.evaluate(LINKS_JS)))
        page.mouse.wheel(0, -1500)
        page.wait_for_timeout(700)

    report, hidden = [], 0
    for word in words:
        field = open_search(page)
        page.evaluate(MARK_JS)
        field.fill(word)
        page.wait_for_timeout(2000)
        page.evaluate(MARK_JS)   # людей с вкладки «Чаты» не учитываем
        tab = page.get_by_role("tab", name=re.compile("^Сообщения"))
        if not tab.count():
            tab = page.get_by_text("Сообщения", exact=True)
        tab.last.click(timeout=10000)
        page.wait_for_timeout(3000)
        found = {}
        page.mouse.move(x, y)
        for _ in range(4):
            for name, text, vk, item in page.evaluate(RESULTS_JS, word):
                if BOT_NAME not in name and not text.startswith("!") and not from_skipped_chat(item, vk):
                    found[(name, text, message_date(item, text))] = (
                        (vk if "/" not in vk else "") or profiles.get(name)
                        or next((v for n, v in profiles.items() if n in item), ""))
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(700)
        for (name, text, day), vk in found.items():
            nick = ", ".join(NAMES[n] for n in VK_NICKS.get(vk, []))
            if not nick:   # нет в таблице: не показываем
                hidden += 1
                continue
            shown = day.strftime("%d.%m.%Y") if day else "дата неизвестна"
            report.append((f"{shown} - {nick} - {vk or 'VK ID не определён'} - {text}", day))
    result = "\n".join(refresh_requests(report)) or "Свежих просьб нет."
    logs.put(f"Сохранено в prosby.txt\n{result}\nСкрыто (нет в таблице или VK ID не определён): {hidden}")


def browser_worker():
    try:
        refresh_requests()   # убрать просроченные при запуске
        ranks = load_ranks()
        logs.put(f"Ников в таблице: {len(ranks)}")
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context("vk_profile", headless=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(CHAT_URL)
            logs.put("Браузер открыт. Войдите в ВК и откройте беседу.")
            active, recent = False, {}
            last_ping = time.time()
            while True:
                try:
                    command = tasks.get(timeout=2)
                except queue.Empty:
                    command = ""
                if command is None:
                    break
                try:
                    if isinstance(command, tuple) and command[0] == "scan":
                        active = False   # старые сообщения не должны запустить действия
                        try:
                            scan_requests(page)
                        finally:
                            page.goto(CHAT_URL)
                    elif isinstance(command, tuple) and command[0] == "unban":
                        unban(page, command[1])
                    elif isinstance(command, tuple) and command[0] == "norm":
                        verdict = check_norm(page, command[1], command[2], ranks)
                        logs.put(("verdict", command[1], *verdict))
                    elif isinstance(command, tuple) and command[0] == "add":
                        add_to_groups(context, command[1], command[2])
                    elif isinstance(command, tuple):   # подтверждённое снятие
                        ask_bot(page, command[1])
                    elif command:
                        ask_bot(page, command)
                    if not listening.is_set() or not in_chat(page):
                        active = False
                    elif not active:
                        page.wait_for_timeout(3000)   # ждём загрузку истории
                        heard_text(page)   # старые сообщения пропускаем
                        active = True
                        logs.put("[слежение] старт: старые сообщения пропущены, жду новые.")
                    else:
                        if time.time() - last_ping > 30:
                            logs.put("[слежение] активно, жду сообщения...")
                            last_ping = time.time()
                        text = heard_text(page)
                        if text.strip():
                            logs.put(f"[слежение] проверено новых строк: {len(text.splitlines())}")
                        for names, color, line in find_requests(text, ranks):
                            vk = author_of(page, line)
                            if time.time() - recent.get((vk, line), 0) > 60:
                                recent[(vk, line)] = time.time()
                                nick, problem = resolve(vk, names, color)
                                logs.put(("alert", problem) if problem
                                         else ("warn_request", nick, color))
                        for line in text.split("\n"):
                            match = re.search(REQUEST, line, re.I)
                            if not match or line.startswith("!"):
                                continue
                            nick = match.group(1).rstrip(".")
                            if time.time() - recent.get(nick, 0) > 60:
                                recent[nick] = time.time()
                                vk = author_of(page, line.strip().lower())
                                own = ", ".join(VK_NICKS.get(vk, [])) or "нет в таблице"
                                logs.put(("request", nick, f"vk.com/{vk or '?'} ({own})"))
                except Exception as error:
                    logs.put(f"Сбой: {short_error(error)}")
                if command:
                    logs.put(None)   # включить кнопки
            context.close()
    except Exception as error:
        logs.put(f"Браузер не запустился или завершил работу: {short_error(error)}")


def main():
    root = tk.Tk()
    root.title("Модерация беседы")

    icon_path = Path(__file__).parent / "shield.ico"
    if icon_path.exists():
        try:
            root.iconbitmap(default=str(icon_path))
        except Exception:
            pass

    def hotkeys(event):
        """Ctrl+V/C/X/A при русской раскладке (tkinter сам их не понимает)."""
        action = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}.get(event.keycode)
        if action and event.keysym.lower() not in ("v", "c", "x", "a"):
            event.widget.event_generate(action)

    root.bind_all("<Control-KeyPress>", hotkeys)
    root.columnconfigure(1, weight=1)
    root.rowconfigure(3, weight=1)

    top = ttk.Notebook(root)
    top.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=8)
    add_tab, cmd_page = tk.Frame(top), tk.Frame(top)
    top.add(add_tab, text="Добавление")
    top.add(cmd_page, text="Команды")
    cmd_page.columnconfigure(1, weight=1)

    entries = []
    for row, title in enumerate(("Ник:", "Причина:")):
        tk.Label(cmd_page, text=title).grid(row=row, column=0, sticky="w", padx=8, pady=4)
        entry = tk.Entry(cmd_page)
        entry.grid(row=row, column=1, sticky="ew", padx=8)
        entries.append(entry)

    dry_run = tk.BooleanVar(value=True)
    buttons = []

    def send(name, fields, flags):
        target, extra = (e.get().strip() for e in entries)
        if "T" in fields and not target:
            logs.put("Укажите ник.")
            return
        if "E" in fields and not extra:
            logs.put("Заполните поле «Причина».")
            return
        parts = ["!" + name]
        if "t" in fields.lower():
            parts.append(target)
        if "e" in fields.lower():
            parts.append(extra)
        command = " ".join(part for part in parts if part)
        if ":" in name:   # варны: команда и цвет
            cmd, color = name.split(":")
            command = " ".join(WARN_FORMAT.format(
                cmd=cmd, color_word=COLOR_WORDS[color], target=target, reason=extra).split())
        if dry_run.get():
            logs.put(f"[тест] отправил бы: {command}")
            return
        if "c" in flags and not messagebox.askyesno("Подтвердите", f"Отправить {command}?"):
            return
        for button in buttons:
            button.config(state="disabled")
        tasks.put(command)

    tabs = ttk.Notebook(cmd_page)
    tabs.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=8)
    for tab_name, items in MENU.items():
        frame = tk.Frame(tabs)
        tabs.add(frame, text=tab_name)
        for i, (name, title, fields, flags) in enumerate(items):
            button = tk.Button(frame, text=title, width=20,
                               command=lambda n=name, f=fields, g=flags: send(n, f, g))
            button.grid(row=i // 3, column=i % 3, padx=4, pady=4)
            buttons.append(button)

    checks = {}
    fields = {}
    for row, label in enumerate(("VK ID человека:",)):
        tk.Label(add_tab, text=label).grid(row=row, column=0, sticky="w", padx=4)
        fields[row] = tk.Entry(add_tab, width=45)
        fields[row].grid(row=row, column=1, pady=2)
    boxes = tk.Frame(add_tab)
    boxes.grid(row=4, column=0, columnspan=2, sticky="w")

    def add_person():
        vk = fields[0].get().strip().rstrip("/").split("/")[-1].lstrip("@")
        if vk.isdigit():
            vk = "id" + vk
        chosen = [(t, GROUPS[t]) for t, var in checks.items() if var.get()]
        if not re.fullmatch(r"[A-Za-z0-9_.]+", vk) or not chosen:
            logs.put("Укажите VK ID и отметьте хотя бы одну беседу.")
        else:
            for button in buttons:
                button.config(state="disabled")
            tasks.put(("add", vk, chosen))

    for title in GROUPS:
        checks[title] = tk.BooleanVar()
        tk.Checkbutton(boxes, text=title, variable=checks[title]).pack(anchor="w")
    add_button = tk.Button(add_tab, text="Добавить в отмеченные", command=add_person)
    add_button.grid(row=5, column=0, columnspan=2, pady=4)
    buttons.append(add_button)

    output = scrolledtext.ScrolledText(root, width=70, height=16, state="disabled", wrap="word")
    output.grid(row=3, column=0, columnspan=2, sticky="nsew", padx=8)
    tk.Checkbutton(root, text="Тестовый режим команд (добавление в беседы работает всегда)",
                   variable=dry_run).grid(row=4, column=0, columnspan=2, sticky="w", padx=8, pady=4)

    auto, ask_first = tk.BooleanVar(value=False), tk.BooleanVar(value=True)

    def toggle_listening():
        if auto.get():
            listening.set()
            watch_check.config(text="● Слежу за сообщениями (поиск просьб...)", fg="green")
            logs.put("Слежение включено: ищу просьбы в чате.")
        else:
            listening.clear()
            watch_check.config(text="Следить за просьбами (разбан и снятие варна)", fg="black")
            logs.put("Слежение выключено.")

    watch_check = tk.Checkbutton(
        root, text="Следить за просьбами (разбан и снятие варна)",
        variable=auto, command=toggle_listening
    )
    watch_check.grid(row=5, column=0, columnspan=2, sticky="w", padx=8)

    tk.Checkbutton(root, text="Спрашивать меня перед разбаном и снятием варна", variable=ask_first
                   ).grid(row=6, column=0, columnspan=2, sticky="w", padx=8, pady=4)

    def scan():
        for button in buttons:
            button.config(state="disabled")
        tasks.put(("scan",))

    scan_button = tk.Button(root, text="Кто мне писал", command=scan)
    scan_button.grid(row=8, column=0, columnspan=2, pady=6)
    buttons.append(scan_button)

    def request(nick, who):
        if dry_run.get():
            logs.put(f"[тест] увидел просьбу разбанить {nick}, ничего не отправляю")
        elif not ask_first.get() or messagebox.askyesno("Просьба в беседе", f"Разбанить {nick}?\nПросит: {who}"):
            tasks.put(("unban", nick))

    def poll():
        while not logs.empty():
            text = logs.get()
            if text is None:
                for button in buttons:
                    button.config(state="normal")
                continue
            if isinstance(text, tuple):
                kind = text[0]
                if kind == "request":
                    request(text[1], text[2])
                elif kind == "alert":
                    logs.put(text[1])
                    messagebox.showinfo("Нужна ваша проверка", text[1])
                elif kind == "warn_request":
                    nick, color = text[1], text[2]
                    if dry_run.get():
                        logs.put(f"[тест] увидел просьбу снять варн у {nick}")
                    else:
                        tasks.put(("norm", nick, color))
                else:
                    _, nick, ok, info, color, day = text
                    logs.put(info)
                    command = " ".join(WARN_FORMAT.format(
                        cmd="unwarn", color_word=COLOR_WORDS.get(color, ""), target=nick, reason="Отработал").split())
                    if not ok:
                        messagebox.showinfo("Варн не снят", info)
                    elif removed_today(nick, day):
                        messagebox.showinfo("Варн не снят", f"{info}\nУ {nick} сегодня уже снимали варн, эта статистика засчитана.")
                    elif not ask_first.get() or messagebox.askyesno("Норма выполнена", f"{info}\nОтправить {command}?"):
                        remember_removed(nick, day)
                        tasks.put(("send", command))
                continue
            output.config(state="normal")
            output.insert("end", f"[{time.strftime('%H:%M:%S')}] {text}\n")
            output.see("end")
            output.config(state="disabled")
        root.after(200, poll)

    worker = threading.Thread(target=browser_worker, daemon=True)
    worker.start()

    def close():
        tasks.put(None)
        worker.join(timeout=5)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()