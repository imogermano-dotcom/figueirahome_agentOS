import logging
import re
from xml.sax.saxutils import escape

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_BASE = "https://api.telnyx.com/v2"
_LANG = "pt-PT"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {settings.telnyx_api_key}",
        "Content-Type": "application/json",
    }


async def answer(call_control_id: str) -> None:
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{_BASE}/calls/{call_control_id}/actions/answer",
            headers=_headers(),
            json={},
        )
        if r.status_code >= 400:
            logger.error("Telnyx answer failed: %s %s", r.status_code, r.text)


_FIM_DE_FRASE = re.compile(r"(?<=[.!?])\s+")


def para_ssml(texto: str, pausa_ms: int = 180, ritmo: str = "") -> str:
    """O texto como SSML: pausa curta e fixa entre frases (a voz faz uma longa depois de cada ponto final). O ponto das
    frases do meio sai (a pausa é o `<break>`); `?` e `!` ficam, para a entoação. Escapa o texto (`&`, `<`, `>`)."""
    frases = [f.strip() for f in _FIM_DE_FRASE.split(texto.strip()) if f.strip()]
    partes = []
    for i, f in enumerate(frases):
        ultima = i == len(frases) - 1
        if not ultima and f.endswith("."):
            f = f[:-1]
        partes.append(escape(f))
    corpo = f'<break time="{max(0, int(pausa_ms))}ms"/>'.join(partes)
    if ritmo:
        corpo = f'<prosody rate="{escape(ritmo, {chr(34): "&quot;"})}">{corpo}</prosody>'
    return f"<speak>{corpo}</speak>"


async def speak(call_control_id: str, text: str) -> None:
    corpo = {"payload": text, "voice": settings.voz_tts, "language": _LANG}
    async with httpx.AsyncClient() as client:
        url = f"{_BASE}/calls/{call_control_id}/actions/speak"
        if settings.voz_ssml:
            r = await client.post(
                url, headers=_headers(),
                json={**corpo, "payload": para_ssml(text, settings.voz_pausa_ms, settings.voz_ritmo), "payload_type": "ssml"},
            )
            if r.status_code < 400:
                return
            # A chamada nunca fica muda: se a voz não aceita SSML, repete-se em texto simples.
            logger.error("Telnyx speak (SSML) failed, a repetir em texto: %s %s", r.status_code, r.text)
        r = await client.post(url, headers=_headers(), json=corpo)
        if r.status_code >= 400:
            logger.error("Telnyx speak failed: %s %s", r.status_code, r.text)


async def parar_fala(call_control_id: str) -> None:
    """Corta o TTS em curso (barge-in). ponytail: `playback_stop` pára o `speak`? Por confirmar numa chamada real;
    por isso o barge-in vem desligado (`VOZ_BARGE_IN`)."""
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{_BASE}/calls/{call_control_id}/actions/playback_stop",
            headers=_headers(),
            json={},
        )
        if r.status_code >= 400:
            logger.error("Telnyx playback_stop failed: %s %s", r.status_code, r.text)


async def stream_start(call_control_id: str) -> None:
    ws_url = (
        settings.app_base_url.replace("https://", "wss://").replace("http://", "ws://")
        + f"/ws/audio/{call_control_id}"
    )
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{_BASE}/calls/{call_control_id}/actions/streaming_start",
            headers=_headers(),
            json={"stream_url": ws_url, "stream_track": "inbound_track"},
        )
        if r.status_code >= 400:
            logger.error("Telnyx stream_start failed: %s %s", r.status_code, r.text)


async def hangup(call_control_id: str) -> None:
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{_BASE}/calls/{call_control_id}/actions/hangup",
            headers=_headers(),
            json={},
        )
        if r.status_code >= 400:
            logger.error("Telnyx hangup failed: %s %s", r.status_code, r.text)
