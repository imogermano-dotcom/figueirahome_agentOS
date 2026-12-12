import asyncio
import hashlib
import hmac
import logging
import time
import traceback

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response

from app.agents.broker.channels.whatsapp import recibos
from app.agents.broker.channels.whatsapp.meta_api import mark_as_read, send_text_message
from app.agents.broker.engine import responder
from app.agents.broker.conversation import load_conversation
from app.agents.broker.guards import agente_de_lead, telefone_da_lead_pelo_formulario
from app.config import settings
from app.db.supabase_client import get_supabase

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/webhook/whatsapp")
async def verify_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hub_verify_token == settings.meta_verify_token:
        logger.info("WhatsApp webhook verificado.")
        return Response(content=hub_challenge, media_type="text/plain")
    raise HTTPException(status_code=403, detail="Token de verificação inválido.")


def _registar_estado(estado: dict) -> None:
    """Recibo de entrega da Meta: `sent` → `delivered` → `read`, ou `failed`.

    Só log, de propósito: sem tabela nova, sem migration. O que faltava era
    conseguir ver, não conseguir consultar histórico. Se um dia isto tiver de
    responder a "quantas falharam esta semana", aí sim vale uma tabela.
    """
    qual = estado.get("status")
    destino = estado.get("recipient_id")
    if qual == "failed":
        erro = (estado.get("errors") or [{}])[0]
        logger.error(
            "WhatsApp NAO ENTREGUE a %s — codigo %s: %s | %s",
            destino,
            erro.get("code"),
            erro.get("title") or erro.get("message"),
            (erro.get("error_data") or {}).get("details"),
        )
    else:
        logger.info("WhatsApp %s -> %s", qual, destino)


@router.post("/webhook/whatsapp")
async def receive_message(request: Request, background_tasks: BackgroundTasks):
    body_bytes = await request.body()

    # Verificar assinatura X-Hub-Signature-256 (Meta usa o App Secret, não o token)
    signature_header = request.headers.get("X-Hub-Signature-256", "")
    if settings.environment == "production":
        expected = "sha256=" + hmac.new(
            settings.meta_app_secret.encode(),
            body_bytes,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature_header, expected):
            raise HTTPException(status_code=403, detail="Assinatura inválida.")

    try:
        payload = await request.json()
    except Exception:
        return {"status": "ok"}

    # Extrair mensagem
    entry = payload.get("entry", [])
    if not entry:
        return {"status": "ok"}

    for e in entry:
        for change in e.get("changes", []):
            value = change.get("value", {})
            phone_number_id = value.get("metadata", {}).get("phone_number_id")

            # A Meta manda os recibos de entrega aqui, NÃO em `messages`. Foram
            # ignorados até 2026-08-29, e isso deixou-nos cegos: a 29/08 uma
            # mensagem de teste teve `200 accepted` da Graph API e nunca chegou
            # ao telefone. `accepted` quer dizer "aceite para envio", não
            # "entregue" — a diferença entre as duas só aparece aqui.
            for estado in value.get("statuses", []):
                _registar_estado(estado)
                background_tasks.add_task(recibos.registar, estado)

            for msg in value.get("messages", []):
                # Quem nos escreve (seja o que for) tem WhatsApp: limpa a marca de falha.
                background_tasks.add_task(recibos.limpar_falha, msg.get("from"))
                from_number = msg.get("from")
                message_id = msg.get("id")
                text_body = _texto_da_mensagem(msg)

                if from_number and text_body:
                    background_tasks.add_task(
                        _handle_message, from_number, message_id, text_body, phone_number_id
                    )
                elif from_number and msg.get("type") in _TIPOS_COM_AVISO:
                    # Áudio, imagem, ficheiro sem texto: antes ficava sem resposta nenhuma (pedido #10, 26/10).
                    background_tasks.add_task(
                        _avisar_que_so_le_texto, from_number, message_id, msg["type"], phone_number_id
                    )

    return {"status": "ok"}


