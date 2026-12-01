import asyncio
import os
import shutil
import urllib.parse
import uuid
import aiohttp


def _motion_filter(motion: str, duration: float, width: int = 1280, height: int = 720, fps: int = 24) -> str:
    frames = max(1, int(duration * fps))
    if motion == "zoom_out":
        z_expr = f"if(eq(on,1),1.12,max(1.0,zoom-0.12/{frames}))"
    elif motion in ("pan_left", "pan_right"):
        z_expr = "1.10"
    else:
        z_expr = f"min(1.12,1+0.12*(on/{frames}))"

    if motion == "pan_left":
        x_expr = f"(iw-iw/zoom)*(1-(on/{frames}))"
    elif motion == "pan_right":
        x_expr = f"(iw-iw/zoom)*(on/{frames})"
    else:
        x_expr = "(iw-iw/zoom)/2"

    y_expr = "(ih-ih/zoom)/2"

    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )


async def _try_pollinations_video(prompt: str, duration: float, out_mp4: str) -> bool:
    api_key = (os.environ.get("POLLINATIONS_API_KEY") or "").strip()
    if not api_key:
        return False

    encoded = urllib.parse.quote(f"horizontal 16:9 widescreen cinematic video, {prompt}", safe="")
    clip_dur = max(3, min(8, int(round(duration))))
    url = f"https://gen.pollinations.ai/video/{encoded}?duration={clip_dur}&aspectRatio=16:9&key={api_key}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=90) as resp:
                if resp.status != 200:
                    return False
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "video" not in ctype and "octet-stream" not in ctype:
                    return False
                data = await resp.read()
                if len(data) < 50_000:
                    return False
                with open(out_mp4, "wb") as f:
                    f.write(data)
                return True
    except Exception:
        return False


async def _try_pollinations_image(prompt: str, out_jpg: str, width: int = 1280, height: int = 720) -> bool:
    api_key = (os.environ.get("POLLINATIONS_API_KEY") or "").strip()
    if not api_key:
        return False

    encoded = urllib.parse.quote(f"horizontal 16:9 widescreen scene, {prompt}", safe="")
    url = f"https://gen.pollinations.ai/image/{encoded}?width={width}&height={height}&nologo=true&key={api_key}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=60) as resp:
                if resp.status != 200:
                    return False
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "image" not in ctype and "octet-stream" not in ctype:
                    return False
                data = await resp.read()
                if len(data) < 10_000:
                    return False
                with open(out_jpg, "wb") as f:
                    f.write(data)
                return True
    except Exception:
        return False


async def _try_pollinations_audio(prompt: str, out_mp3: str) -> bool:
    api_key = (os.environ.get("POLLINATIONS_API_KEY") or "").strip()
    if not api_key:
        return False

    encoded = urllib.parse.quote(prompt[:400], safe="")
    url = f"https://gen.pollinations.ai/audio/{encoded}?key={api_key}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=60) as resp:
                if resp.status != 200:
                    return False
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "audio" not in ctype and "mpeg" not in ctype and "octet-stream" not in ctype:
                    return False
                data = await resp.read()
                if len(data) < 10_000:
                    return False
                with open(out_mp3, "wb") as f:
                    f.write(data)
                return True
    except Exception:
        return False


async def _run_cmd(cmd: list[str]) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode(errors="ignore").strip() or "FFmpeg command failed")


