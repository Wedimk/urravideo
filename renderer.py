import asyncio
import os
import shutil
import urllib.parse
import uuid
import aiohttp


def _motion_filter(motion: str, duration: float, width: int = 1280, height: int = 720, fps: int = 30) -> str:
    frames = max(1, int(duration * fps))
    if motion == "zoom_out":
        z_expr = f"if(eq(on,1),1.14,max(1.0,zoom-0.14/{frames}))"
    elif motion in ("pan_left", "pan_right"):
        z_expr = "1.10"
    else:
        z_expr = f"min(1.14,1+0.14*(on/{frames}))"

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

    encoded = urllib.parse.quote(f"horizontal 16:9 widescreen video, {prompt}", safe="")
    clip_dur = max(3, min(10, int(round(duration))))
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
    if not photo_path:
        ai_ok = await _try_pollinations_video(caption, dur, seg_path)
        if ai_ok:
            norm_path = seg_path.replace(".mp4", "_norm.mp4")
            await _run_cmd([
                "ffmpeg", "-y", "-i", seg_path,
                "-t", f"{dur:.2f}",
                "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,fps={fps},format=yuv420p",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-an", "-pix_fmt", "yuv420p", "-movflags", "+faststart", norm_path,
            ])
            shutil.move(norm_path, seg_path)
            return seg_path

    # Fast horizontal visual fallback (photo motion or smooth atmospheric canvas)
    if photo_path and os.path.exists(photo_path):
        src_args = ["-loop", "1", "-i", photo_path]
        vf = _motion_filter(motion, dur, width, height, fps)
    else:
        src_args = ["-f", "lavfi", "-i", f"color=c=#141b2d:s={width}x{height}:r={fps}"]
        vf = f"format=yuv420p"

    await _run_cmd([
        "ffmpeg", "-y", *src_args,
        "-t", f"{dur:.2f}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
        "-an", "-pix_fmt", "yuv420p", "-movflags", "+faststart", seg_path,
    ])
    return seg_path


async def render_storyboard(photo_paths: list[str], storyboard: dict, out_dir: str = "work") -> str:
    os.makedirs(out_dir, exist_ok=True)
    job_id = uuid.uuid4().hex[:8]
    fps = int(storyboard.get("fps", 30))
    width, height = 1280, 720
    res = str(storyboard.get("resolution", "1280x720"))
    if "1920x1080" in res:
        width, height = 1920, 1080

    scenes = storyboard.get("scenes", []) or [{"photo_index": 0, "duration": 10.0, "motion": "zoom_in", "caption": "Video"}]
    has_photos = len(photo_paths) > 0

    # Render segments concurrently in batches of 3 for speed without starving CPU/RAM
    segment_files: list[str] = []
    batch_size = 3
    for start_idx in range(0, len(scenes), batch_size):
        batch = scenes[start_idx : start_idx + batch_size]
        tasks = []
        for offset, scene in enumerate(batch):
            idx = start_idx + offset
            p_path = photo_paths[int(scene.get("photo_index", 0)) % len(photo_paths)] if has_photos else None
            dur = max(2.0, float(scene.get("duration", 4.0)))
            motion = scene.get("motion", "zoom_in")
            caption = str(scene.get("caption", ""))
            seg_path = os.path.join(out_dir, f"{job_id}_seg_{idx:03d}.mp4")
            tasks.append(_render_segment(p_path, caption, motion, dur, seg_path, width, height, fps))
        rendered = await asyncio.gather(*tasks)
        segment_files.extend(rendered)

    concat_list = os.path.join(out_dir, f"{job_id}_list.txt")
    with open(concat_list, "w", encoding="utf-8") as f:
        for seg in segment_files:
            f.write(f"file '{os.path.abspath(seg)}'\n")

    merged_video = os.path.join(out_dir, f"{job_id}_merged.mp4")
    await _run_cmd([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
        "-c:v", "copy", "-movflags", "+faststart", merged_video,
    ])

    final_path = os.path.join(out_dir, f"{job_id}_final.mp4")
    bg_music = (os.environ.get("BG_MUSIC_PATH") or "").strip()
    if bg_music and os.path.exists(bg_music):
        await _run_cmd([
            "ffmpeg", "-y", "-i", merged_video, "-stream_loop", "-1", "-i", bg_music,
            "-shortest", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", final_path,
        ])
    else:
        shutil.move(merged_video, final_path)

    return final_path
