from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class FFmpegRenderError(RuntimeError):
    """Raised when controlled FFmpeg synthesis fails."""


@dataclass(frozen=True, slots=True)
class ShotRenderSpec:
    order_index: int
    duration_sec: float
    motion_mode: str  # static | ken_burns_2_5d | i2v
    camera_movement: str
    subtitle_text: str
    image_path: Path | None = None
    video_path: Path | None = None
    tts_audio_path: Path | None = None


def _ensure_ffmpeg() -> str:
    binary = shutil.which("ffmpeg")
    if not binary:
        raise FFmpegRenderError("未在本机 PATH 中找到 ffmpeg，请安装后重试。")
    return binary


def _run_ffmpeg(args: list[str], *, timeout_sec: int = 120) -> None:
    binary = _ensure_ffmpeg()
    cmd = [binary, "-y", "-hide_banner", "-loglevel", "error", *args]
    result = subprocess.run(
        cmd,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise FFmpegRenderError(f"FFmpeg 渲染失败（exit={result.returncode}）：{err[:400]}")


def _ken_burns_filter(camera_movement: str, frames: int, fps: int = 24) -> str:
    move = (camera_movement or "zoom_in").lower()
    if "zoom_out" in move:
        zoom_expr = f"max(1.0,1.18-0.18*on/{max(1, frames)})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif "pan_right" in move:
        zoom_expr = "1.12"
        x_expr = f"(iw-iw/zoom)*on/{max(1, frames)}"
        y_expr = "ih/2-(ih/zoom/2)"
    elif "pan_left" in move:
        zoom_expr = "1.12"
        x_expr = f"(iw-iw/zoom)*(1-on/{max(1, frames)})"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        zoom_expr = f"min(1.18,1.0+0.18*on/{max(1, frames)})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    return (
        f"scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
        f"zoompan=z='{zoom_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s=1280x720:fps={fps},"
        "format=yuv420p"
    )


def render_2_5d_clip(
    *,
    image_path: Path,
    output_path: Path,
    duration_sec: float,
    camera_movement: str = "zoom_in",
) -> None:
    fps = 24
    dur = max(0.8, min(duration_sec, 30.0))
    frames = max(fps, int(round(dur * fps)))
    vf = _ken_burns_filter(camera_movement, frames=frames, fps=fps)
    _run_ffmpeg(
        [
            "-i",
            str(image_path),
            "-vf",
            vf,
            "-t",
            f"{dur:.2f}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(output_path),
        ]
    )


def render_static_clip(
    *,
    image_path: Path,
    output_path: Path,
    duration_sec: float,
) -> None:
    dur = max(0.8, min(duration_sec, 30.0))
    _run_ffmpeg(
        [
            "-loop",
            "1",
            "-i",
            str(image_path),
            "-t",
            f"{dur:.2f}",
            "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-r",
            "24",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(output_path),
        ]
    )


def render_bytes_to_mp4_bytes(
    *,
    image_bytes: bytes,
    duration_sec: float = 2.0,
    camera_movement: str = "zoom_in",
) -> bytes:
    """Helper used by Mock I2V and 2.5D worker tasks to turn image bytes into real MP4 bytes."""
    with tempfile.TemporaryDirectory(prefix="comic_clip_") as tmp_dir:
        tmp = Path(tmp_dir)
        img = tmp / "input.png"
        out = tmp / "clip.mp4"
        img.write_bytes(image_bytes)
        render_2_5d_clip(
            image_path=img,
            output_path=out,
            duration_sec=duration_sec,
            camera_movement=camera_movement,
        )
        return out.read_bytes()


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_srt_content(specs: list[ShotRenderSpec]) -> str:
    lines: list[str] = []
    cursor = 0.0
    sub_idx = 1
    for spec in specs:
        start = cursor
        end = cursor + spec.duration_sec
        cursor = end
        text = (spec.subtitle_text or "").strip()
        if text:
            lines.append(str(sub_idx))
            lines.append(f"{_format_srt_timestamp(start)} --> {_format_srt_timestamp(end)}")
            lines.append(text)
            lines.append("")
            sub_idx += 1
    return "\n".join(lines)