async def _render_segment(
    photo_path: str | None,
    caption: str,
    motion: str,
    dur: float,
    seg_path: str,
    width: int,
    height: int,
    fps: int,
) -> str:
    norm_vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
        f"fps={fps},format=yuv420p"
    )

    if not photo_path:
        ai_ok = await _try_pollinations_video(caption, dur, seg_path)
        if ai_ok:
            norm_path = seg_path.replace(".mp4", "_norm.mp4")
            await _run_cmd([
                "ffmpeg", "-y", "-threads", "1", "-stream_loop", "-1", "-i", seg_path,
                "-t", f"{dur:.2f}",
                "-vf", norm_vf,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                "-an", "-pix_fmt", "yuv420p", "-movflags", "+faststart", norm_path,
            ])
            shutil.move(norm_path, seg_path)
            return seg_path

        gen_img = seg_path.replace(".mp4", "_scene.jpg")
        if await _try_pollinations_image(caption, gen_img, width=width, height=height):
            photo_path = gen_img

    if photo_path and os.path.exists(photo_path):
        src_args = ["-loop", "1", "-i", photo_path]
        vf = _motion_filter(motion, dur, width, height, fps)
    else:
        src_args = ["-f", "lavfi", "-i", f"color=c=#101827:s={width}x{height}:r={fps}"]
        vf = "format=yuv420p"

    await _run_cmd([
        "ffmpeg", "-y", "-threads", "1", *src_args,
        "-t", f"{dur:.2f}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-an", "-pix_fmt", "yuv420p", "-movflags", "+faststart", seg_path,
    ])
    if photo_path and photo_path.endswith("_scene.jpg") and os.path.exists(photo_path):
        os.remove(photo_path)
    return seg_path


async def render_storyboard(photo_paths: list[str], storyboard: dict, out_dir: str = "work") -> str:
    os.makedirs(out_dir, exist_ok=True)
    job_id = uuid.uuid4().hex[:8]
    fps = min(24, int(storyboard.get("fps", 24)))
    width, height = 1280, 720

    scenes = storyboard.get("scenes", []) or [{"photo_index": 0, "duration": 8.0, "motion": "zoom_in", "caption": "Scene"}]
    has_photos = len(photo_paths) > 0

    segment_files: list[str] = []
    for idx, scene in enumerate(scenes):
        p_path = photo_paths[int(scene.get("photo_index", 0)) % len(photo_paths)] if has_photos else None
        dur = max(2.0, float(scene.get("duration", 4.0)))
        motion = scene.get("motion", "zoom_in")
        caption = str(scene.get("caption", ""))
        seg_path = os.path.join(out_dir, f"{job_id}_seg_{idx:03d}.mp4")
        rendered = await _render_segment(p_path, caption, motion, dur, seg_path, width, height, fps)
        segment_files.append(rendered)

    concat_list = os.path.join(out_dir, f"{job_id}_list.txt")
    with open(concat_list, "w", encoding="utf-8") as f:
        for seg in segment_files:
            f.write(f"file '{os.path.abspath(seg)}'\n")

    merged_video = os.path.join(out_dir, f"{job_id}_merged.mp4")
    await _run_cmd([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
        "-c:v", "copy", "-movflags", "+faststart", merged_video,
    ])

    for seg in segment_files:
        if os.path.exists(seg):
            os.remove(seg)

    final_path = os.path.join(out_dir, f"{job_id}_final.mp4")
    audio_path: str | None = None
    bg_music = (os.environ.get("BG_MUSIC_PATH") or "").strip()
    if bg_music and os.path.exists(bg_music):
        audio_path = bg_music
    else:
        gen_audio = os.path.join(out_dir, f"{job_id}_audio.mp3")
        track_prompt = str(storyboard.get("soundtrack_prompt") or storyboard.get("summary") or "cinematic background music")
        if await _try_pollinations_audio(track_prompt, gen_audio):
            audio_path = gen_audio

    if audio_path and os.path.exists(audio_path):
        await _run_cmd([
            "ffmpeg", "-y", "-threads", "1", "-i", merged_video, "-stream_loop", "-1", "-i", audio_path,
            "-shortest", "-c:v", "copy", "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart", final_path,
        ])
        if os.path.exists(merged_video):
            os.remove(merged_video)
        if audio_path == gen_audio and os.path.exists(gen_audio):
            os.remove(gen_audio)
    else:
        shutil.move(merged_video, final_path)

    return final_path
