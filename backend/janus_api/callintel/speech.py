"""Speech to text for call recordings, with the company's own AI key.

- The model is picked from the keys the company saved: Groq → whisper-large-v3-turbo (free keys
  have it), OpenAI → whisper-1 (it gives timestamps, so a click on a line can seek the audio).
  Any other provider has no speech-to-text Janus can use: the call says so and how to fix it.
- The language is detected by the model unless the company chose one, and the words are kept as
  they were spoken: Hindi stays Hindi, Hinglish stays Hinglish. Nothing is translated.
- With ffmpeg on the server, audio is turned into small mono pieces (ten minutes each), and a
  two-channel recording is split into its channels first, so each side is transcribed on its own
  and the speakers are known (not guessed). Without ffmpeg, a file up to 24 MB is sent whole.
"""

import asyncio
import difflib
import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai import gateway
from janus_api.ai.models import AICredential
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher

# Tests set these to None to take the path of a server without ffmpeg.
FFMPEG: str | None = shutil.which("ffmpeg")
FFPROBE: str | None = shutil.which("ffprobe")
PIECE_SECONDS = 600
FEATURE = "call_transcribe"
MODELS = {"groq": "whisper-large-v3-turbo", "openai": "whisper-1"}
NO_SPEECH = (
    "Your AI key's provider has no speech-to-text. Add a Groq key (free) or an OpenAI key in "
    "Settings → AI, then transcribe again."
)
NO_KEY = (
    "No AI key yet. Add a Groq key (free) or an OpenAI key in Settings → AI, then transcribe again."
)


@dataclass
class SpeechChoice:
    credential: AICredential
    key: str
    model: str


async def speech_choice(db: AsyncSession) -> tuple[SpeechChoice | None, str | None]:
    """The key and model for speech, or None and why (no key, or no provider with speech)."""
    rows = list(
        (
            await db.scalars(
                select(AICredential).where(AICredential.enabled).order_by(AICredential.id)
            )
        ).all()
    )
    for provider in ("groq", "openai"):
        for row in rows:
            if row.provider != provider:
                continue
            try:
                key = cipher().decrypt(row.secret_encrypted.encode()).decode()
            except InvalidToken:
                continue
            return SpeechChoice(row, key, MODELS[provider]), None
    return None, (NO_SPEECH if rows else NO_KEY)


