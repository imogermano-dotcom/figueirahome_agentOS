"""SSML no `speak` da voz (voz-voz-e-pausas-plano.md): pausa curta entre frases e nunca uma chamada muda."""

import asyncio

from app.agents.voice import telnyx_api
from app.config import settings


def test_pausa_fixa_entre_frases_e_so_o_ponto_das_do_meio_sai():
    s = telnyx_api.para_ssml("Percebo. Tem preferência por zona? Diga-me o orçamento.", 150)
    assert s == '<speak>Percebo<break time="150ms"/>Tem preferência por zona?<break time="150ms"/>Diga-me o orçamento.</speak>'


def test_uma_frase_so_nao_leva_pausa_e_o_texto_e_escapado():
    assert telnyx_api.para_ssml("Casas & terrenos <T3>.") == "<speak>Casas &amp; terrenos &lt;T3&gt;.</speak>"


def test_ritmo_envolve_o_texto_e_escapa_as_aspas():
    assert telnyx_api.para_ssml("Olá.", 100, "105%") == '<speak><prosody rate="105%">Olá.</prosody></speak>'
    assert '"' not in telnyx_api.para_ssml("Olá.", 100, 'x"y').split('rate="', 1)[1].split('"', 1)[0]


def _cliente(respostas, vistos):
    class _R:
        def __init__(self, codigo):
            self.status_code, self.text = codigo, "erro"

    class _C:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            vistos.append(json)
            return _R(respostas.pop(0))

    return _C


def test_com_ssml_ligado_envia_ssml(monkeypatch):
    vistos = []
    monkeypatch.setattr(settings, "voz_ssml", True)
    monkeypatch.setattr(telnyx_api.httpx, "AsyncClient", _cliente([200], vistos))
    asyncio.run(telnyx_api.speak("c1", "Olá. Boa tarde."))
    assert len(vistos) == 1 and vistos[0]["payload_type"] == "ssml" and vistos[0]["payload"].startswith("<speak>")


def test_se_a_telnyx_recusa_o_ssml_repete_em_texto_simples(monkeypatch):
    vistos = []
    monkeypatch.setattr(settings, "voz_ssml", True)
    monkeypatch.setattr(telnyx_api.httpx, "AsyncClient", _cliente([400, 200], vistos))
    asyncio.run(telnyx_api.speak("c1", "Olá. Boa tarde."))
    assert [v.get("payload_type") for v in vistos] == ["ssml", None]
    assert vistos[1]["payload"] == "Olá. Boa tarde."


def test_desligado_o_speak_e_texto_simples_como_antes(monkeypatch):
    vistos = []
    monkeypatch.setattr(settings, "voz_ssml", False)
    monkeypatch.setattr(telnyx_api.httpx, "AsyncClient", _cliente([200], vistos))
    asyncio.run(telnyx_api.speak("c1", "Olá. Boa tarde."))
    assert vistos == [{"payload": "Olá. Boa tarde.", "voice": settings.voz_tts, "language": "pt-PT"}]


# ── call.speak.failed: a chamada nunca fica muda ──────────────────────────

def test_fala_rejeitada_depois_repete_em_texto_simples_com_a_voz_segura(monkeypatch):
    vistos = []
    monkeypatch.setattr(settings, "voz_ssml", True)
    monkeypatch.setattr(settings, "voz_tts", "Polly.Inexistente")
    monkeypatch.setattr(telnyx_api.httpx, "AsyncClient", _cliente([200, 200], vistos))

    async def _c():
        await telnyx_api.speak("c9", "Olá. Boa tarde.")
        assert await telnyx_api.repetir_fala_falhada("c9") is True
        assert await telnyx_api.repetir_fala_falhada("c9") is False  # só uma vez

    asyncio.run(_c())
    assert vistos[0]["voice"] == "Polly.Inexistente" and vistos[0]["payload_type"] == "ssml"
    assert vistos[1] == {"payload": "Olá. Boa tarde.", "voice": "Polly.Ines-Neural", "language": "pt-PT"}


def test_sem_fala_anterior_nao_repete_e_o_recurso_nao_se_regista_para_repetir(monkeypatch):
    vistos = []
    monkeypatch.setattr(telnyx_api.httpx, "AsyncClient", _cliente([200], vistos))

    async def _c():
        assert await telnyx_api.repetir_fala_falhada("nada") is False
        await telnyx_api.speak("c8", "Olá.", simples=True)
        assert await telnyx_api.repetir_fala_falhada("c8") is False  # o recurso não entra em ciclo

    asyncio.run(_c())
    assert len(vistos) == 1