# Mensagens que não são texto e a que se responde uma vez a pedir que escreva. Ficam de fora: `reaction` (um emoji sobre a nossa
# mensagem), `sticker` (conta como emoji), `system`, `unsupported` e `order`.
_TIPOS_COM_AVISO = {"audio", "image", "video", "document", "location", "contacts"}
_AVISO_AUDIO = "Ainda não consigo ouvir mensagens de voz. Pode escrever-me a sua mensagem, por favor?"
_AVISO_OUTRO = "Ainda não consigo abrir imagens, vídeos, ficheiros ou localizações. Pode escrever-me a sua mensagem, por favor?"
_ESPERA_ENTRE_AVISOS_S = 600
_ultimo_aviso: dict[str, float] = {}  # ponytail: por processo (1 máquina); numa reinício repete o aviso uma vez, sem mais consequência


def _texto_da_mensagem(msg: dict) -> str:
    """O texto que a pessoa escreveu, seja qual for o tipo da mensagem: `text`, a legenda de uma imagem, vídeo ou ficheiro, a resposta a
    um botão. Vazio quando só há mídia (áudio, imagem sem legenda...)."""
    tipo = msg.get("type")
    if tipo == "text":
        return (msg.get("text") or {}).get("body") or ""
    if tipo in ("image", "video", "document"):
        return ((msg.get(tipo) or {}).get("caption") or "").strip()
    if tipo == "button":
        return ((msg.get("button") or {}).get("text") or "").strip()
    if tipo == "interactive":
        i = msg.get("interactive") or {}
        return ((i.get("button_reply") or i.get("list_reply") or {}).get("title") or "").strip()
    return ""


async def _avisar_que_so_le_texto(from_number: str, message_id: str, tipo: str, phone_number_id: str | None = None) -> None:
    """Responde uma vez («escreva, por favor») a quem manda áudio, imagem ou ficheiro sem legenda. Nunca levanta. Uma só vez por pessoa
    em 10 min (cinco fotografias seguidas não dão cinco respostas) e a pessoa acabou de escrever, por isso a janela de 24 h está aberta."""
    try:
        if await asyncio.get_event_loop().run_in_executor(None, _ja_processada, message_id):
            return
        agora = time.monotonic()
        if agora - _ultimo_aviso.get(from_number, -_ESPERA_ENTRE_AVISOS_S) < _ESPERA_ENTRE_AVISOS_S:
            return
        _ultimo_aviso[from_number] = agora
        await mark_as_read(message_id, phone_number_id)
        await send_text_message(from_number, _AVISO_AUDIO if tipo == "audio" else _AVISO_OUTRO, phone_number_id)
        await asyncio.get_event_loop().run_in_executor(None, _registar_nao_texto, from_number, tipo)
    except Exception:
        logger.exception("Falha a avisar que só lemos texto (%s)", tipo)


def _registar_nao_texto(participante: str, tipo: str) -> None:
    """Fica contado: sem isto não se sabe quantas pessoas mandam áudio. Só os 3 últimos dígitos."""
    try:
        get_supabase().table("agente_sync_log").insert({
            "tipo": "whatsapp_nao_texto", "origem": "whatsapp", "resumo": {"tipo": tipo, "participante": f"…{participante[-3:]}"},
        }).execute()
    except Exception:
        logger.exception("Falha a registar a mensagem que não é texto")


def _registar_outro_numero(participante: str, agente: str | None) -> None:
    """Lead achada pelo formulário em vez do número (`lead-outro-numero-plano.md`): para medir. Só os 3 últimos dígitos."""
    try:
        get_supabase().table("agente_sync_log").insert({
            "tipo": "lead_outro_numero", "origem": "whatsapp", "resumo": {"participante": f"…{participante[-3:]}", "agente": agente},
        }).execute()
    except Exception:
        logger.exception("Falha a registar a lead de outro número")


def _ja_processada(message_id: str) -> bool:
    """`INSERT ... ON CONFLICT DO NOTHING`, não "ler depois escrever": entre as
    duas há uma janela onde duas reentregas quase simultâneas passam ambas. A
    UNIQUE em `message_id` torna a verificação atómica.

    A Meta garante "at least once" e reenvia o mesmo webhook em falhas
    transitórias — sem isto, a reentrega reprocessa a mensagem do zero e
    duplica o que as tools escrevem (achado em produção: visitas e leads
    qualificadas duplicadas, sempre 30-65s de diferença entre cópias).
    """
    if not message_id:
        return False
    try:
        resp = (
            get_supabase().table("agente_mensagens_processadas")
            .upsert({"message_id": message_id}, on_conflict="message_id", ignore_duplicates=True)
            .execute()
        )
        return not resp.data
    except Exception:
        logger.exception("Falha a verificar dedupe de %s — a processar na mesma.", message_id)
        return False


