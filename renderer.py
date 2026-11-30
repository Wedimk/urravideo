import asyncio
import os
import uuid


def _motion_filter(motion: str, duration: float, width: int = 1280, height: int = 720, fps: int = 30) -> str:
    frames = max(1, int(duration * fps))
    if motion == "zoom_out":
        z_expr = f"if(eq(on,1),1.15,max(1.0,zoom-0.15/{frames}))"
    elif motion in ("pan_left", "pan_right"):
        z_expr = "1.12"
    else:
        z_expr = f"min(1.15,1+0.15*(on/{frames}))"

    if motion == "pan_left":
        x_expr = f"(iw-iw/zoom)*(1-(on/{frames}))"
    elif motion == "pan_right":
        x_expr = f"(iw-iw/zoom)*(on/{frames})"
    else:
        x_expr = "(iw-iw/zoom)/2"

    y_expr = "(ih-ih/zoom)/2"

    return (
        f"scale=1920:1080:force_original_aspect_ratio=decrease,"
        f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )


async def render_storyboard(photo_paths: list[str], storyboard: dict, out_dir: str = "work") -> str:
    os.makedirs(out_dir, exist_ok=True)
    job_id = uuid.uuid4().hex[:8]
    fps = int(storyboard.get("fps", 30))
    segment_files = []

    for idx, scene in enumerate(storyboard.get("scenes", [])):
        p_idx = int(scene.get("photo_index", 0)) % len(photo_paths)
        dur = max(2.0, float(scene.get("duration", 4.0)))
        motion = scene.get("motion", "zoom_in")
        seg_path = os.path.join(out_dir, f"{job_id}_seg_{idx}.mp4")
        vf = _motion_filter(motion, dur, 1280, 720, fps)

        cmd = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            photo_paths[p_idx],
            "-t",
            f"{dur:.2f}",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            seg_path,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg segment failed: {stderr.decode(errors='ignore')}")
        segment_files.append(seg_path)

    concat_list = os.path.join(out_dir, f"{job_id}_list.txt")
    with open(concat_list, "w", encoding="utf-8") as f:
        for seg in segment_files:
            f.write(f"file '{os.path.abspath(seg)}'\n")

    final_path = os.path.join(out_dir, f"{job_id}_final.mp4")
    concat_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        concat_list,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "24",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        final_path,
    ]
    proc = await asyncio.create_subprocess_exec(
        *concat_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg concat failed: {stderr.decode(errors='ignore')}")

    return final_path
