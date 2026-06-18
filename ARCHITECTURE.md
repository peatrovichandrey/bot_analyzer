# Архитектура бота `tg_chat_analyzer`

Документ для быстрого онбординга (человека или ИИ-агента). Описывает структуру,
потоки данных и контракты модулей. Стек: **Python 3.11 + aiogram 3.x** (Bot API)
**+ Telethon** (user-аккаунт) **+ OpenRouter/OpenAI SDK** (LLM) **+ SQLite** (stdlib).

---

## 1. Что делает бот

Две независимые функции, объединённые одним процессом:

1. **Анализ чата по ссылке (личка с ботом).** Пользователь в ЛС присылает ссылку
   на чат → бот через **user-аккаунт Telethon** временно вступает в чат, читает
   историю за выбранный период, прогоняет сообщения через LLM, группирует в
   «темы» (threads) и отдаёт интерактивную сводку с кнопками-темами.

2. **Автосводка для группы (бот внутри чата).** Бота добавляют в группу. Он
   **логирует все текстовые сообщения в SQLite** и по расписанию (команда
   `/settings`, только админам) присылает в чат автоматическую сводку:
   темы, ключевые сообщения, активность участников.

3. **Ручная сводка по запросу (бот внутри чата).** Администратор пишет
   `/summary` (или `/сводка`) → бот показывает клавиатуру периодов
   (1ч/2ч/3ч/6ч/12ч/24ч/3 дня/неделя + «Свой период») → по выбору берёт
   залогированные сообщения из SQLite за период и отдаёт ту же HTML-сводку,
   что и автосводка. Доступно **только администраторам** чата (как и `/settings`).

> **Доступ admin-only.** Бота в чат может добавить **только админ**: если бота
> добавил рядовой участник, он пишет предупреждение и сам выходит из группы
> (`leave_chat`). Управление (`/settings`, `/summary`, все `gs:`-callbacks) —
> тоже только для админов. Автосводка по умолчанию выключена; админ задаёт время
> в `/settings`, и это сразу её включает.

> Это три потока, но источников данных два: поток №1 читает чужой чат через
> Telethon (`UserClient`); потоки №2 и №3 читают только то, что бот видит сам,
> и хранят это в БД. Поток №3 — надстройка над потоком №2: он переиспользует
> ту же БД (`get_messages_since`), тот же `Analyzer` и тот же сборщик текста
> (`chat_summary.build_chat_summary`), отличаясь лишь триггером (команда вместо
> расписания) и тем, что период задаёт пользователь.

---

## 2. Карта файлов

```
main.py                  # точка входа: поднимает aiogram, оба роутера, планировщик
config.py                # конфиг из .env (dataclass Config, синглтон `config`)
requirements.txt         # aiogram, telethon, python-dotenv, openai

src/
  models.py              # dataclass-модели: Message, ThreadGroup
  handlers.py            # ПОТОК №1: личка — анализ по ссылке + UI тем (фича «темы»)
  user_client.py         # Telethon user-аккаунт: join/read/leave чата, медиа
  analyzer.py            # LLM: группировка сообщений в темы (+ фолбэки/парсинг JSON)
  message_mapper.py      # Telethon raw → models.Message, entities → HTML
  invite_links.py        # парсинг t.me/+hash и публичных @username
  period.py              # парсинг периода («12 часов», «5д») → Period(hours)
  stats.py               # build_stats(): текст статистики чата (топ авторов, дни/часы)

  # ПОТОК №2 (бот в группе) — добавлено отдельным слоем:
  database.py            # SQLite: лог сообщений + настройки автосводки per-chat
  group_handlers.py      # логирование группы + /settings + /summary (поток №3) — всё для админов
  chat_summary.py        # сборка HTML-текста автосводки (темы/решения/активность)
  scheduler.py           # фоновый asyncio-цикл: отправка автосводок по расписанию

  bot_client.py          # ⚠ НЕ ИСПОЛЬЗУЕТСЯ (legacy, есть синтакс. ошибка на 3.11)

tests/                   # unittest: period, invite_links, message_mapper, analyzer_prompts
sessions/                # сессии Telethon (*.session) + SQLite-файл (gitignored)
assets/start-banner.png  # картинка для /start
```

---

## 3. Точка входа (`main.py`)