async def _run(*args: str) -> tuple[int, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
    except TimeoutError:
        proc.kill()
        raise
    return proc.returncode or 0, out


async def probe(path: str) -> tuple[float | None, int | None]:
    """(seconds, channels) of an audio file, when ffprobe can read it."""
    if not FFPROBE:
        return None, None
    code, out = await _run(
        FFPROBE,
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=channels:format=duration",
        "-of",
        "default=nw=1",
        path,
    )
    if code != 0:
        return None, None
    seconds: float | None = None
    channels: int | None = None
    for line in out.decode(errors="ignore").splitlines():
        name, _, value = line.partition("=")
        try:
            if name == "duration":
                seconds = float(value)
            elif name == "channels":
                channels = int(value)
        except ValueError:
            continue
    return seconds, channels


async def pieces(path: str, workdir: str, channel: int | None) -> list[tuple[float, bytes]]:
    """Mono 16 kHz pieces of the audio (one channel of it, when asked), with where each starts."""
    assert FFMPEG
    pattern = os.path.join(workdir, f"c{channel if channel is not None else 'm'}_%03d.mp3")
    mix = ["-af", f"pan=mono|c0=c{channel}"] if channel is not None else ["-ac", "1"]
    code, _ = await _run(
        FFMPEG,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-i",
        path,
        *mix,
        "-ar",
        "16000",
        "-b:a",
        "32k",
        "-f",
        "segment",
        "-segment_time",
        str(PIECE_SECONDS),
        pattern,
    )
    if code != 0:
        raise ApiError("audio_unreadable", "The recording could not be read as audio.", 422)
    prefix = os.path.basename(pattern).split("%")[0]
    names = sorted(n for n in os.listdir(workdir) if n.startswith(prefix))
    out: list[tuple[float, bytes]] = []
    for index, name in enumerate(names):
        with open(os.path.join(workdir, name), "rb") as handle:
            out.append((float(index * PIECE_SECONDS), handle.read()))
    return out


async def voiced(path: str, channel: int) -> list[tuple[float, float]] | None:
    """Where one channel of a call has sound, from ffmpeg's silence detector. On a two-channel
    call each side is silent while the other talks; Whisper's times run across that silence
    (worse in Hindi), so segments are cut to these stretches before talk time is counted."""
    if not FFMPEG:
        return None
    proc = await asyncio.create_subprocess_exec(
        FFMPEG,
        "-nostdin",
        "-v",
        "info",
        "-i",
        path,
        "-af",
        f"pan=mono|c0=c{channel},silencedetect=noise=-35dB:d=0.35",
        "-f",
        "null",
        "-",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=300)
    except TimeoutError:
        proc.kill()
        return None
    if proc.returncode:
        return None
    seconds, _ = await probe(path)
    quiet: list[tuple[float, float]] = []
    began: float | None = None
    for line in err.decode(errors="ignore").splitlines():
        if "silence_start:" in line:
            try:
                began = float(line.split("silence_start:")[1].split()[0])
            except (ValueError, IndexError):
                began = None
        elif "silence_end:" in line and began is not None:
            try:
                quiet.append((began, float(line.split("silence_end:")[1].split()[0])))
            except (ValueError, IndexError):
                pass
            began = None
    end = seconds or (quiet[-1][1] if quiet else 0.0)
    if began is not None:
        quiet.append((began, end))
    sound: list[tuple[float, float]] = []
    at = 0.0
    for q_start, q_end in quiet:
        if q_start > at:
            sound.append((at, q_start))
        at = max(at, q_end)
    if end > at:
        sound.append((at, end))
    return sound


def fit(segments: list[dict[str, Any]], sound: list[tuple[float, float]] | None) -> None:
    """Cut each segment to the sound inside it (in place). A segment with no sound at all keeps
    its times: the detector may have missed quiet speech, and dropping words is worse."""
    if not sound:
        return
    for seg in segments:
        inside = [(max(a, seg["start"]), min(b, seg["end"])) for a, b in sound]
        inside = [(a, b) for a, b in inside if b - a > 0.05]
        if inside:
            seg["start"], seg["end"] = round(inside[0][0], 2), round(inside[-1][1], 2)


def _same_words(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    """Whether two channels carry the same speech (a provider that copies mono to stereo)."""
    left = " ".join(s["text"] for s in a)[:4000]
    right = " ".join(s["text"] for s in b)[:4000]
    if not left or not right:
        return False
    return difflib.SequenceMatcher(None, left, right).ratio() > 0.8


@dataclass
class Heard:
    segments: list[dict[str, Any]]
    language: str | None
    channels: int | None
    seconds: float | None
    # "channels" when each side had its own channel (speaker S1/S2 set), else None.
    method: str | None


async def _transcribe(
    choice: SpeechChoice,
    parts: list[tuple[float, bytes]],
    language: str | None,
    prompt: str,
    speaker: str | None,
    name: str,
) -> tuple[list[dict[str, Any]], str | None]:
    found: list[dict[str, Any]] = []
    spoken: str | None = None
    for offset, audio in parts:
        heard = await gateway.transcribe(
            choice.credential,
            choice.key,
            choice.model,
            audio,
            name,
            feature=FEATURE,
            language=language,
            prompt=prompt,
        )
        spoken = spoken or heard.language
        for seg in heard.segments:
            found.append(
                {
                    "start": round(seg["start"] + offset, 2),
                    "end": round(seg["end"] + offset, 2),
                    "text": seg["text"],
                    "speaker": speaker,
                }
            )
    return found, spoken


async def hear(
    choice: SpeechChoice, audio: bytes, mime: str, language: str | None, prompt: str
) -> Heard:
    """The recording's words with timestamps, by channel where it has two."""
    kinds = (("wav", "wav"), ("ogg", "ogg"), ("webm", "webm"), ("mp4", "m4a"))
    name = "call." + next((ext for word, ext in kinds if word in mime), "mp3")
    if not FFMPEG:
        if len(audio) > gateway.TRANSCRIBE_MAX_BYTES:
            raise ApiError(
                "audio_too_large",
                "The recording is over 24 MB and this server has no ffmpeg to cut it into "
                "pieces. Ask your administrator to install ffmpeg.",
                422,
            )
        segments, spoken = await _transcribe(choice, [(0.0, audio)], language, prompt, None, name)
        return Heard(segments, spoken, None, None, None)
    with tempfile.TemporaryDirectory(prefix="janus-call-") as workdir:
        source = os.path.join(workdir, "source")
        with open(source, "wb") as handle:
            handle.write(audio)
        seconds, channels = await probe(source)
        if channels == 2:
            first, spoken = await _transcribe(
                choice, await pieces(source, workdir, 0), language, prompt, "S1", "call.mp3"
            )
            second, other = await _transcribe(
                choice, await pieces(source, workdir, 1), language, prompt, "S2", "call.mp3"
            )
            fit(first, await voiced(source, 0))
            fit(second, await voiced(source, 1))
            if not _same_words(first, second):
                both = sorted(first + second, key=lambda s: (s["start"], s["end"]))
                return Heard(both, spoken or other, 2, seconds, "channels")
            for seg in first:
                seg["speaker"] = None
            return Heard(first, spoken, 2, seconds, None)
        segments, spoken = await _transcribe(
            choice, await pieces(source, workdir, None), language, prompt, None, "call.mp3"
        )
        return Heard(segments, spoken, channels, seconds, None)
