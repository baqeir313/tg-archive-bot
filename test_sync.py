import asyncio
import traceback
from aiogram import Bot
from bot.services import exam_hub

config = exam_hub.config

async def main():
    bot = Bot(token=config.bot_token)
    print("=== 1. تجربة إعادة نشر ومزامنة الحزمة 1 ===")
    try:
        res = await exam_hub.sync_bundle_caption(bot, config.database_path, 1)
        print("نتيجة الحزمة:", res)
    except Exception:
        print("❌ خطأ الحزمة:")
        traceback.print_exc()

    print("\n=== 2. تجربة مزامنة بنك الملخصات الرئيسي ===")
    try:
        res = await exam_hub.sync_exam_bank(bot, config.database_path)
        print("نتيجة بنك الملخصات:", res)
    except Exception:
        print("❌ خطأ بنك الملخصات الحقيقي:")
        traceback.print_exc()

    await bot.session.close()

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Live sync diagnostic script (contacts Telegram and mutates production data)."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Explicitly allow contacting Telegram and mutating production data.",
    )
    args = parser.parse_args()
    if not args.live:
        print(
            "[DRY-RUN] test_sync.py contacts Telegram and mutates production data. "
            "Re-run with --live to execute."
        )
    else:
        asyncio.run(main())