```
UserClient()  Analyzer()  Database(config.db_path).init()
        │          │              │
        └──────────┴──────────────┘
Dispatcher
  ├─ include_router(create_router(user_client, analyzer))      # поток №1 (личка)
  └─ include_router(create_group_router(db, analyzer))          # поток №2 (группы)
asyncio.create_task(run_scheduler(bot, db, analyzer, stop))     # фоновые автосводки
dp.start_polling(bot)
```

Оба роутера живут в одном `Dispatcher`. Разведение по типу чата делается
**фильтрами**, а не порядком: личные хендлеры помечены `F.chat.type == "private"`,
групповые — `F.chat.type.in_({"group","supergroup"})`. Callback-данные не
пересекаются (групповые имеют префикс `gs:`).

---

## 4. Модели данных (`src/models.py`)

```python
Message(id, sender_id, sender_name, text, date, has_media, media_type, entities)
ThreadGroup(message_ids: list[int], comment: str, type: str)
#   type ∈ {question, answer, decision, discussion, news, insight, problem, task}
```

`ThreadGroup` — это «тема»: набор id сообщений + краткий комментарий-суть + тип.
Это центральная сущность, которую возвращает `Analyzer` и которую рисует UI.

---

## 5. Поток №1: анализ по ссылке (личка)

Файл: `src/handlers.py`, фабрика `create_router(user_client, analyzer)`.
Состояние держится в памяти роутера (словари по `uid`): `pending`, `sessions`,
`processing`, `locks` (через замыкание, не глобально).

### Сценарий
```
0. /start / любое действие в личке     → проверка подписки на REQUIRED_CHANNEL
1. Пользователь шлёт ссылку            → text_handler сохраняет pending[uid]={link}
2. Бот показывает клавиатуру периода   → _date_keyboard()  (callback hours:<N>)
   (или период вводится текстом         → period.parse_period)
3. choose_hours / text_handler         → asyncio.create_task(_run_analysis(...))
4. _run_analysis:
     user_client.join_chat(link)        # вступаем (Telethon)
     user_client.get_messages(hours=…)  # читаем историю
     analyzer.analyze(messages, title)  # LLM → list[ThreadGroup]
     _build_summary_texts(...) + _themes_keyboard(threads, 0)  # шлём превью сводки
     sessions[uid] = {threads, messages, page, view, summary_msg_id, chat_username, …}
     user_client.leave_chat()           # выходим, если вступали ради анализа
```
Прогресс показывается через `_progress_text()` (редактирование статус-сообщения).
Если первичная сводка не помещается в лимит Telegram, бот отправляет только
верхнюю часть списка тем и прикладывает `summary_full.txt` с полным списком.

### Обязательная подписка
Для личного сценария перед использованием требуется подписка на канал из
`config.required_channel` / `.env REQUIRED_CHANNEL` (по умолчанию `@sutbot_chn`).

- `/start` показывает канал и кнопки `Подписаться на канал` / `Проверить подписку`.
- Проверка идёт через Bot API `get_chat_member(REQUIRED_CHANNEL, user_id)`.
- Все личные действия (`/help`, `/cancel`, ссылка, выбор периода, статистика,
  просмотр темы, обновление) сначала проходят через `_ensure_subscription_*`.
- Если пользователь не найден среди участников, сценарий блокируется и бот просит
  подписаться. Если бот не может проверить канал, пользователю показывается
  отдельная ошибка с просьбой добавить бота администратором канала.

### UI тем (ключевая фича «отображение тем»)
Реализовано **редактированием одного и того же сообщения** (`edit_message_text`):

| Callback         | Хендлер           | Действие |
|------------------|-------------------|----------|
| `thr:<idx>`      | `show_thread`     | показать сообщения темы idx (правит сообщение-сводку), кнопка «⬅️ Назад к темам». **Гасит callback сразу, до взятия лока** — иначе при параллельных кликах ответ опаздывает («query is too old») |
| `back`           | `back_to_themes`  | вернуть список тем в то же сообщение |
| `pg:<page>`      | `paginate`        | листать страницы тем (правит только клавиатуру) |
| `noop`           | `noop`            | индикатор страницы `N/M`, ничего не делает |
| `stats`          | `show_stats`      | отдельное сообщение со статистикой (`build_stats`) |
| `stats_close`    | `close_stats`     | закрыть статистику |
| `refresh`        | `refresh`         | перезапустить анализ |
| `hours:<N>` / `cancel_pick` | выбор/отмена периода |

