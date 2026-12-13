"""One-time Telegram login. Run it yourself on the server:

    docker compose run --rm telegram-mcp python login.py

It asks for your phone number, the code Telegram sends you, and your 2FA
password if you have one. Type them here only. Never send the code to anyone.
The session is saved to DATA_DIR/telegram.session (readable only by its owner).
"""

import asyncio
import os

from telethon import TelegramClient

from app.config import load_telegram_only


async def main() -> None:
    api_id, api_hash, data_dir = load_telegram_only()
    session = data_dir / "telegram"
    client = TelegramClient(str(session), api_id, api_hash,
                            device_model="Claude read-only connector", receive_updates=False)
    await client.start()  # prompts: phone, code, 2FA password
    me = await client.get_me()
    await client.disconnect()
    os.chmod(f"{session}.session", 0o600)
    name = " ".join(filter(None, [me.first_name, me.last_name]))
    print(f"\nГотово: сервер вошёл в Telegram как {name}. Теперь запустите сервер: docker compose up -d")


if __name__ == "__main__":
    asyncio.run(main())
