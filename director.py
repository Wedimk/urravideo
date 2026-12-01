import json
import os
import re
import aiohttp


SYSTEM_PROMPT = """
You are an expert video editor and visual director.
Given a user's prompt, photo count (0 if text-only), and target duration (up to 300 seconds):
1. Write a clear, natural full-text description of the finished video.
2. Produce a JSON object with keys:
   - "summary": string
   - "target_seconds": integer (max 300)
   - "fps": 30
   - "resolution": "1280x720"
   - "scenes": list of {"photo_index": int, "duration": float, "motion": "zoom_in"|"zoom_out"|"pan_left"|"pan_right", "caption": string}
Keep scene durations natural (e.g., 4s to 12s per scene, summed to target_seconds) and suitable for normal horizontal viewing.
Return ONLY valid JSON.
""".strip()


def _fallback_storyboard(prompt: str, photo_count: int, target_seconds: int) -> dict:
    has_photos = photo_count > 0
    num_scenes = photo_count if has_photos else max(3, min(12, target_seconds // 8 or 3))
    per_scene = round(max(2.0, target_seconds / num_scenes), 2)
    motions = ["zoom_in", "pan_right", "zoom_out", "pan_left"]
    scenes = [
        {
            "photo_index": (i % photo_count) if has_photos else 0,
            "duration": per_scene,
            "motion": motions[i % len(motions)],
            "caption": f"Scene {i + 1}: {prompt}",
        }
        for i in range(num_scenes)
    ]
    source_desc = f"{photo_count} photo(s)" if has_photos else "text prompt only"
    return {
        "summary": f"Horizontal {target_seconds}s video ({source_desc}) guided by: {prompt}",
        "target_seconds": target_seconds,
        "fps": 30,
        "resolution": "1280x720",
        "scenes": scenes,
    }


def _extract_json(raw_text: str) -> dict:
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


async def build_storyboard(prompt: str, photo_count: int, target_seconds: int = 60) -> dict:
    clamped_seconds = max(10, min(300, int(target_seconds)))
    safe_photos = max(0, int(photo_count))
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()

    if not api_key:
        return _fallback_storyboard(prompt, safe_photos, clamped_seconds)

    models = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    user_msg = (
        f"{SYSTEM_PROMPT}\n\n"
        f"User prompt: {prompt}\n"
        f"Photo count: {safe_photos}\n"
        f"Target duration (seconds): {clamped_seconds}"
    )

    async with aiohttp.ClientSession() as session:
        for model in models:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent?key={api_key}"
            )
            payload = {"contents": [{"parts": [{"text": user_msg}]}]}
            try:
                async with session.post(url, json=payload, timeout=45) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()
                    candidates = data.get("candidates") or []
                    parts = ((candidates[0].get("content") or {}).get("parts")) or []
                    raw_text = (parts[0].get("text") or "").strip()
                    if not raw_text:
                        continue
                    parsed = _extract_json(raw_text)
                    if isinstance(parsed, dict) and parsed.get("scenes"):
                        parsed.setdefault("summary", f"Horizontal {clamped_seconds}s video: {prompt}")
                        parsed.setdefault("target_seconds", clamped_seconds)
                        parsed.setdefault("fps", 30)
                        parsed.setdefault("resolution", "1280x720")
                        return parsed
            except Exception:
                continue

    return _fallback_storyboard(prompt, safe_photos, clamped_seconds)