Кнопки тем: **одна тема = одна именованная кнопка** с эмодзи «по смыслу»
(`_theme_icon()` — сначала по ключевым словам в комментарии: 💼 работа, 🎉 события,
💰 деньги, ✈ поездки, 📚 учёба…; иначе иконка по `type`). Пагинация —
`THREADS_PER_PAGE = 8`, кнопки `◀️ Пред / N/M / След ▶️`. В режиме темы каждое
сообщение форматирует `_format_message()` (автор, время, текст, для публичных
чатов — ссылка `↗` на оригинал `https://t.me/<username>/<msg_id>`).

Длинные тексты не режутся вслепую. Первичная сводка собирается через
`_build_summary_texts`: в Telegram-сообщение попадают только верхние темы,
которые помещаются в `SUMMARY_PREVIEW_LIMIT`, а полный список уходит в
`summary_full.txt`. Экран темы собирается через `_build_thread_texts`: в
сообщение попадают первые сообщения темы, которые помещаются в
`THREAD_PREVIEW_LIMIT`, а полный текст темы уходит в `thread_<N>_full.txt`.
Если всё влезло, TXT-файл не создаётся. При переходе назад или на другую тему
эти TXT удаляются вместе с документами темы (`doc_msg_ids`).

### `Analyzer` (`src/analyzer.py`)
- `analyze()`: **кэш по диапазону сообщений** (`_cache_key` = `chat_title` +
  отсортированные id, LRU `OrderedDict`, `ANALYSIS_CACHE_MAX = 64`) → пре-фильтр
  мусора (`is_trivial`) → если >200 сообщений, бьёт на чанки по 100 и
  обрабатывает **параллельно** (semaphore) → иначе один вызов. Один и тот же
  набор сообщений (повторная сводка, двойной клик, тик планировщика) не уходит
  в LLM второй раз. Кэшируется только успешный AI-результат — эвристический
  фолбэк нет, чтобы повтор после сбоя модели мог попробовать снова.
- Промпт просит вернуть строго JSON `{"threads":[{message_ids,type,comment}]}`.
- Жёсткий парсинг ответа LLM: `_first_json` (балансировка скобок) →
  восстановление обрезанного JSON → regex-фолбэк → эвристика
  (`_heuristic_fallback`, группировка по медиа/длине/авторам). Цель — **никогда
  не падать** на кривом ответе модели.
- Если AI API падает исключением (ошибка модели, лимит, сбой OpenRouter),
  `analyze` не валит пользовательский сценарий, а возвращает
  `_heuristic_fallback(messages)`.
- LLM-клиент: `AsyncOpenAI`, base_url = OpenRouter, модель из `config.ai_model`.

---

## 6. Поток №2: бот в группе + автосводка

### 6.1 БД (`src/database.py`)
stdlib `sqlite3` (одно соединение, WAL), все вызовы — через
`asyncio.to_thread` под общим `asyncio.Lock` (без сторонних async-драйверов).

```sql
messages(chat_id, message_id, user_id, user_name, username, text, ts,
         PRIMARY KEY(chat_id, message_id))          -- INSERT OR IGNORE = дедуп
chat_settings(chat_id PRIMARY KEY, enabled, summary_time 'HH:MM',
              mode, period_hours, weekday, last_summary_ts, title)
```
Режимы (`mode`): `daily` | `hours` | `weekly`. Для `weekly` поле `weekday`
(0=Пн … 6=Вс, `-1` = любой день). `username` хранится дополнительно к
`user_name` (отображаемое имя) — пригодится для ссылок на автора. API:
`add_message`, `flush`, `get_messages_since`, `count_messages_since`,
`get_settings`, `ensure_settings`, `update_settings(**fields)`,
`get_enabled_chats`.

**Батч-запись логов.** `add_message` не пишет сразу, а кладёт строку в буфер;
реальные `INSERT` уходят пачкой (`executemany`) — при заполнении буфера
(`BATCH_MAX = 50`) либо по таймеру (`FLUSH_INTERVAL = 5 c`, фоновая задача
`_flush_loop`, поднимается в `init()`). Это снимает нагрузку при логировании
активных чатов (один commit на пачку вместо одного на сообщение). Любое чтение
(`get_messages_since` / `count_messages_since`) и `close()` сперва делают
`flush()`, поэтому свежие сообщения всегда попадают в сводку.

