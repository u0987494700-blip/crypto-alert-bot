import os
import asyncio
import aiohttp
from datetime import datetime

# ─── НАСТРОЙКИ ───────────────────────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")

ALERT_THRESHOLD = float(os.environ.get("ALERT_THRESHOLD", "40"))  # % роста за 1 час
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "300"))      # секунд между проверками (300 = 5 мин)
MIN_VOLUME_USD = float(os.environ.get("MIN_VOLUME_USD", "50000"))  # минимальный объём за 24ч в USD
# ─────────────────────────────────────────────────────────────

COINGECKO_URL = "https://api.coingecko.com/api/v3/coins/markets"
TELEGRAM_URL = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

# Хранит предыдущие цены: {coin_id: price}
previous_prices: dict = {}
# Монеты по которым уже отправили алерт в этой сессии (сброс каждые 2 часа)
alerted_coins: set = set()
last_alert_reset = datetime.now()


async def fetch_coins(session: aiohttp.ClientSession) -> list:
    """Получает топ-500 монет по рыночной капитализации с CoinGecko."""
    coins = []
    for page in range(1, 6):  # 5 страниц × 100 монет = 500
        try:
            params = {
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": 100,
                "page": page,
                "sparkline": False,
                "price_change_percentage": "1h",
            }
            async with session.get(COINGECKO_URL, params=params, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    coins.extend(data)
                elif resp.status == 429:
                    print(f"Rate limit на странице {page}, жду 60 сек...")
                    await asyncio.sleep(60)
                    break
                await asyncio.sleep(1.5)  # пауза между запросами чтобы не словить rate limit
        except Exception as e:
            print(f"Ошибка при получении страницы {page}: {e}")
    return coins


async def send_telegram(session: aiohttp.ClientSession, message: str):
    """Отправляет сообщение в Telegram."""
    try:
        payload = {
            "chat_id": CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        async with session.post(TELEGRAM_URL, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                text = await resp.text()
                print(f"Ошибка Telegram: {resp.status} — {text}")
    except Exception as e:
        print(f"Ошибка отправки в Telegram: {e}")


def format_alert(coin: dict, change_1h: float) -> str:
    """Форматирует сообщение алерта."""
    name = coin.get("name", "?")
    symbol = coin.get("symbol", "?").upper()
    price = coin.get("current_price", 0)
    mcap = coin.get("market_cap", 0)
    volume = coin.get("total_volume", 0)
    coin_id = coin.get("id", "")

    mcap_str = f"${mcap/1_000_000:.1f}M" if mcap < 1_000_000_000 else f"${mcap/1_000_000_000:.2f}B"
    vol_str = f"${volume/1_000_000:.1f}M" if volume < 1_000_000_000 else f"${volume/1_000_000_000:.2f}B"

    arrow = "🚀" if change_1h > 0 else "💥"

    return (
        f"{arrow} <b>АНОМАЛЬНЫЙ СКАЧОК: {name} ({symbol})</b>\n\n"
        f"📈 Рост за 1 час: <b>+{change_1h:.1f}%</b>\n"
        f"💵 Цена: <b>${price:.6f}</b>\n"
        f"💰 Капитализация: <b>{mcap_str}</b>\n"
        f"📊 Объём 24ч: <b>{vol_str}</b>\n\n"
        f"🔗 <a href='https://www.coingecko.com/en/coins/{coin_id}'>CoinGecko</a> | "
        f"<a href='https://dexscreener.com/search?q={symbol}'>DEXScreener</a>"
    )


async def check_and_alert(session: aiohttp.ClientSession):
    """Основная логика проверки монет."""
    global alerted_coins, last_alert_reset

    # Сброс списка отправленных алертов каждые 2 часа
    if (datetime.now() - last_alert_reset).seconds > 7200:
        alerted_coins.clear()
        last_alert_reset = datetime.now()
        print("Список алертов сброшен.")

    print(f"[{datetime.now().strftime('%H:%M:%S')}] Проверяю монеты...")
    coins = await fetch_coins(session)
    print(f"Получено монет: {len(coins)}")

    alerts_sent = 0
    for coin in coins:
        coin_id = coin.get("id", "")
        change_1h = coin.get("price_change_percentage_1h_in_currency")
        volume = coin.get("total_volume", 0)

        if change_1h is None:
            continue
        if volume < MIN_VOLUME_USD:
            continue
        if coin_id in alerted_coins:
            continue

        if change_1h >= ALERT_THRESHOLD:
            message = format_alert(coin, change_1h)
            await send_telegram(session, message)
            alerted_coins.add(coin_id)
            alerts_sent += 1
            print(f"  ✅ Алерт: {coin.get('name')} +{change_1h:.1f}%")
            await asyncio.sleep(0.5)

    if alerts_sent == 0:
        print("  Аномалий не найдено.")


async def main():
    print("=" * 50)
    print("🤖 Crypto Alert Bot запущен!")
    print(f"   Порог роста: +{ALERT_THRESHOLD}% за 1 час")
    print(f"   Мин. объём: ${MIN_VOLUME_USD:,.0f}")
    print(f"   Интервал проверки: {CHECK_INTERVAL} сек")
    print("=" * 50)

    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("❌ ОШИБКА: Не заданы TELEGRAM_TOKEN или CHAT_ID!")
        return

    async with aiohttp.ClientSession() as session:
        # Стартовое сообщение
        await send_telegram(session, (
            "🤖 <b>Crypto Alert Bot запущен!</b>\n\n"
            f"🎯 Слежу за аномальным ростом ≥ <b>{ALERT_THRESHOLD}%</b> за 1 час\n"
            f"🪙 Охват: топ-500 монет по капитализации\n"
            f"⏱ Проверка каждые {CHECK_INTERVAL // 60} минут\n\n"
            "Жду первых сигналов..."
        ))

        while True:
            try:
                await check_and_alert(session)
            except Exception as e:
                print(f"Ошибка в цикле: {e}")
            await asyncio.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
