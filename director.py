import json
import os
import aiohttp


SYSTEM_PROMPT = """
You are an expert video editor and visual director.
Given a user's rough idea, photo count, and target duration (up to 300 seconds):
1. Write a clear, natural full-text description of the finished video.
2. Produce a JSON object with keys:
   - "summary": string
   - "target_seconds": integer (max 300)
   - "fps": 30
   - "resolution": "1280x720"
   - "scenes": list of {"photo_index": int, "duration": float, "motion": "zoom_in"|"zoom_out"|"pan_left"|"pan_right", "caption": string}
Ensure scene durations sum closely to target_seconds and stay smooth and natural.
Return ONLY valid JSON.
""".strip()


async def build_storyboard(prompt: str, photo_count: int, target_seconds: int = 60) -> dict:
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY").strip()
    clamped_seconds = max(10, min(300, int(target_seconds)))
    safe_photos = max(1, int(photo_count))

    if not api_key:
        per_scene = round(clamped_seconds / safe_photos, 2)
        motions = ["zoom_in", "pan_right", "zoom_out", "pan_left"]
        scenes = [
            {
                "photo_index": i,
                "duration": per_scene,
                "motion": motions[i % len(motions)],
                "caption": f"Scene {i + 1}: {prompt}",
            }
            for i in range(safe_photos)
        ]
        return {
            "summary": f"Natural {clamped_seconds}s edit of {safe_photos} photo(s) guided by: {prompt}",
            "target_seconds": clamped_seconds,
            "fps": 30,
            "resolution": "1280x720",
            "scenes": scenes,
        }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-3.8-flash:generateContent?key=REDACTED"
    )
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": (
                            f"{SYSTEM_PROMPT}\n\n"
                            f"User prompt: {prompt}\n"
                            f"Photo count: {safe_photos}\n"
                            f"Target duration (seconds): {clamped_seconds}"
                        )
                    }
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload, timeout=60) as resp:
            resp.raise_for_status()
            data = await resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(raw_text)