**Миграции.** `_ensure_column` (через `PRAGMA table_info`) добавляет `messages.username`
и `chat_settings.weekday` в уже существующие БД через `ALTER TABLE` — старые
файлы открываются без потери данных.

### 6.2 Хендлеры группы (`src/group_handlers.py`)
Фабрика `create_group_router(db, analyzer)`.

- `@router.my_chat_member` — бота добавили. **Сначала проверка `_added_by_admin`**
  (по `event.from_user`): если добавил не админ — бот пишет предупреждение и
  `leave_chat`. Анонимный админ (`@GroupAnonymousBot`) и случай без `from_user`
  считаются разрешёнными. Если добавил админ — `ensure_settings` + приветствие
  (напоминает про приватность/права админа и зовёт задать время в `/settings`,
  чтобы включить автосводку).
- `@router.message(F.chat.type.in_(GROUP_TYPES))` (catch-all, последний) —
  **логирует** каждое текстовое сообщение в БД (пропускает ботов, команды `/…`,
  пустые), передавая в `add_message` ещё и `username`. Здесь же через
  `_handle_pending_input` ловится текстовый ответ пользователя для меню настроек
  (`time`/`hours`) **или** ввод свободного периода для ручной сводки
  (`summary_period`).
- `/settings` (только админ — проверка через `bot.get_chat_member`) → инлайн-меню.
- `/summary` (он же `/сводка`, **только админ** — проверка `_is_admin`) →
  клавиатура периодов `_summary_period_kb()` (callback `gs:sum:<N>` /
  `gs:sum:custom`). Зарегистрирован **до** catch-all-логгера, поэтому команда
  не «съедается» логированием.

> ⚠ Порядок регистрации хендлеров важен: командные хендлеры (`/settings`,
> `/summary`) идут раньше catch-all `log_message` — иначе первое же совпадение
> остановило бы обработку (логгер всё равно пропускает `/…`, но не вызвал бы
> команду).

Ожидание текстового ввода (роль FSM-состояния) держится в словаре
`pending_input: chat_id -> (user_id, menu_msg_id, kind)`, где
`kind ∈ {"time","hours","summary_period"}`. Запись снимается при
`gs:back` / `gs:close` / `gs:toggle` / `gs:now` и после успешного ввода.
Невалидный ввод не логируется как сообщение чата — бот просит повторить,
оставаясь в ожидании.

Меню настроек и сводка (все callback с префиксом **`gs:`**):

| Callback         | Доступ   | Действие |
|------------------|----------|----------|
| `gs:toggle`      | админ    | вкл/выкл автосводку (при включении ставит `last_summary_ts = now`) |
| `gs:time`        | админ    | запросить время `HH:MM`; ввод **включает** автосводку, если была выключена |
| `gs:period`      | админ    | подменю периодичности (день / N часов / неделя) |
| `gs:m_daily`     | админ    | режим «каждый день» |
| `gs:m_hours`     | админ    | режим «свой промежуток» — запросить период текстом: «12 часов», «2 дня», «1 неделя» или число часов; `parse_period`, до 30 дней (`MAX_PERIOD_HOURS`) |
| `gs:m_weekly`    | админ    | подменю выбора дня недели |
| `gs:wday:<0-6>`  | админ    | weekly с привязкой к дню (0=Пн … 6=Вс) |
| `gs:wday:any`    | админ    | weekly без привязки ко дню (`weekday = -1`) |
| `gs:now`         | админ    | сформировать и прислать сводку немедленно (`force=True`) |
| `gs:back`        | админ    | назад в главное меню |
| `gs:close`       | админ    | удалить меню |
| `gs:sum:<N>`     | админ    | ручная сводка за `N` часов (1/2/3/6/12/24/72/168) |
| `gs:sum:custom`  | админ    | запросить свободный период текстом (`kind="summary_period"`) |