def _registar_erro_persistente(participante: str, erro: str, tb: str) -> None:
    """`flyctl logs --no-tail` só guarda ~30min — insuficiente para investigar
    um erro de horas atrás (achado 28/09, conversa da Inês). Grava em
    `agente_sync_log` (mesma tabela dos syncs), que não expira."""
    try:
        get_supabase().table("agente_sync_log").insert({
            "tipo": "erro_whatsapp",
            "origem": "whatsapp",
            "resumo": {"participante": participante, "erro": erro[:500]},
            "detalhes": [{"traceback": tb[:4000]}],
        }).execute()
    except Exception:
        logger.exception("Falha a registar erro de WhatsApp em agente_sync_log")


async def _handle_message(
    from_number: str, message_id: str, text: str, phone_number_id: str | None = None
) -> None:
    if await asyncio.get_event_loop().run_in_executor(None, _ja_processada, message_id):
        logger.info("Mensagem %s já processada — reentrega da Meta, a ignorar.", message_id)
        return
    try:
        await mark_as_read(message_id, phone_number_id)
        # Normalmente sem `agente=`: o router decide e a escolha fica colada à
        # thread. A excepção são as leads da Meta — a resposta a um template é
        # "Sim" ou "Olá", que `router._A1_RE` não reconhece, e a thread semeada
        # já pode ter expirado (48h). Aí força-se o A1, que é quem as segue.
        agente = await agente_de_lead(from_number)
        telefone_lead = None
        if not agente:
            # Escreveu de um número que não é o do formulário: a lead acha-se pelo email da mensagem pré-preenchida
            # (a atual ou, nos turnos seguintes, a 1.ª da conversa) e o motor passa a ver o telefone da lead.
            _, historico, _ = await load_conversation("whatsapp", from_number)
            primeira = next((m.get("content") for m in historico if m.get("role") == "user"), None)
            telefone_lead = await telefone_da_lead_pelo_formulario(text, primeira if isinstance(primeira, str) else None)
            if telefone_lead:
                agente = await agente_de_lead(telefone_lead)
                await asyncio.get_event_loop().run_in_executor(None, _registar_outro_numero, from_number, agente)
        if agente and settings.encaminhar_entre_agentes:
            # Pedido #63: uma conversa passada à Bárbara ou à Inês não volta à Matilde só porque a pessoa tem lead de compra aberta.
            _, _, atual = await load_conversation("whatsapp", from_number)
            # Vale também para a Matilde: um contacto de vendedor/recrutamento da Meta não a tira de uma conversa que já é dela
            # (a passagem, se for caso disso, é do `passar_para`).
            if atual in ("a1_vendedor", "a3_recrutamento", "a4_angariador") and atual != agente:
                agente = None  # o router é sticky e mantém quem já tem a conversa
        response = await responder(
            canal="whatsapp", participante=from_number, mensagem=text, agente=agente, telefone=telefone_lead
        )
        # Responder sempre pelo número que recebeu a mensagem (`phone_number_id`
        # do webhook), não por um número fixo — necessário para ter 2+ números
        # activos na mesma app sem trocar a resposta de sítio.
        if not response:  # conversa já fechada e a mensagem só se despede: nada a responder
            return
        await send_text_message(from_number, response, phone_number_id)
    except Exception as exc:
        logger.exception("Erro ao processar mensagem WhatsApp de %s", from_number)
        await asyncio.get_event_loop().run_in_executor(
            None, _registar_erro_persistente, from_number, str(exc), traceback.format_exc()
        )
        try:
            await send_text_message(
                from_number,
                "Ocorreu um erro interno. Por favor tenta novamente mais tarde.",
                phone_number_id,
            )
        except Exception:
            pass
