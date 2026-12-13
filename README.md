# Telegram MCP

Свой коннектор: небольшой сервер на Python, который читает твой Telegram от твоего имени и подключается к Claude как «свой коннектор» (custom connector).

**Что умеет Claude через него** (4 инструмента):

| Инструмент | Что делает |
|---|---|
| `list_chats` | список чатов, сколько непрочитанных, последнее сообщение |
| `read_chat` | сообщения одного чата (по id, @username, ссылке t.me или названию) |
| `search_messages` | поиск по тексту в одном чате или во всех |
| `unread_summary` | сводка непрочитанного по чатам |

**Чего он не умеет:** отправлять, редактировать, удалять, пересылать. Чтение не отмечает сообщения прочитанными.

---

## Что нужно

- VPS с Docker и Docker Compose.
- Домен (или поддомен), у которого A-запись указывает на IP сервера, например `tg.example.com`.
  Нет домена? Можно бесплатно: `1-2-3-4.sslip.io`, где `1-2-3-4` это IP сервера через дефисы.
- Открытые порты 80 и 443 (если включён ufw: `ufw allow 80,443/tcp`).

## Установка

Шаги помечены: **[ты]** делаешь только ты сам, **[любой]** может сделать и Claude Code на сервере.

**1. [ты] Ключи приложения Telegram.**
Зайди на https://my.telegram.org → API development tools → создай приложение (название любое). Понадобятся `api_id` и `api_hash`. Никому их не отправляй, в том числе в чат.

**2. [любой] Скопировать папку на сервер и запустить подготовку.**
```bash
# с компьютера, где лежит папка telegram-mcp:
scp -r telegram-mcp root@IP_СЕРВЕРА:/opt/
# на сервере:
cd /opt/telegram-mcp
bash setup.sh tg.example.com
```
Скрипт создаст `.env` с паролем подключения и токеном, соберёт образ и остановится на шаге 3.

**3. [ты] Вписать ключи в `.env`.**
```bash
nano /opt/telegram-mcp/.env      # заполни TG_API_ID и TG_API_HASH
```

**4. [ты] Один раз войти в Telegram с сервера.**
```bash
cd /opt/telegram-mcp
docker compose run --rm telegram-mcp python login.py
```
Введи номер телефона, код из Telegram и облачный пароль (если он есть). Код вводишь только здесь, никому его не пересылай. В Telegram придёт уведомление о новом входе «Claude read-only connector», это он.

**5. [любой] Запустить.**
```bash
bash setup.sh
```
Если порты 80/443 свободны, скрипт поднимет Caddy, и HTTPS-сертификат выпустится сам. Если на сервере уже есть nginx, скрипт запустит только коннектор на `127.0.0.1:8765` и напечатает готовый блок для nginx.

В конце он покажет адрес: `https://tg.example.com/mcp`.

**6. [ты] Подключить в Claude.**
1. Узнай пароль подключения: `grep CONNECT_PASSWORD /opt/telegram-mcp/.env`
2. В Claude: Настройки → Коннекторы (Customize → Connectors) → **Add custom connector**.
3. Название: `Telegram`. URL: `https://tg.example.com/mcp`. Поля OAuth Client ID и Secret оставь пустыми.
4. Нажми **Connect**. Откроется страница твоего сервера: введи пароль подключения и нажми «Разрешить».

Готово. Коннектор работает в Claude на сайте, в приложении на компьютере и в телефоне.

### Claude Code (по желанию)
```bash
claude mcp add --transport http telegram https://tg.example.com/mcp \
  --header "Authorization: Bearer $(grep ^STATIC_TOKEN= /opt/telegram-mcp/.env | cut -d= -f2-)"
```

---

## Для Claude Code, который ставит это на сервере

- Делай шаги 2 и 5. Шаги 1, 3, 4 и 6 делает владелец сам. Не проси прислать в чат `api_hash`, код из Telegram, облачный пароль или `CONNECT_PASSWORD`.
- `bash setup.sh <домен>` можно запускать сколько угодно раз: он сам скажет, какой шаг владельца ещё не сделан.
- Проверка: `curl -s http://127.0.0.1:8765/health` → `{"status":"ok"}`; без токена `curl -si -X POST https://<домен>/mcp` должен вернуть `401`.
- Логи: `docker compose logs -f telegram-mcp`.

---

## Безопасность

- **Сессия Telegram в `data/telegram.session` даёт полный доступ к аккаунту.** Код сервера только читает, но сам файл это ключ от аккаунта. Не копируй его никуда, держи доступ к серверу только по SSH-ключу.
- Снаружи открыт только HTTPS. Сам коннектор слушает `127.0.0.1:8765`, контейнер без root и с файловой системой только для чтения.
- Подключиться может только тот, кто знает `CONNECT_PASSWORD`. После 5 неверных попыток вход блокируется на 15 минут.
- Токены хранятся в `data/oauth.sqlite3` в виде хэшей. Доступ живёт час и продлевается, пока коннектор подключён (до 30 дней без использования).
- Скрыть чаты от Claude: впиши их `chat_id` (из `list_chats`) через запятую в `TG_EXCLUDE_CHATS` и перезапусти: `docker compose up -d`.

### Как всё отключить
- Отозвать доступ Claude: смени `CONNECT_PASSWORD` в `.env`, удали `data/oauth.sqlite3` и выполни `docker compose up -d`. Удали коннектор в настройках Claude.
- Выйти из Telegram: Telegram → Настройки → Устройства → завершить сеанс «Claude read-only connector», затем удали `data/telegram.session`.
- Остановить совсем: `docker compose --profile caddy down`.

## Обслуживание

- Перезапуск: `docker compose --profile caddy up -d` (или без `--profile caddy`, если стоит nginx).
- Войти в Telegram заново: `docker compose stop telegram-mcp`, удали `data/telegram.session`, повтори шаг 4, затем `bash setup.sh`.
- Время в сообщениях показывается в `DISPLAY_TZ` (по умолчанию Asia/Almaty).