> Диспетчер `gs:` завершается «общим» `cq.answer()` — неизвестный callback не
> «зависает» (часики гасятся всегда).
>
> Все `gs:`-callbacks (включая `gs:sum:*`) проходят **общий admin-gate** в начале
> `settings_cb` — рядовым участникам приходит alert «только для администраторов».

### 6.2.1 Поток №3: ручная сводка (`/summary`)
Реализован целиком в `group_handlers.py`, новых модулей не добавляет.

- Константа `SUMMARY_PERIODS` — пары `(hours, label)` для кнопок клавиатуры.
- `_summary_period_kb()` — клавиатура периодов (по 4 кнопки в ряд + «Свой период»).
- `_resolve_title(bot, chat_id)` — название чата через `bot.get_chat` (фолбэк «Чат»).
- `_run_group_summary(bot, chat_id, title, hours, status_msg_id)` — ядро потока:
  правит статус-сообщение по стадиям (`Читаю…` → `Анализирую N…`), берёт
  `db.get_messages_since(chat_id, now - hours)`, на пустом периоде сообщает
  «нет сообщений», иначе собирает текст через
  `chat_summary.build_chat_summary(messages, title, Period(hours).label, analyzer)`,
  удаляет статус и шлёт готовую сводку. Запускается через `asyncio.create_task`,
  чтобы не блокировать обработку апдейта; все правки статуса — под `try/except`.
- Свободный период (`gs:sum:custom`) парсится тем же `period.parse_period`, что и
  в потоке №1; на неразобранном вводе бот просит повторить, оставаясь в ожидании.
- `_access_hint(bot, chat_id)` — диагностика «пустой» сводки: если сообщений нет
  и бот **не админ** в чате (`get_chat_member` для самого себя), к ответу
  добавляется подсказка, что Telegram не отдаёт боту сообщения без прав
  администратора / при включённой приватности (типичная причина «сообщений нет,
  хотя они были»). Используется в `_run_group_summary` и в `gs:now`.

**Кастомные время и промежуток автосводки.** Время отправки задаётся через
`gs:time` (`HH:MM`), а интервал — через `gs:m_hours` («Свой промежуток»):
ввод принимает свободный период (`parse_period`: «12 часов», «2 дня»,
«1 неделя») или голое число = часы, диапазон `1 ч … 30 дней`
(`MAX_PERIOD_HOURS = 24*30`). Лейблы периодичности рендерит `Period.label`
(в меню `_period_label`, в шапке автосводки `scheduler.period_label`).

**Обнаружение фичи (где про неё узнают).** Инструкция «добавь бота в группу
(только админ) и задай время в `/settings`» живёт в двух местах:
- В групповом приветствии `on_added` (но его видно лишь *после* добавления).
- В **личных** `/start` и `/help` (`handlers.py`) — основная точка входа: там
  выводится блок `_group_summary_instructions(bot_username)` с пошаговой
  инструкцией. В `/start` он уходит **отдельным** сообщением (caption фото
  ограничен 1024 символами), в `/help` — дописывается к справке.

> @username бота во всех трёх инструкциях берётся из `bot.me()` в рантайме
> (не зашит строкой) — корректен для любого деплоя/токена.

### 6.3 Планировщик (`src/scheduler.py`)
Чистый `asyncio`-цикл (без APScheduler), тик `CHECK_INTERVAL = 60` сек:
```
run_scheduler: каждые 60с → db.get_enabled_chats() → для каждого is_due(s, now)?
                                                        → generate_and_send_summary
```
- `is_due(settings, now)` — расписание по **локальному времени сервера**:
  - `hours`: `now - last_summary_ts >= period_hours*3600`;
  - `daily`: наступило `summary_time` сегодня и сегодня ещё не слали;
  - `weekly` с `weekday ∈ 0..6`: сегодня нужный день недели, наступило
    `summary_time`, и сегодня ещё не слали (= раз в неделю);
  - `weekly` с `weekday = -1`: наступило `summary_time` и прошло ≈7 дней.
- `generate_and_send_summary`: берёт сообщения `get_messages_since(last_summary_ts)`,
  строит текст через `chat_summary.build_chat_summary`, шлёт в чат,
  обновляет `last_summary_ts`. Пустые периоды не спамят (порог
  `MIN_MESSAGES_FOR_SUMMARY = 3`, кроме ручного `force`).

