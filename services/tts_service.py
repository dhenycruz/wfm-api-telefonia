"""
Síntese neural de voz em PT-BR (edge-tts) e conversão/mixagem WAV para Asterisk.
Executa edge-tts e ffmpeg em subprocessos isolados para evitar conflitos com gevent.monkey.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Optional

ALLOWED_TTS_VOICES = {
    "pt-BR-FranciscaNeural": "Francisca (Feminina · Natural)",
    "pt-BR-AntonioNeural": "Antonio (Masculina · Natural)",
}
DEFAULT_TTS_VOICE = "pt-BR-FranciscaNeural"


def find_ffmpeg_binary() -> Optional[str]:
    system_bin = shutil.which("ffmpeg")
    if system_bin:
        return system_bin
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _run_ffmpeg(args: list[str], timeout: int = 45) -> None:
    ffmpeg_bin = find_ffmpeg_binary()
    if not ffmpeg_bin:
        raise RuntimeError("Binário ffmpeg não disponível no servidor para conversão de áudio.")
    proc = subprocess.run(
        [ffmpeg_bin, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="ignore").strip().splitlines()[-1:] or ["erro ffmpeg"]
        raise RuntimeError(f"Falha ao converter áudio com ffmpeg: {err_msg[0]}")


def _is_valid_asterisk_wav(raw_bytes: bytes) -> bool:
    import io

    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as w:
            return (
                w.getnchannels() == 1
                and w.getsampwidth() == 2
                and w.getframerate() in (8000, 16000)
                and w.getnframes() > 0
            )
    except Exception:
        return False


def convert_audio_bytes_to_asterisk_wav(raw_bytes: bytes, source_filename: str = "upload.audio") -> bytes:
    """Normaliza qualquer upload (WAV, MP3, OGG, M4A) para WAV PCM 16-bit Mono 8000 Hz."""
    if not raw_bytes or len(raw_bytes) <= 44:
        raise ValueError("Arquivo de áudio vazio ou inválido.")
    if len(raw_bytes) > 15 * 1024 * 1024:
        raise ValueError("Arquivo excede o limite de 15 MB.")

    if _is_valid_asterisk_wav(raw_bytes):
        return raw_bytes

    suffix = Path(source_filename or "audio.bin").suffix.lower()
    if not suffix or len(suffix) > 8:
        suffix = ".bin"

    with tempfile.TemporaryDirectory() as tmp_dir:
        in_path = Path(tmp_dir) / f"input{suffix}"
        out_path = Path(tmp_dir) / "output.wav"
        in_path.write_bytes(raw_bytes)
        try:
            _run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(in_path),
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-acodec",
                    "pcm_s16le",
                    str(out_path),
                ]
            )
        except Exception as exc:
            raise ValueError(
                f"Não foi possível converter o áudio para formato Asterisk (WAV PCM 8 kHz Mono): {exc}"
            ) from exc

        converted = out_path.read_bytes()
        if not _is_valid_asterisk_wav(converted):
            raise ValueError("O arquivo convertido não gerou um WAV PCM 8 kHz Mono válido.")
        return converted


def _wav_duration_seconds(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as w:
        rate = w.getframerate()
        frames = w.getnframes()
        return (frames / float(rate)) if rate > 0 else 0.0


def synthesize_speech_wav(
    text: str,
    target_wav: Path,
    voice: str = DEFAULT_TTS_VOICE,
    rate: str = "-3%",
    background_music_wav: Optional[Path] = None,
    music_volume: float = 0.13,
) -> Path:
    """Sintetiza texto em voz neural PT-BR (8 kHz Mono PCM), opcionalmente com trilha musical suave."""
    clean_text = " ".join(str(text or "").split())
    if not clean_text:
        raise ValueError("Informe o texto da locução para gerar o áudio.")

    chosen_voice = voice if voice in ALLOWED_TTS_VOICES else DEFAULT_TTS_VOICE

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        mp3_path = tmp_root / "tts.mp3"
        voice_wav = tmp_root / "voice_8k.wav"
        mixed_wav = tmp_root / "final_8k.wav"

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "edge_tts",
                "--voice",
                chosen_voice,
                "--rate",
                rate,
                "--text",
                clean_text,
                "--write-media",
                str(mp3_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=35,
        )
        if proc.returncode != 0 or not mp3_path.is_file() or mp3_path.stat().st_size <= 0:
            err = proc.stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"Falha ao sintetizar voz neural ({chosen_voice}): {err or 'sem resposta'}")

        _run_ffmpeg(
            [
                "-y",
                "-i",
                str(mp3_path),
                "-ac",
                "1",
                "-ar",
                "8000",
                "-acodec",
                "pcm_s16le",
                str(voice_wav),
            ]
        )

        if background_music_wav and background_music_wav.is_file() and background_music_wav.stat().st_size > 44:
            voice_dur = _wav_duration_seconds(voice_wav)
            lead_ms = 800
            tail_s = 1.0
            fade_out_start = max(0.8, (lead_ms / 1000.0) + voice_dur)
            safe_vol = max(0.03, min(0.35, float(music_volume)))
            filter_graph = (
                f"[0:a]aresample=8000,pan=mono|c0=c0,adelay={lead_ms}|{lead_ms},apad=pad_dur={tail_s}[v];"
                f"[1:a]aresample=8000,pan=mono|c0=c0,volume={safe_vol:.3f},"
                f"afade=t=in:st=0:d=0.7,afade=t=out:st={fade_out_start:.2f}:d={tail_s:.2f}[m];"
                f"[v][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"alimiter=limit=0.95[out]"
            )
            _run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(voice_wav),
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(background_music_wav),
                    "-filter_complex",
                    filter_graph,
                    "-map",
                    "[out]",
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-acodec",
                    "pcm_s16le",
                    str(mixed_wav),
                ],
                timeout=45,
            )
            final_bytes = mixed_wav.read_bytes()
        else:
            final_bytes = voice_wav.read_bytes()

        target_wav.parent.mkdir(parents=True, exist_ok=True)
        target_wav.write_bytes(final_bytes)
        try:
            os.chmod(target_wav, 0o644)
        except OSError:
            pass
        return target_wav
