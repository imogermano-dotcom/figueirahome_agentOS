"""A conversa da Matilde na lead do eGO (pedido #17, fase 3; `docs/fases/lead-meta-a-entrada-plano.md`).

A lead Meta já nasce no eGO à entrada. O que a pessoa faz depois (responde, mostra interesse, recusa, não responde ao lembrete)
acrescenta-se às **observações** da mesma lead (`ego_api.escrever_na_lead`; as notas de uma lead por promover não se veem no ecrã do eGO,
28/11) ou, se já foi promovida, como nota na oportunidade. Nunca como 2.ª lead.
Corre no cron `leads-compra-para-ego` (10 em 10 min), sem tocar no motor da conversa. Uma nota por evento e por entrada; o que já
foi escrito fica em `agente_sync_log` (`tipo='ego_nota'`), sem coluna nova. `LEAD_NOTAS_EGO` é uma **data ISO**: só as entradas Meta desde essa data levam notas (a 28/11 havia 36 eventos de leads com até 8 dias, já
trabalhadas pelas consultoras). Vazio ou inválido = só conta, não escreve nem regista.
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.agents.broker.guards import e_mensagem_pre_preenchida, vale_para_a_entrada
from app.config import settings
from app.db.supabase_client import get_supabase
from app.integrations import ego_api
from app import leads_para_ego as lpe

logger = logging.getLogger(__name__)

IDADE_MAX_DIAS = 14  # só entradas recentes (cada uma custa uma consulta à conversa por volta)
JANELA_LEMBRETE_HORAS = 2  # lembrete sem resposta há este tempo: a pessoa já não vai responder (como `JANELA_PARADA_HORAS`)
MARGEM_LEMBRETE = timedelta(minutes=10)  # o próprio lembrete atualiza a conversa: só conta atividade depois dele
LIMITE_POR_VOLTA = 20
_MAX_NOTA = 900
_COLUNAS = ("id,nome,telefone,telemovel,email,meta_lead_id,imovel_ref,meta_created_at,respondeu_em,interesse_real_em,interesse_real_motivo,"
            "interesse_real_resumo,nao_contactar_em,follow_up_em,ego_lead_em,ego_lead_id")


def eventos_da_linha(linha: dict, atividade: datetime | None, agora: datetime) -> list[str]:
    """Eventos desta entrada que merecem nota, por ordem. `atividade` = última atividade da conversa (só interessa com lembrete).
    Quem recusou não leva a nota do lembrete: a de recusa já diz tudo."""
    eventos = []
    if vale_para_a_entrada(linha, "respondeu_em"):
        eventos.append("respondeu")
    if vale_para_a_entrada(linha, "interesse_real_em"):
        eventos.append("interesse_real")
    recusou = vale_para_a_entrada(linha, "nao_contactar_em")
    if recusou:
        eventos.append("recusa")
    lembrete = lpe._dt(linha.get("follow_up_em")) if vale_para_a_entrada(linha, "follow_up_em") else None
    if (lembrete and not recusou and lembrete <= agora - timedelta(hours=JANELA_LEMBRETE_HORAS)
            and (atividade is None or atividade <= lembrete + MARGEM_LEMBRETE)):
        eventos.append("sem_resposta_lembrete")
    return eventos


_QUANDO = {"respondeu": "respondeu_em", "interesse_real": "interesse_real_em", "recusa": "nao_contactar_em", "sem_resposta_lembrete": "follow_up_em"}


def quando_do_evento(evento: str, linha: dict, agora: datetime) -> datetime:
    """Hora a que o evento aconteceu (não a da escrita: a nota pode sair minutos depois). O lembrete sem resposta conta 2 h depois do lembrete."""
    hora = lpe._dt(linha.get(_QUANDO[evento])) or agora
    return hora + timedelta(hours=JANELA_LEMBRETE_HORAS) if evento == "sem_resposta_lembrete" else hora


def texto_da_nota(evento: str, linha: dict, mensagens: list[dict], agora: datetime) -> str | None:
    """Texto da nota, só com o que a pessoa escreveu (cortado, sem IA) e o que ficou apurado. Sem dados pessoais além do que a lead já tem."""
    if evento == "respondeu":
        resposta = lpe.respostas_da_pessoa(mensagens)
        if not resposta:  # só a mensagem pré-preenchida da Meta (ou nada legível): não há o que dizer à consultora
            return None
        corpo = f"A pessoa respondeu à Matilde (WhatsApp). {resposta}"
    elif evento == "interesse_real":
        motivo = linha.get("interesse_real_motivo")
        corpo = f"Interesse real ({motivo})." if motivo else "Interesse real."
        resumo = " ".join((linha.get("interesse_real_resumo") or "").split())[:lpe._MAX_RESUMO_OBS]
        if resumo and not e_mensagem_pre_preenchida(resumo):  # o resumo que é só o texto do botão da Meta traz o nome e o email do formulário
            corpo += f" Resumo: {resumo}"
    elif evento == "recusa":
        corpo = ("A pessoa disse que não tem interesse ou pediu para não ser contactada pela Matilde. "
                 "A consultora decide se descarta a lead; nada foi apagado.")
    else:
        corpo = "A pessoa não respondeu ao lembrete da Matilde («Ainda está interessado?»). Contactar por telefone."
    return f"[Matilde {quando_do_evento(evento, linha, agora).astimezone(ZoneInfo('Europe/Lisbon')).strftime('%d/%m %H:%M')}] {corpo[:_MAX_NOTA]}"


def _desde() -> datetime | None:
    """A data de `LEAD_NOTAS_EGO`; vazio ou que não seja uma data = desligado (só conta)."""
    try:
        return lpe._dt(settings.lead_notas_ego.strip()) if settings.lead_notas_ego.strip() else None
    except ValueError:
        logger.warning("LEAD_NOTAS_EGO tem de ser uma data ISO (recebi %r): fica desligado", settings.lead_notas_ego)
        return None


def _candidatas(agora: datetime) -> list[dict]:
    desde = _desde()
    resp = (
        get_supabase().table("contactos").select(_COLUNAS)
        .not_.is_("meta_lead_id", "null").not_.is_("ego_lead_id", "null").contains("tipo_contacto", ["comprador"])
        .gte("meta_created_at", max(settings.lead_compra_ego_desde, desde.isoformat()) if desde else settings.lead_compra_ego_desde)
        .gte("meta_created_at", (agora - timedelta(days=IDADE_MAX_DIAS)).isoformat())
        .order("meta_created_at").limit(200).execute()
    )
    return [l for l in resp.data or [] if vale_para_a_entrada(l, "ego_lead_em")]


def _ja_escritas(ids: list[str]) -> set[tuple[str, str]]:
    if not ids:
        return set()
    r = (get_supabase().table("agente_sync_log").select("resumo").eq("tipo", "ego_nota")
         .in_("resumo->>meta_lead_id", ids).limit(1000).execute().data or [])
    return {(x["resumo"].get("meta_lead_id"), x["resumo"].get("evento")) for x in r}


def _registar(linha: dict, evento: str, resultado: dict, agora: datetime) -> None:
    """Sem este registo a nota repetia-se na volta seguinte. Se falhar, só se regista o aviso (a nota já está no eGO)."""
    try:
        get_supabase().table("agente_sync_log").insert({"tipo": "ego_nota", "origem": "cron", "resumo": {
            "meta_lead_id": linha["meta_lead_id"], "contacto_id": str(linha["id"]), "evento": evento,
            "lead_id": linha["ego_lead_id"], "onde": resultado["objeto"], "nota_id": resultado["nota_id"], "agora_utc": agora.isoformat()}}).execute()
    except Exception:
        logger.exception("Nota %s da lead %s escrita no eGO mas por registar: pode repetir-se", evento, linha.get("id"))


def notas_para_ego(agora: datetime | None = None) -> dict:
    """Uma volta. Falha do eGO deixa o evento por registar (a próxima volta repete). Nunca levanta."""
    agora = agora or datetime.now(timezone.utc)
    ligado = _desde() is not None
    contagem = {"ligado": ligado, "pendentes": 0, "escritas": 0, "erros": 0}
    if not settings.lead_compra_ego_desde:
        return contagem
    try:
        candidatas = _candidatas(agora)
        feitas = _ja_escritas([l["meta_lead_id"] for l in candidatas])
        for linha in candidatas:
            tel = lpe.telefone_da_linha(linha)
            mensagens, atividade = [], None
            if tel and (linha.get("respondeu_em") or linha.get("follow_up_em")):
                atividade = lpe._conversa_do(tel, lpe._dt(linha.get("meta_created_at")))[0]
                mensagens = lpe._mensagens_do(tel, lpe._dt(linha.get("meta_created_at")))
            for evento in eventos_da_linha(linha, atividade, agora):
                if (linha["meta_lead_id"], evento) in feitas:
                    continue
                texto = texto_da_nota(evento, linha, mensagens, agora)
                if not texto:
                    continue
                contagem["pendentes"] += 1
                if not ligado or contagem["escritas"] + contagem["erros"] >= LIMITE_POR_VOLTA:
                    continue
                try:
                    r = ego_api.escrever_na_lead(int(linha["ego_lead_id"]), texto)
                except Exception:
                    logger.exception("Falha a escrever a nota %s da lead %s no eGO", evento, linha.get("id"))
                    contagem["erros"] += 1
                    break  # os eventos seguintes desta lead esperam: as notas seguem a ordem em que aconteceram
                _registar(linha, evento, r, agora)
                contagem["escritas"] += 1
    except Exception:
        logger.exception("Falha na volta das notas para o eGO")
        contagem["erros"] += 1
    return contagem