### 6.4 Сборка автосводки (`src/chat_summary.py`)
`LoggedMessage` (из БД) → `models.Message` → `analyzer.analyze()` → HTML-текст:
**📌 Темы** (иконка+суть+кол-во) · **✅ Ключевые сообщения** (по одному из веток
типа decision/task/insight/answer) · **📊 Активность участников** (топ по числу
сообщений, `Counter`). Тот же `Analyzer`, что и в потоке №1.

---

## 7. Конфигурация (`config.py` ← `.env`)

| Переменная | Назначение |
|------------|------------|
| `TG_API_ID`, `TG_API_HASH` | Telethon user-аккаунт (my.telegram.org) |
| `TG_BOT_TOKEN` | токен бота (@BotFather) |
| `OPENROUTER_API_KEY`, `AI_MODEL`, `AI_BASE_URL` | LLM через OpenRouter |
| `DB_PATH` | путь к SQLite (по умолчанию `sessions/chat_log.db`) |
| `REQUIRED_CHANNEL` | канал обязательной подписки для личного сценария (по умолчанию `@sutbot_chn`) |

Запуск: `python main.py` (или `run_bot.bat`). Первый старт Telethon может
запросить интерактивный логин user-аккаунта (создаётся `sessions/user.session`).

---

## 8. Важные нюансы / подводные камни

- **Приватность бота**: чтобы поток №2 видел сообщения группы, у бота должна быть
  отключена приватность у @BotFather **или** выданы права администратора. Иначе
  Bot API не доставляет апдейты с чужими сообщениями.
- **Проверка подписки на канал**: для `get_chat_member` бот должен иметь доступ к
  каналу `REQUIRED_CHANNEL`. На практике для канала его нужно добавить
  администратором, иначе подписчик может быть реально подписан, но Bot API всё
  равно не даст проверить статус.
- **Время автосводки — локальное** для сервера, где запущен бот (используется
  `datetime.now()`, без таймзон).
- **Оформление**: везде `parse_mode="HTML"`, жирные заголовки, тематические
  эмодзи (📌💬⏰📊✅/❌), разделители `─────`/`━━━━`.
- **`src/bot_client.py` не используется** и содержит несовместимый с 3.11
  f-string — не импортировать.
- **Тесты**: `python -m unittest discover -s tests`. На Windows запускать с
  `PYTHONUTF8=1` (иначе ломается сравнение кириллицы). 4 теста в
  `test_analyzer_prompts.py` падают из-за дрейфа промпта в `analyzer.py` —
  это предсуществующее расхождение, не связанное с потоком №2/UI тем.
- **Без новых зависимостей**: SQLite, планировщик и батч-запись — на stdlib.
  Планировщик намеренно оставлен на чистом `asyncio` (а не APScheduler) —
  это и есть «существующий аналог» из ТЗ.
- **Батч-запись**: лог пишется не сразу, а пачкой (буфер + таймер). Любой код,
  читающий `messages` напрямую, должен сперва вызвать `db.flush()` (встроено в
  `get_messages_since` / `count_messages_since`).

---

## 9. Точки расширения (для агента)

- Новый тип темы/иконка → `THREAD_TYPE_ICON`/`THREAD_TYPE_LABEL` (handlers.py),
  `THEME_KEYWORDS` (эмодзи по смыслу).
- Новый режим периодичности → `_period_kb` + ветка `action == ...` в
  `settings_cb`, при необходимости — поле в `chat_settings` и ветка `is_due`.
- Новые пресеты периодов для ручной сводки (`/summary`) → список
  `SUMMARY_PERIODS` (group_handlers.py); рендер кнопок — `_summary_period_kb`.
  Логика сборки — `_run_group_summary` (общая для кнопок и свободного ввода).
- Сменить хранилище → реализовать интерфейс `Database` (database.py).
- Поменять LLM → `config.ai_model` / `Analyzer` (analyzer.py).
- Поменять канал обязательной подписки → `.env REQUIRED_CHANNEL` /
  `config.required_channel`.
- Поменять поведение длинных сводок/тем → `SUMMARY_PREVIEW_LIMIT`,
  `THREAD_PREVIEW_LIMIT`, `_build_summary_texts`, `_build_thread_texts`,
  `_format_message_plain` (handlers.py).
- Формат автосводки → `chat_summary.build_chat_summary`.
```
