import asyncio
import json
import os
import re
import shutil
import uuid

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, Message
from aiohttp import web
from dotenv import load_dotenv

from director import build_storyboard
from renderer import render_storyboard

load_dotenv()
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()

dp = Dispatcher()
USER_PHOTOS: dict[int, list[str]] = {}


def parse_duration_and_prompt(text: str, default_seconds: int = 60) -> tuple[int, str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return default_seconds, "Smooth, natural, comfortable photo video"

    min_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes)\b", cleaned, re.I)
    sec_match = re.search(r"\b(\d+)\s*(?:s|sec|secs|second|seconds)\b", cleaned, re.I)

    seconds = default_seconds
    if min_match:
        seconds = int(float(min_match.group(1)) * 60)
    elif sec_match:
        seconds = int(sec_match.group(1))

    return max(10, min(300, seconds)), cleaned


def format_full_description(storyboard: dict, prompt: str) -> str:
    summary = storyboard.get("summary", "")
    scenes = storyboard.get("scenes", [])
    total_dur = sum(float(s.get("duration", 0)) for s in scenes)
    lines = [
        f"Prompt: {prompt}",
        f"Target / Rendered Length: {storyboard.get('target_seconds', 60)}s (~{total_dur:.1f}s across {len(scenes)} scene(s))",
        f"Format: {storyboard.get('resolution', '1280x720')} @ {storyboard.get('fps', 30)}fps",
        "",
        f"Overview:\n{summary}",
        "",
        "Scene-by-Scene Breakdown:",
    ]
    for idx, scene in enumerate(scenes, start=1):
        photo_num = int(scene.get("photo_index", 0)) + 1
        dur = float(scene.get("duration", 4.0))
        motion = scene.get("motion", "zoom_in").replace("_", " ")
        caption = scene.get("caption", "")
        lines.append(f"{idx}. Photo #{photo_num} | {dur:.1f}s | {motion} — {caption}")
    return "\n".join(lines)


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Welcome to @urravideo!\n\n"
        "1. Send one or more photos.\n"
        "2. Send a video description (e.g., 'calm 2 minute travel video' or '45s smooth showcase', up to 300s).\n"
        "3. I'll write the full video description, adjust camera motion & pacing, and send your MP4."
    )


@dp.message(F.photo)
async def handle_photo(message: Message, bot: Bot) -> None:
    uid = message.from_user.id
    job_dir = os.path.join("work", f"u_{uid}")
    os.makedirs(job_dir, exist_ok=True)

    photo = message.photo[-1]
    file = await bot.get_file(photo.file_id)
    local_path = os.path.join(job_dir, f"{uuid.uuid4().hex[:8]}.jpg")
    await bot.download_file(file.file_path, local_path)

    USER_PHOTOS.setdefault(uid, []).append(local_path)
    count = len(USER_PHOTOS[uid])

    if message.caption:
        secs, clean_prompt = parse_duration_and_prompt(message.caption)
        await _run_pipeline(message, uid, clean_prompt, target_seconds=secs)
    else:
        await message.answer(
            f"Saved photo #{count}. Send more photos or send your video prompt & length (up to 300s)."
        )


@dp.message(F.web_app_data)
async def handle_webapp(message: Message) -> None:
    uid = message.from_user.id
    data = json.loads(message.web_app_data.data)
    raw_prompt = data.get("prompt", "Smooth natural photo showcase")
    raw_seconds = int(data.get("seconds", 60))
    secs, clean_prompt = parse_duration_and_prompt(raw_prompt, default_seconds=raw_seconds)
    await _run_pipeline(message, uid, clean_prompt, target_seconds=secs)


@dp.message(F.text)
async def handle_prompt(message: Message) -> None:
    uid = message.from_user.id
    secs, clean_prompt = parse_duration_and_prompt(message.text)
    await _run_pipeline(message, uid, clean_prompt, target_seconds=secs)


async def _run_pipeline(message: Message, uid: int, prompt: str, target_seconds: int) -> None:
    photos = USER_PHOTOS.get(uid, [])
    if not photos:
        await message.answer("Please send at least one photo first, then send your video description.")
        return

    status = await message.answer("Building full video description and rendering smooth MP4...")
    completed = False
    try:
        storyboard = await build_storyboard(prompt, len(photos), target_seconds=target_seconds)
        full_desc = format_full_description(storyboard, prompt)

        for chunk_start in range(0, len(full_desc), 3900):
            await message.answer(full_desc[chunk_start : chunk_start + 3900])

        await status.edit_text("Rendering video segments with ffmpeg...")
        video_path = await render_storyboard(photos, storyboard, out_dir=os.path.join("work", f"u_{uid}"))

        size_mb = os.path.getsize(video_path) / (1024 * 1024)
        if size_mb > 49.5:
            await message.answer(
                f"Rendered video is {size_mb:.1f} MB, which exceeds Telegram's ~50 MB bot upload limit. "
                "Try a shorter duration or fewer photos."
            )
        else:
            await message.answer_video(
                FSInputFile(video_path),
                caption=storyboard.get("summary", "Here is your generated video.")[:1020],
            )
        completed = True
        await status.delete()
    except Exception as exc:
        await status.edit_text(f"Could not finish rendering: {exc}")
    finally:
        if completed:
            shutil.rmtree(os.path.join("work", f"u_{uid}"), ignore_errors=True)
            USER_PHOTOS[uid] = []


async def start_health_server() -> web.AppRunner:
    async def health(request: web.Request) -> web.Response:
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner


async def main() -> None:
    runner = await start_health_server()
    bot = Bot(token=BOT_TOKEN)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())