def compose_episode_mp4(
    *,
    specs: list[ShotRenderSpec],
    output_path: Path,
    bgm_path: Path | None = None,
) -> tuple[float, str]:
    """Compose normalized shot clips + TTS + optional BGM + soft SRT track into final MP4."""
    if not specs:
        raise FFmpegRenderError("没有可合成的分镜素材。")

    with tempfile.TemporaryDirectory(prefix="comic_render_") as tmp_dir:
        tmp = Path(tmp_dir)
        segment_paths: list[Path] = []
        total_duration = 0.0

        for idx, spec in enumerate(specs, start=1):
            dur = max(0.8, min(spec.duration_sec, 30.0))
            total_duration += dur
            raw_video = tmp / f"raw_{idx:03d}.mp4"

            if spec.video_path is not None and spec.video_path.is_file():
                _run_ffmpeg(
                    [
                        "-i",
                        str(spec.video_path),
                        "-t",
                        f"{dur:.2f}",
                        "-vf",
                        "scale=1280:720:force_original_aspect_ratio=decrease,"
                        "pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                        "-r",
                        "24",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-pix_fmt",
                        "yuv420p",
                        "-an",
                        str(raw_video),
                    ]
                )
            elif spec.image_path is not None and spec.image_path.is_file():
                if spec.motion_mode == "static":
                    render_static_clip(
                        image_path=spec.image_path,
                        output_path=raw_video,
                        duration_sec=dur,
                    )
                else:
                    render_2_5d_clip(
                        image_path=spec.image_path,
                        output_path=raw_video,
                        duration_sec=dur,
                        camera_movement=spec.camera_movement,
                    )
            else:
                raise FFmpegRenderError(f"第 {spec.order_index} 镜缺少可用图片或视频素材。")

            # Attach per-shot TTS audio or clean silence so concat has uniform audio streams
            seg_path = tmp / f"seg_{idx:03d}.mp4"
            if spec.tts_audio_path is not None and spec.tts_audio_path.is_file():
                _run_ffmpeg(
                    [
                        "-i",
                        str(raw_video),
                        "-i",
                        str(spec.tts_audio_path),
                        "-filter_complex",
                        f"[1:a]apad=whole_dur={dur:.2f},atrim=0:{dur:.2f}[aout]",
                        "-map",
                        "0:v:0",
                        "-map",
                        "[aout]",
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-ar",
                        "44100",
                        "-ac",
                        "2",
                        "-shortest",
                        str(seg_path),
                    ]
                )
            else:
                _run_ffmpeg(
                    [
                        "-i",
                        str(raw_video),
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-t",
                        f"{dur:.2f}",
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-ar",
                        "44100",
                        "-ac",
                        "2",
                        "-shortest",
                        str(seg_path),
                    ]
                )
            segment_paths.append(seg_path)

        concat_list = tmp / "concat.txt"
        concat_lines = [f"file '{p.as_posix()}'" for p in segment_paths]
        concat_list.write_text("\n".join(concat_lines), encoding="utf-8")

        merged_av = tmp / "merged_av.mp4"
        _run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ar",
                "44100",
                "-ac",
                "2",
                str(merged_av),
            ]
        )

        # Optional BGM mixing
        with_bgm = merged_av
        if bgm_path is not None and bgm_path.is_file():
            with_bgm = tmp / "with_bgm.mp4"
            _run_ffmpeg(
                [
                    "-i",
                    str(merged_av),
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(bgm_path),
                    "-filter_complex",
                    (
                        f"[1:a]atrim=0:{total_duration:.2f},volume=0.22[bgm];"
                        "[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
                    ),
                    "-map",
                    "0:v:0",
                    "-map",
                    "[aout]",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    str(with_bgm),
                ]
            )

        srt_text = build_srt_content(specs)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if srt_text.strip():
            srt_file = tmp / "subtitles.srt"
            srt_file.write_text(srt_text, encoding="utf-8")
            _run_ffmpeg(
                [
                    "-i",
                    str(with_bgm),
                    "-i",
                    str(srt_file),
                    "-map",
                    "0:v",
                    "-map",
                    "0:a",
                    "-map",
                    "1:s",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "copy",
                    "-c:s",
                    "mov_text",
                    "-movflags",
                    "+faststart",
                    str(output_path),
                ]
            )
        else:
            _run_ffmpeg(
                [
                    "-i",
                    str(with_bgm),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(output_path),
                ]
            )

    return round(total_duration, 2), srt_text
