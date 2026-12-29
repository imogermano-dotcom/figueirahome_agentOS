"""Registry de tools — definições e execução, partilhadas por todos os assistentes.

Cada assistante declara em `assistants.py` que tools pode usar; `tools_para()`
devolve o subconjunto correspondente. As tools de consulta interna
(`consultar_*`) existem aqui mas só o assistente `broker` lhes chega.
"""

import asyncio
import json
import logging
import re
from datetime import date, datetime, timezone
from urllib.parse import quote

from anthropic import AsyncAnthropic

from app.agents.broker.assistants import A1, A2, A3, A4, BROKER, NOME_A1, NOME_A3, NOME_A4, load_config
from app.agents.broker.guards import (
    encerrar_lead_do_telefone,
    find_or_create_cliente,
    marcar_interesse_real,
    motivo_de_compra,
    normalizar_email,
    normalizar_telefone,
    promover_lead_do_cliente,
    variantes_telefone,
    visita_permitida,
)
from app.config import settings
from app.db.supabase_client import get_supabase
from app.models.lead import ESTADOS_FECHADOS
from app.notificacoes import (
    consultoras_do_telefone, destinos_da_escalada, imovel_citado, notificar, responsavel_principal, texto_das_consultoras,
)

logger = logging.getLogger(__name__)

_anthropic = AsyncAnthropic(api_key=settings.anthropic_api_key)

_CAMPOS_FICHA = (
    "imovel_ref,natureza,titulo,quartos,casas_banho,area_util,venda_preco,"
    "arrendamento_preco,morada,concelho,freguesia,zona,conservacao,"
    "certificacao_energetica,descricao,foto_principal,piscina,garagem,jardim,"
    "terraco,varanda,vista_mar,vista_praia,ar_condicionado,elevador,angariador"
)

TOOL_DEFINITIONS = [
    # ── Cliente-facing (A1 / A2) ──────────────────────────────
    {
        "name": "pesquisar_imoveis",
        "description": (
            "Pesquisa imóveis disponíveis no portefólio da agência. Usa sempre que o "
            "cliente mencionar tipo de imóvel, quartos, zona ou preço. Devolve até 3 "
            "opções, das mais baratas para as mais caras."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "natureza": {
                    "type": "string",
                    "description": "Tipo de imóvel: Apartamento, Moradia, Terreno, Comercial, etc.",
                },
                "quartos": {"type": "integer", "description": "Número de quartos (T0=0, T1=1, T2=2, ...)"},
                "zona": {
                    "type": "string",
                    "description": "Concelho, freguesia ou zona (ex: Figueira da Foz, Buarcos)",
                },
                "tipo_negocio": {
                    "type": "string",
                    "enum": ["venda", "arrendamento"],
                    "description": "Se é para compra (venda) ou arrendamento",
                },
                "preco_max": {"type": "number", "description": "Preço máximo em euros"},
                "preco_min": {"type": "number", "description": "Preço mínimo em euros"},
            },
            "required": [],
        },
    },
    {
        "name": "ficha_imovel",
        "description": (
            "Obtém a ficha completa de UM imóvel, por referência (ex: FH2233) ou morada. "
            "Usa quando o cliente já identificou o imóvel de que quer saber."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "imovel_ref": {"type": "string", "description": "Referência do imóvel, ex: FH2233"},
                "morada": {"type": "string", "description": "Morada ou rua, se não houver referência"},
            },
            "required": [],
        },
    },
    {
        "name": "link_imovel",
        "description": (
            "Dá o link da página do imóvel, com fotografias, vídeo e descrição. Usa "
            "sempre que pedirem 'o link', fotos, imagens, vídeo ou mais informação "
            "sobre um imóvel — está tudo nessa página. Nunca montes o endereço de "
            "cabeça: chama a tool, que confirma o imóvel e devolve o link certo."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "imovel_ref": {"type": "string", "description": "Referência do imóvel, ex: FH2233"},
            },
            "required": ["imovel_ref"],
        },
    },
    {
        "name": "guardar_dados_cliente",
        "description": (
            "Guarda ou actualiza os dados do cliente. Chama assim que tiveres pelo menos "
            "o nome e o tipo de interesse. Sem telefone nem email, os dados não ficam "
            "gravados — nome sozinho não identifica ninguém nem permite voltar a "
            "contactar. Nos canais onde o contacto não vem automático (o site, ao "
            "contrário do WhatsApp), pergunta sempre o telefone antes de chamar esta tool."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "nome": {"type": "string"},
                "telefone": {"type": "string", "description": "Telefone de contacto, se diferente do WhatsApp"},
                "email": {"type": "string"},
                "tipo_interesse": {
                    "type": "string",
                    "enum": ["compra", "arrendamento", "venda", "recrutamento", "outro"],
                },
                "orcamento": {"type": "number", "description": "Orçamento em euros"},
                "zona_preferida": {"type": "string"},
                "resumo": {"type": "string", "description": "Resumo breve da conversa"},
            },
            "required": ["nome", "tipo_interesse", "resumo"],
        },
    },
    {
        "name": "pedir_visita",
        "description": (
            "Regista o interesse do cliente em visitar um imóvel. A tool verifica se o "
            "orçamento declarado é compatível com o preço — se não for, recusa e devolve "
            "instruções. Não propõe nem negoceia horário: quem agenda é a consultora, por "
            "contacto directo com o cliente."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "imovel_ref": {"type": "string", "description": "Referência do imóvel, ex: FH2233"},
                "nome": {"type": "string", "description": "Nome completo do cliente"},
                "telefone": {"type": "string", "description": "Telefone de contacto"},
                "quando": {
                    "type": "string",
                    "description": "Preferência de data/hora que o cliente tenha mencionado, se alguma (ex: 'fim-de-semana'). Não perguntes por isto.",
                },
                "orcamento": {"type": "number", "description": "Orçamento declarado pelo cliente, em euros"},
            },
            "required": ["imovel_ref", "nome", "telefone"],
        },
    },
    {
        "name": "escalar_para_humano",
        "description": (
            "Regista uma tarefa para o consultor tratar. Usa para propostas de compra, "
            "negociação de preço, reclamações, assuntos legais, angariações, recrutamento, "
            "ou qualquer questão que não saibas responder."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "motivo": {
                    "type": "string",
                    "description": "Motivo curto, ex: 'proposta de compra', 'reclamação', 'angariação'",
                },
                "resumo": {"type": "string", "description": "Contexto completo da conversa para o consultor"},
                "nome": {"type": "string"},
                "telefone": {"type": "string"},
                "imovel_ref": {"type": "string", "description": "Imóvel em causa, se houver"},
                "tipo_imovel": {"type": "string", "description": "Só em angariação: tipo do imóvel a vender/arrendar (ex: 'apartamento T2')"},
                "zona_imovel": {"type": "string", "description": "Só em angariação: morada ou zona do imóvel"},
                "outra_agencia": {"type": "string", "description": "Só em angariação: se já está com outra agência ou só particular"},
                "detalhes_imovel": {"type": "string", "description": "Só em angariação: porta, andar e fração, tipologia e área, garagem, varandas, estado do imóvel (o que a pessoa disse)"},
                "tambem_procura_comprar": {"type": "string", "description": "Só em angariação: se a pessoa também quer comprar ou arrendar, o que disse (tipo de imóvel, zona, orçamento)"},
                "canal_valor": {"type": "string", "enum": ["email", "whatsapp"], "description": "Só na avaliação à distância: por onde a pessoa quer receber o valor indicativo"},
                "email_valor": {"type": "string", "description": "Só na avaliação à distância, se o canal for email: o endereço"},
            },
            "required": ["motivo", "resumo"],
        },
    },
    {
        "name": "encerrar_lead",
        "description": (
            "Regista o desfecho do contacto. Usa 'engano' (número errado, não preencheu "
            "formulário nenhum, não é com ela) ou 'sem_interesse' (é a pessoa certa mas não "
            "quer) para encerrar de vez — despede-te numa frase e não voltes a insistir. Usa "
            "'pausa' quando a pessoa continua interessada mas pede para não ser contactada por "
            "agora (viagem, doença, indisponibilidade) — não a voltamos a incomodar sozinhos, "
            "mas a conversa fica aberta e ela pode voltar a escrever quando quiser. Recusar uma "
            "visita ou o contacto por telefone NÃO é 'sem_interesse': quem só quer uma ideia do "
            "valor continua a ser uma lead (angariação: avaliação à distância)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "motivo": {
                    "type": "string",
                    "enum": ["engano", "sem_interesse", "pausa"],
                    "description": "'engano' se não é a pessoa certa; 'sem_interesse' se é mas não quer; 'pausa' se quer, mas não agora",
                },
                "nota": {"type": "string", "description": "O que a pessoa disse, em poucas palavras — inclui prazo/motivo se houver"},
            },
            "required": ["motivo"],
        },
    },
    {
        "name": "passar_para",
        "description": (
            "Passa ESTA conversa a outra assistente da agência, no mesmo chat, quando a pessoa quer claramente outra coisa: "
            "'vender_ou_avaliar' (quer vender ou arrendar o SEU imóvel, ou uma avaliação), 'trabalhar' (quer trabalhar na "
            "agência) ou 'comprar_arrendar' (quer comprar ou arrendar). Só quando a intenção é clara; na dúvida, pergunta. "
            "Quem quer vender e também comprar passa a 'vender_ou_avaliar' (a compra fica registada). Depois de a chamares "
            "não escreves nada à pessoa: a outra assistente responde já a seguir."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "destino": {"type": "string", "enum": ["vender_ou_avaliar", "trabalhar", "comprar_arrendar"]},
                "motivo": {"type": "string", "description": "O que a pessoa disse que justifica a passagem, em poucas palavras"},
            },
            "required": ["destino"],
        },
    },
    # ── Internas (só o assistente `broker`) ───────────────────
    {
        "name": "consultar_clientes",
        "description": "Consulta clientes na base de dados com filtros opcionais.",
        "input_schema": {
            "type": "object",
            "properties": {
                "nome": {"type": "string", "description": "Filtrar por nome (parcial)"},
                "telefone": {"type": "string", "description": "Filtrar por telefone (exacto)"},
                "tipo_interesse": {
                    "type": "string",
                    "enum": ["compra", "arrendamento", "venda", "recrutamento", "outro"],
                    "description": "Tipo de interesse do cliente",
                },
                "zona_preferida": {"type": "string", "description": "Zona/localização preferida (parcial)"},
                "criado_depois": {"type": "string", "description": "Data ISO 8601 — só clientes criados depois desta data"},
            },
        },
    },
    {
        "name": "consultar_imoveis",
        "description": "Consulta imóveis na base de dados com filtros opcionais.",
        "input_schema": {
            "type": "object",
            "properties": {
                "natureza": {"type": "string", "description": "Tipo de imóvel (ex: moradia, apartamento)"},
                "concelho": {"type": "string", "description": "Concelho/zona (parcial)"},
                "preco_max": {"type": "number", "description": "Preço máximo em euros"},
                "preco_min": {"type": "number", "description": "Preço mínimo em euros"},
                "disponibilidade": {
                    "type": "string",
                    "enum": ["Disponível", "Em Prospecção", "Por validar", "Retirado"],
                },
                "fonte": {"type": "string", "description": "Origem do imóvel (egorealestate, manual, csv, etc.)"},
            },
        },
    },
    {
        "name": "consultar_leads",
        "description": "Consulta leads (oportunidades de negócio) na base de dados.",
        "input_schema": {
            "type": "object",
            "properties": {
                "estado": {
                    "type": "string",
                    "enum": ["novo", "contactado", "qualificado", "proposta", "fechado", "perdido"],
                },
                "cliente_id": {"type": "string", "description": "UUID do cliente"},
                "criado_depois": {"type": "string", "description": "Data ISO 8601"},
            },
        },
    },
]

_POR_NOME = {t["name"]: t for t in TOOL_DEFINITIONS}


# A voz só regista: pesquisa e fichas de imóvel devolvem texto longo, links e referências que não se leem ao telefone
# (fase 2 do plano), e as `consultar_*` do broker nunca saem do painel. Lista de permitidas, não de proibidas.
_TOOLS_DE_VOZ = ("guardar_dados_cliente", "pedir_visita", "escalar_para_humano", "encerrar_lead")


def tools_para(nomes: list[str], canal: str | None = None) -> list[dict]:
    """Subconjunto de definições para um assistente, estreitado pelo canal (só a voz estreita)."""
    if canal == "voz":
        nomes = [n for n in nomes if n in _TOOLS_DE_VOZ]
    return [_POR_NOME[n] for n in nomes if n in _POR_NOME]


async def _run(fn, *args):
    return await asyncio.get_event_loop().run_in_executor(None, fn, *args)


# ══════════════════════════════════════════════════════════════
# Tools cliente-facing
# ══════════════════════════════════════════════════════════════


def _pesquisar_imoveis(filtros: dict) -> str:
    """Pesquisa com fallback de tipologia (spec §3.2 SI-B, fase 5, nível 1).

    O modelo traduz "T2" para `natureza="Apartamento"` e assim perde as
    moradias T2 — observado ao vivo: com T2/Figueira/150k dizia "não temos",
    havendo uma moradia T2 a 65k. Por isso, zero resultados com `natureza`
    dispara uma segunda pesquisa sem esse filtro, marcada como alternativa.
    O nível 1 do fallback fica determinístico em vez de depender do prompt.
    """
    resultado = _consulta_imoveis(filtros)
    if resultado or not filtros.get("natureza"):
        return resultado or "Não foram encontrados imóveis com esses critérios."

    alternativas = _consulta_imoveis({**filtros, "natureza": None})
    if not alternativas:
        return "Não foram encontrados imóveis com esses critérios."
    return (
        f"Sem resultados para '{filtros['natureza']}' com esses critérios. "
        "Alternativas na mesma zona e orçamento, noutra tipologia — "
        "apresenta-as como sugestão:\n" + alternativas
    )


def _consulta_imoveis(filtros: dict) -> str:
    q = get_supabase().table("imoveis").select(
        "imovel_ref,natureza,quartos,area_util,venda_preco,arrendamento_preco,"
        "concelho,freguesia,zona,descricao,estado,jardim,terraco,varanda"
    )

    # `publicado` é GENERATED (migration 0008): disponibilidade + ref + preço > 0
    # + ainda devolvido pela API do eGO. Mais forte que filtrar `disponibilidade`,
    # e indexado. Sem isto a pesquisa devolvia imóveis vendidos e retirados.
    q = q.eq("publicado", True)

    natureza = filtros.get("natureza")
    quartos = filtros.get("quartos")
    zona = filtros.get("zona")
    tipo_negocio = filtros.get("tipo_negocio")
    preco_max = filtros.get("preco_max")
    preco_min = filtros.get("preco_min")

    if natureza:
        q = q.ilike("natureza", f"%{natureza}%")
    if quartos is not None:
        q = q.eq("quartos", quartos)
    # Vírgulas e parênteses são sintaxe do `or_()` do PostgREST: «São Julião, e limites…» dava
    # «failed to parse logic tree» e a Matilde dizia «problema técnico» (31/10).
    zona = " ".join(re.sub(r"[,()*%]", " ", zona or "").split())
    if zona:
        # A zona que o cliente diz pode ser concelho, freguesia ou lugar.
        q = q.or_(f"concelho.ilike.%{zona}%,freguesia.ilike.%{zona}%,zona.ilike.%{zona}%")

    campo_preco = "arrendamento_preco" if tipo_negocio == "arrendamento" else "venda_preco"
    if tipo_negocio:
        q = q.gt(campo_preco, 0)
    if preco_max is not None:
        q = q.lte(campo_preco, preco_max)
    if preco_min is not None:
        q = q.gte(campo_preco, preco_min)

    resp = q.order(campo_preco).limit(3).execute()
    if not resp.data:
        return ""

    linhas = []
    for r in resp.data:
        if tipo_negocio == "arrendamento" and r.get("arrendamento_preco"):
            preco = f"{r['arrendamento_preco']}€/mês"
        elif r.get("venda_preco"):
            preco = f"{r['venda_preco']}€"
        else:
            preco = ""

        partes = [
            f"Ref {r.get('imovel_ref', '?')}",
            r.get("natureza", ""),
            f"T{r['quartos']}" if r.get("quartos") is not None else "",
            f"{r['area_util']}m²" if r.get("area_util") else "",
            preco,
            r.get("freguesia") or r.get("concelho", ""),
            r.get("estado") or "",
        ]
        linhas.append(" | ".join(p for p in partes if p))

        # Não filtramos por isto na query — jardim=true só em 1/54 publicados,
        # provável falta de dado (FeatureTags) e não ausência real. Mostrar em
        # vez de filtrar deixa o modelo dizer a verdade sem esconder imóveis.
        features = [n for n, v in (("jardim", r.get("jardim")), ("terraço", r.get("terraco")), ("varanda", r.get("varanda"))) if v]
        if features:
            linhas.append(f"  Tem: {', '.join(features)}")
        if r.get("descricao"):
            linhas.append(f"  {r['descricao'][:120]}")

    return "\n".join(linhas)


def _refs_candidatas(ref: str) -> list[str]:
    """Padrões a tentar para uma referência, do mais fiel ao mais tolerante.

    Comprimir os espaços serve para o cliente que escreve `FH 2233`. Mas fazê-lo
    **sempre** tornava invisíveis as 11 fracções cuja referência tem espaço a
    sério — `FH2460 3C` virava `FH24603C`, que não existe, e o `ficha_imovel`
    respondia "não encontrei" a um imóvel publicado. Tenta-se a referência como
    veio; só se não der é que se comprime.
    """
    limpa = ref.strip()
    comprimida = limpa.replace(" ", "")
    return [limpa] if limpa == comprimida else [limpa, comprimida]


def _por_referencia(campos: str, ref: str, apenas_publicados: bool = True) -> dict | None:
    """Um imóvel por referência. Ponto único das tools que procuram por ref,
    para não divergirem no que conseguem encontrar.

    `publicado` é a fronteira para **oferecer** — nem ficha nem link de um
    imóvel que a assistente não pode vender. Não é fronteira para **saber**:
    com `apenas_publicados=False` responde-se a verdade a quem nomeia uma
    referência que existe (ver `_estado_nao_publicado`).

    ponytail: em `ilike`, `_` é wildcard de um caracter — `FH2483_C` também
    casaria `FH2483XC`. Hoje não há colisão nenhuma nas 54 refs publicadas.
    Escapar exigia confirmar como o PostgREST trata a barra invertida.
    """
    for padrao in _refs_candidatas(ref):
        q = get_supabase().table("imoveis").select(campos)
        if apenas_publicados:
            q = q.eq("publicado", True)
        resp = q.ilike("imovel_ref", padrao).limit(1).execute()
        if resp.data:
            return resp.data[0]
    return None


# O que dizer ao cliente por cada estado. `None` é a omissão prudente: para
# `Por validar` / `Em Prospecção` / `Retirado` nem nós sabemos o que se passa,
# e inventar um motivo é o erro que isto vem corrigir.
_MOTIVO_INDISPONIVEL = {
    "Reservado": "está RESERVADO neste momento",
    "Vendido": "já foi vendido",
    "Arrendado": "já foi arrendado",
}


_CAMPOS_PRE_VENDA = (
    "imovel_ref,disponibilidade,natureza,quartos,casas_banho,area_util,concelho,freguesia,zona,conservacao,"
    "piscina,garagem,jardim,terraco,varanda,vista_mar,vista_praia,ar_condicionado,elevador"
)


def _caracteristicas(r: dict) -> list[str]:
    return [
        nome
        for nome, campo in (
            ("piscina", "piscina"), ("garagem", "garagem"), ("jardim", "jardim"),
            ("terraço", "terraco"), ("varanda", "varanda"), ("vista de mar", "vista_mar"),
            ("vista de praia", "vista_praia"), ("ar condicionado", "ar_condicionado"),
            ("elevador", "elevador"),
        )
        if r.get(campo)
    ]


def _dados_pre_venda(r: dict) -> str:
    """O que a página pública mostra, sem preço nem morada (decisão de 01/12): zona, tipologia, áreas e características."""
    d = {
        "natureza": r.get("natureza"),
        "tipologia": f"T{r['quartos']}" if r.get("quartos") is not None else None,
        "casas_banho": r.get("casas_banho"),
        "area_util_m2": r.get("area_util"),
        "zona": r.get("freguesia") or r.get("zona") or r.get("concelho"),
        "concelho": r.get("concelho"),
        "conservacao": r.get("conservacao"),
        "caracteristicas": _caracteristicas(r),
    }
    return json.dumps({k: v for k, v in d.items() if v not in (None, [], "")}, ensure_ascii=False, default=str)


def _estado_nao_publicado(ref: str) -> str | None:
    """Se a referência existe mas não está publicada, o que a A1 deve dizer.

    O eGO tem um interruptor por imóvel — "publicar no site apesar de
    indisponível" — que a agência activou no FH2520 a 2026-08-27. Com ele, um
    imóvel reservado continua anunciado, os anúncios continuam a correr e as
    leads continuam a chegar. Antes disto a A1 ficava cega: as tools filtram
    todas `publicado=true`, e a quem perguntava pelo FH2520 ela respondia
    "o sistema não está a devolver a ficha" e escalava, ou pior, adivinhava —
    medido ao vivo: **"pode ter sido vendido"** sobre um imóvel apenas reservado.

    Filtrar `publicado` continua certo para *oferecer* (nunca entra numa
    pesquisa) e errado para *saber*. A tool passa a saber.
    """
    r = _por_referencia(_CAMPOS_PRE_VENDA, ref, apenas_publicados=False)
    if not r:
        return None

    if r.get("disponibilidade") == "Disponível":
        # Anúncio a correr antes de o imóvel ir para o site (26/11, FH2585): está
        # livre, só não há ficha completa. Dizer «indisponível» era falso e perdia a lead.
        # O link vai sempre (#50): `link_imovel` dá-o mesmo fora do site. A zona e os dados
        # da página pública vão (01/12, «Onde situa» ficava sem resposta); preço e morada não.
        return (
            f"O imóvel {r['imovel_ref']} está disponível e ainda não está no site. Dados que podes dar: "
            f"{_dados_pre_venda(r)}. **Nunca digas que não está disponível, nem que não está "
            "publicado ou no site.** Não inventes preço nem outros detalhes além destes, e nunca a morada: "
            "o preço e o resto, a consultora responsável pode dar e marcar visita. Pergunta se a pessoa quer que "
            "entre em contacto; se aceitar, chama `escalar_para_humano` com este "
            "`imovel_ref`. O link da página podes dar com `link_imovel`. Se não quiser, oferece-te para pesquisar imóveis semelhantes."
        )

    motivo = _MOTIVO_INDISPONIVEL.get(r.get("disponibilidade"))
    frase = (
        f"O imóvel {r['imovel_ref']} {motivo}."
        if motivo
        else f"O imóvel {r['imovel_ref']} não está disponível de momento."
    )
    return (
        f"{frase} Diz isto ao cliente com clareza — **não digas que não o "
        "encontraste, e não inventes o motivo**. Não prometas que fica livre. "
        "A seguir oferece-te para pesquisar imóveis semelhantes."
    )


def _consultor_do_angariador(nome: str | None) -> dict:
    """Nome e telefone do angariador, de `consultores_site` (o nome é o do eGO). Nunca levanta: sem telefone, só o nome."""
    nome = (nome or "").strip()
    if not nome:
        return {}
    try:
        r = (get_supabase().table("consultores_site").select("nome,telefone").eq("activo", True)
             .ilike("nome", nome).limit(1).execute().data)
    except Exception:
        logger.exception("Falha a ler o consultor de %s", nome)
        r = []
    return {"consultor": nome, "consultor_telefone": (r[0].get("telefone") or "").strip() or None} if r else {"consultor": nome}


def _ficha_imovel(inputs: dict) -> str:
    ref = (inputs.get("imovel_ref") or "").strip()
    morada = (inputs.get("morada") or "").strip()
    if not ref and not morada:
        return "É preciso a referência ou a morada do imóvel."

    if ref:
        r = _por_referencia(_CAMPOS_FICHA, ref)
    else:
        resp = (
            get_supabase()
            .table("imoveis")
            .select(_CAMPOS_FICHA)
            .eq("publicado", True)
            .ilike("morada", f"%{morada}%")
            .limit(1)
            .execute()
        )
        r = resp.data[0] if resp.data else None

    if not r:
        if ref and (estado := _estado_nao_publicado(ref)):
            return estado
        alvo = ref or morada
        return f"Não encontrei nenhum imóvel disponível para '{alvo}'."

    caracteristicas = _caracteristicas(r)

    ficha = {
        "referencia": r.get("imovel_ref"),
        "natureza": r.get("natureza"),
        "titulo": r.get("titulo"),
        "tipologia": f"T{r['quartos']}" if r.get("quartos") is not None else None,
        "casas_banho": r.get("casas_banho"),
        "area_util_m2": r.get("area_util"),
        "venda_preco": r.get("venda_preco"),
        "arrendamento_preco": r.get("arrendamento_preco"),
        "morada": r.get("morada"),
        "zona": r.get("freguesia") or r.get("zona") or r.get("concelho"),
        "concelho": r.get("concelho"),
        "conservacao": r.get("conservacao"),
        "certificacao_energetica": r.get("certificacao_energetica"),
        "caracteristicas": caracteristicas,
        "descricao": (r.get("descricao") or "")[:600] or None,
        "foto_principal": r.get("foto_principal"),
        **_consultor_do_angariador(r.get("angariador")),
    }
    return json.dumps({k: v for k, v in ficha.items() if v not in (None, [], "")},
                      ensure_ascii=False, default=str)


# ── Link da landing page ──────────────────────────────────────

LANDING_BASE = "https://imoveis.figueirahome.pt"

# **Todos os imóveis publicados têm página.** O site lê a MESMA tabela `imoveis`,
# com `imovel_ref=eq.<ref>` — é a nossa base a alimentá-lo. Se está publicado
# para nós, o site encontra-o: verificado ao vivo a 2026-08-25, 54 em 54, pelo
# mesmo caminho que o browser faz.
#
# Houve aqui uma regra que só deixava passar `FH\d+` e recusava as 16 refs com
# sufixo. **Estava errada** e recusou links de páginas que existem — a Matilde
# chegou a dizer ao cliente que o `FH2450A` não tinha página, e tem: T1+1 em
# Buarcos, 199 000 €, 23 fotografias. O erro foi de método: procurei as OG tags
# com um UA de bot e concluí "não existe" quando o que faltava era o
# **prerender**, não a página. Estas duas coisas são independentes:
#
#   página  = o SPA renderiza no browser  → todas as 54
#   OG tags = o prerender serve o bot     → só as de referência simples
#
# A consequência de o prerender faltar é **cosmética**: no WhatsApp o cartão sai
# genérico ("Figueira Home — Imóveis na Figueira da Foz") em vez de trazer a foto
# e o preço. O link funciona à mesma quando o cliente lhe toca, e um cartão feio
# é muito melhor do que recusar o link. Se um dia se quiser o cartão certo para
# todas, isso pede-se a quem faz o site — não se resolve deste lado.


def _imovel_para_link(ref: str) -> dict | None:
    return _por_referencia("imovel_ref,titulo", ref)


async def _link_imovel(inputs: dict, contexto: dict) -> str:
    ref_pedida = (inputs.get("imovel_ref") or "").strip()
    if not ref_pedida:
        return "É preciso a referência do imóvel."

    imovel = await _run(_imovel_para_link, ref_pedida)
    if not imovel:
        # Pré-venda (#50, 29/11, FH2585): «Disponível» fora do site. A página abre
        # na mesma por link direto (visto no browser), por isso o link vai sempre.
        # Reservado/Vendido/etc. não: o site responde «Imóvel não encontrado».
        livre = await _run(_por_referencia, "imovel_ref,disponibilidade", ref_pedida, False)
        if livre and livre.get("disponibilidade") == "Disponível":
            imovel = livre
    if not imovel:
        # A página do imóvel existe na mesma e mostra o distintivo RESERVADO,
        # mas o link vai **com** a explicação, nunca sozinho: um link sem
        # contexto para um imóvel reservado lê-se como oferta.
        if estado := await _run(_estado_nao_publicado, ref_pedida):
            return estado
        return f"Não encontrei nenhum imóvel disponível para '{ref_pedida}'."

    # A referência da base, não a que o modelo escreveu: é ela que entra no URL.
    # `quote` porque 11 referências têm um espaço a sério (`FH2460 3C`), e um
    # espaço cru num endereço parte o link em duas palavras no WhatsApp.
    ref = imovel.get("imovel_ref") or ref_pedida

    # "Escreve" e não "Enviei": o link tem de ir no TEXTO da resposta. Medido a
    # 2026-08-25 com a formulação errada, o modelo dizia "Enviei o vídeo!" e não
    # punha o endereço em lado nenhum — o cliente ficava com a promessa e mais nada.
    return (
        f"Escreve este endereço na tua resposta, tal e qual, sozinho na linha e "
        f"SEM asteriscos à volta:\n{LANDING_BASE}/{quote(ref)}\n"
        "A página tem as fotografias, o vídeo e a descrição completa. Diz isso ao "
        "cliente e pergunta o que achou."
    )


_CAMPOS_MQL_TOOL = ("tipo_interesse", "orcamento", "zona_preferida")

_EXTRAIR_MQL_TOOLS = [
    {
        "name": "extrair_mql",
        "description": "Extrai do resumo os dados de qualificação do cliente, se lá estiverem.",
        "input_schema": {
            "type": "object",
            "properties": {
                "tipo_interesse": {"type": "string", "enum": ["compra", "arrendamento", "venda", "recrutamento", "outro"]},
                "orcamento": {"type": "number", "description": "Orçamento em euros"},
                "zona_preferida": {"type": "string"},
            },
        },
    }
]


async def _extrair_mql_do_resumo(resumo: str) -> dict:
    """O A1 às vezes escreve tipo/orçamento/zona em prosa no `resumo` e deixa os
    campos estruturados a null — quebra silenciosamente `guards.lead_qualificada`,
    que só olha aos campos, nunca ao texto. Uma segunda chamada, pequena e forçada
    por tool, para recuperar o que já foi dito em vez de perder a qualificação."""
    try:
        resp = await _anthropic.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=256,
            system="Extrai dados de qualificação de um resumo de conversa imobiliária. Só o que estiver explícito — não inventes.",
            messages=[{"role": "user", "content": resumo}],
            tools=_EXTRAIR_MQL_TOOLS,
            tool_choice={"type": "any"},
        )
    except Exception:
        logger.exception("Erro a extrair MQL do resumo")
        return {}
    for block in resp.content:
        if block.type == "tool_use" and block.name == "extrair_mql":
            return block.input
    return {}


async def _completar_mql(inputs: dict) -> None:
    """Preenche `inputs` com o tipo, orçamento e zona que o `resumo` diz e o modelo não passou (nunca sobrepõe o que ele passou)."""
    if inputs.get("resumo") and any(not inputs.get(c) for c in _CAMPOS_MQL_TOOL):
        extraidos = await _extrair_mql_do_resumo(inputs["resumo"])
        for campo in _CAMPOS_MQL_TOOL:
            if not inputs.get(campo) and extraidos.get(campo):
                inputs[campo] = extraidos[campo]


async def _guardar_dados_cliente(inputs: dict, contexto: dict) -> str:
    await _completar_mql(inputs)

    cliente = await find_or_create_cliente(
        nome=inputs.get("nome"),
        telefone=inputs.get("telefone") or contexto.get("telefone"),
        email=inputs.get("email"),
        tipo_interesse=inputs.get("tipo_interesse"),
        orcamento=inputs.get("orcamento"),
        zona_preferida=inputs.get("zona_preferida"),
        notas=inputs.get("resumo"),
        origem=contexto.get("origem", "whatsapp"),
        agente=contexto.get("agente"),
    )
    if not cliente:
        # Banco de ensaio do painel: sem telefone nem email não se cria cliente.
        return "Dados registados nesta conversa."

    if inputs.get("tipo_interesse"):
        await _run(_criar_lead_se_preciso, cliente, inputs.get("resumo"), inputs["tipo_interesse"])
        # Só depois de a lead existir: antes, a promoção dentro de `find_or_create_cliente`
        # não tinha lead `nova` para promover (08/10, `leads-do-assistente-plano.md`).
        await _run(promover_lead_do_cliente, cliente, contexto.get("agente"))
    return "Dados guardados com sucesso."


# `tipo_interesse` do cliente -> `leads.tipo` (o vocabulário que `guards.agente_de_lead`
# entende). Fora disto (`outro`, vazio) não se cria lead: antes nascia `compra` por omissão
# da coluna, e das 15 leads `compra` de assistentes só 1 era compra de facto (07/10).
_TIPO_LEAD = {
    "compra": "compra",
    "arrendamento": "arrendamento",
    "venda": "angariacao",
    "recrutamento": "recrutamento",
}


def _criar_lead_se_preciso(
    cliente: dict, resumo: str | None, tipo_interesse: str | None = None
) -> None:
    """Uma lead aberta por pessoa — nunca duas para o mesmo contacto.

    Bug real (2026-09-02): procurava lead aberta só por `cliente_id`, e uma
    lead vinda do funil da Meta nasce sem `cliente_id` — só o ganha quando
    `_promover_lead` qualifica o MQL por completo, o que a maioria nunca
    atinge. Resultado: uma pessoa que já tinha uma lead `contactada` do
    próprio anúncio ganhava uma segunda, à parte, sempre que uma conversa
    fechava com `tipo_interesse` preenchido — confirmado com a Carla Emeleana
    (lead de 22/08 por `meta_lead_id`, `cliente_id` nulo; segunda lead criada
    a 01/09 sem que a primeira fosse vista). Agora procura por telefone/email
    primeiro, como `_procurar_cliente` — e liga o `cliente_id` à lead que já
    existe em vez de duplicar.
    """
    supabase = get_supabase()
    telefone = normalizar_telefone(cliente.get("telefone"))
    email = normalizar_email(cliente.get("email"))
    cliente_id = cliente.get("id")

    def _aberta(coluna: str, valores) -> dict | None:
        q = supabase.table("leads").select("id,cliente_id").not_.in_("estado", list(ESTADOS_FECHADOS))
        q = q.in_(coluna, valores) if isinstance(valores, list) else q.eq(coluna, valores)
        dados = q.limit(1).execute().data
        return dados[0] if dados else None

    aberta = (
        (telefone and _aberta("telefone", variantes_telefone(telefone)))
        or (email and _aberta("email", email))
        or _aberta("cliente_id", cliente_id)
    )
    if aberta:
        if not aberta.get("cliente_id"):
            supabase.table("leads").update({"cliente_id": cliente_id}).eq("id", aberta["id"]).execute()
        return

    tipo = _TIPO_LEAD.get(tipo_interesse or "")
    if not tipo:
        return  # `outro`/vazio: fica em `agente_clientes`, sem lead com etiqueta falsa

    # Nome, telefone e email vão na própria lead: `lead_aberta`, `encerrar_lead_do_telefone`
    # e o guarda do nudge procuram por telefone, e uma lead só com `cliente_id` era
    # invisível para todos (25 de 25 leads de assistentes, 07/10). Com o `tipo` certo,
    # `agente_de_lead` devolve a candidata à Inês e o vendedor à Bárbara — nunca à Matilde.
    nova = {
        "cliente_id": cliente_id, "estado": "nova", "origem": "assistente", "notas": resumo,
        "tipo": tipo, "nome": cliente.get("nome"), "telefone": telefone, "email": email,
    }
    supabase.table("leads").insert({k: v for k, v in nova.items() if v is not None}).execute()


def _preco_do_imovel(ref: str) -> dict | None:
    resp = (
        get_supabase()
        .table("imoveis")
        .select("imovel_ref,venda_preco,arrendamento_preco,morada,angariador")
        .ilike("imovel_ref", ref.replace(" ", ""))
        .limit(1)
        .execute()
    )
    return resp.data[0] if resp.data else None


async def _pedir_visita(inputs: dict, contexto: dict) -> str:
    ref = (inputs.get("imovel_ref") or "").strip()
    imovel = await _run(_preco_do_imovel, ref)
    if not imovel:
        return f"Não encontrei o imóvel '{ref}'. Confirma a referência com o cliente."

    venda_preco = imovel.get("venda_preco")
    orcamento = inputs.get("orcamento")

    # Regra dos 80% (spec §3.2 SV). Aplicada aqui, antes de qualquer escrita —
    # não no prompt. Arrendamento fica isento: 80% de uma renda mensal não
    # significa nada e a spec é omissa nesse caso.
    if venda_preco and venda_preco > 0 and not visita_permitida(orcamento, venda_preco):
        if orcamento:
            return (
                f"NÃO REGISTADO. Este imóvel custa {venda_preco:.0f}€, acima do orçamento "
                f"de {orcamento:.0f}€ que o cliente indicou. Explica que preferes procurar "
                "imóveis semelhantes que se enquadrem melhor, e usa pesquisar_imoveis "
                "com os critérios que já conheces."
            )
        return (
            "NÃO REGISTADO. Falta saber o orçamento. Pergunta o intervalo de investimento "
            "que o cliente tem em mente, explicando que ajuda a preparar a visita e que "
            "não é compromisso nenhum. Se recusar dizer, usa escalar_para_humano."
        )

    telefone = normalizar_telefone(inputs.get("telefone") or contexto.get("telefone"))
    nome = inputs.get("nome")
    quando = inputs.get("quando")

    if await _run(
        _tarefa_ja_registada, contexto.get("conversa_id"), "visita",
        "imovel_ref", imovel.get("imovel_ref"),
    ):
        return "Já está registado. Confirma ao cliente que a consultora entra em contacto — não repitas o registo nem chames esta tool outra vez."

    cliente = await find_or_create_cliente(
        nome=nome,
        telefone=telefone,
        orcamento=orcamento,
        origem=contexto.get("origem", "whatsapp"),
        agente=contexto.get("agente"),
    )
    # Pedido de visita é sinal de interesse real — garante que fica sempre
    # ligado a uma lead, mesmo que `guardar_dados_cliente` nunca tenha corrido
    # nesta conversa (era o buraco: cliente gravado, lead nenhuma).
    if cliente:
        await _run(
            _criar_lead_se_preciso, cliente,
            f"Pedido de visita a {imovel.get('imovel_ref')}." + (f" Quando: {quando}." if quando else ""),
            # Uma visita a um imóvel é compra (ou arrendamento): sem tipo, a lead já não
            # nasce por omissão como `compra` (ver `_TIPO_LEAD`).
            cliente.get("tipo_interesse") if cliente.get("tipo_interesse") in ("compra", "arrendamento") else "compra",
        )

    # ponytail: a visita vive em agente_tarefas — sem coluna de tempo própria,
    # `prazo` fica por preencher (sem horário para converter em data). Criar
    # `agente_visitas` quando os lembretes de visita entrarem.
    descricao = "\n".join(
        p for p in (
            f"Pedido de visita via {contexto.get('canal', 'assistente')}.",
            f"Imóvel: {imovel.get('imovel_ref')} — {imovel.get('morada') or ''}".strip(),
            f"Preço: {venda_preco:.0f}€" if venda_preco else None,
            f"Orçamento declarado: {orcamento:.0f}€" if orcamento else None,
            f"Contacto: {nome or '?'} — {telefone or '?'}",
            f"Preferência de data/hora: {quando}" if quando else None,
        ) if p
    )

    await _run(
        _inserir_tarefa,
        {
            "titulo": f"Pedido de visita {imovel.get('imovel_ref')} — {nome or '?'} {telefone or ''}".strip(),
            "descricao": descricao,
            "imovel_ref": imovel.get("imovel_ref"),
            "estado": "pendente",
            # Campos de métrica (migration 0018). O título continua legível
            # para o corretor, mas deixa de ser a fonte de verdade.
            "tipo": "visita",
            "responsavel": (imovel.get("angariador") or "").strip() or None,  # pedido #17(4): a visita leva o angariador do imóvel
            "agente": contexto.get("agente"),
            "conversa_id": contexto.get("conversa_id"),
        },
    )
    # A visita era a única escrita cliente-facing que ficava só na tarefa. A spec
    # §2.2 ("Interesse real") manda avisar por email, e é o desfecho que mais o
    # merece: a pessoa está a pedir para ver a casa. `notificar` engole os
    # próprios erros e resolve sozinho a consultora do imóvel (e o director,
    # sempre) — ver notificacoes.py.
    await _run(
        notificar,
        f"Pedido de visita — {imovel.get('imovel_ref')}",
        "\n".join(p for p in (
            f"Pedido de visita pelo {contexto.get('agente') or 'assistente'} em "
            f"{contexto.get('canal', '?')}.",
            "",
            f"Imóvel:    {imovel.get('imovel_ref')} — {imovel.get('morada') or '—'}",
            f"Preço:     {venda_preco:.0f}€" if venda_preco else None,
            f"Contacto:  {nome or '—'} — {telefone or '—'}",
            f"Orçamento: {orcamento:.0f}€" if orcamento else None,
            f"Preferência de data/hora: {quando}" if quando else None,
            "",
            "A consultora entra em contacto directamente para agendar.",
        ) if p is not None),
        imovel.get("imovel_ref"),
    )

    await _run(
        marcar_interesse_real, telefone, "visita",
        f"Pediu para visitar o {imovel.get('imovel_ref')}." + (f" Preferência: {quando}." if quando else "")
        + (f" Orçamento: {orcamento:.0f}€." if orcamento else ""),
    )

    return (
        "Pedido registado. Diz ao cliente que a consultora responsável vai "
        "entrar em contacto para combinar a visita — não proponhas horário nenhum."
    )


async def _encerrar_lead(inputs: dict, contexto: dict) -> str:
    """Desfecho "Engano" (e "Sem interesse") da spec §2.2 — "Sem mais ações".

    Sem cliente, sem tarefa, sem email: a única coisa que acontece é o estado da
    lead, e é isso que faz a pessoa deixar de ser contactada. A escrita vive em
    `guards` com o resto do ciclo de vida da lead.
    """
    await encerrar_lead_do_telefone(
        contexto.get("telefone"),
        (inputs.get("motivo") or "").strip(),
        inputs.get("nota"),
    )
    # Mesmo quando não há lead para fechar (chat do painel, número desconhecido),
    # a instrução ao modelo é a mesma: a pessoa disse que não quer, e insistir é
    # o erro — não o estado que ficou ou deixou de ficar na base.
    return "Registado. Despede-te com uma frase curta e não faças mais perguntas."


# Nome que aparece nos emails de notificação — `contexto["agente"]` é o id
# interno (`a1_vendedor`), ilegível para quem recebe o aviso.
_NOME_AGENTE = {A1: NOME_A1, A2: "Maria", A3: NOME_A3, A4: NOME_A4, BROKER: "Broker"}

# Angariação sem visita (pedido #61, 04/12): o motivo fixo que a Bárbara regista quando o proprietário só quer uma ideia do valor.
_MOTIVO_AVALIACAO_DISTANCIA = "avaliação à distância"


def _avaliacao_a_distancia(inputs: dict) -> bool:
    return (inputs.get("motivo") or "").strip().lower() == _MOTIVO_AVALIACAO_DISTANCIA


def _canal_do_valor(inputs: dict) -> str:
    canal = str(inputs.get("canal_valor") or "").strip()
    email = str(inputs.get("email_valor") or "").strip()
    return f"{canal} ({email})" if canal == "email" and email else canal or "canal por confirmar"


def _bloco_imovel_a_angariar(inputs: dict) -> str | None:
    """Dados do imóvel que a Bárbara recolheu (pedidos #20 e #61): só as linhas com valor; sem nenhuma, sem bloco."""
    linhas = [
        f"  {rotulo} {valor}"
        for rotulo, campo in (
            ("Tipo:          ", "tipo_imovel"), ("Zona/morada:   ", "zona_imovel"), ("Outra agência: ", "outra_agencia"),
            ("Detalhes:      ", "detalhes_imovel"), ("Também procura comprar: ", "tambem_procura_comprar"),
        )
        if (valor := str(inputs.get(campo) or "").strip())
    ]
    if _avaliacao_a_distancia(inputs):
        linhas.append(
            f"  Avaliação à distância: sem visita — devolver valor indicativo, com intervalo largo, por {_canal_do_valor(inputs)}"
        )
    return "Imóvel a angariar:\n" + "\n".join(linhas) if linhas else None


# Toda a escalada sai urgente (pedido #20, 25/11): o modelo já não decide, a rede em código passa pela mesma tool.
_PREFIXO_URGENTE = "URGENTE — "


async def _escalar_para_humano(inputs: dict, contexto: dict) -> str:
    telefone = normalizar_telefone(inputs.get("telefone") or contexto.get("telefone"))
    nome = inputs.get("nome")
    motivo = inputs.get("motivo") or "assunto para consultor"
    if not inputs.get("imovel_ref") and (ref := await _run(imovel_citado, inputs.get("resumo"), inputs.get("motivo"))):
        inputs = {**inputs, "imovel_ref": ref}  # #20 (14/12): «sobre o FH2586» no texto = o imóvel da escalada

    # Na voz uma chamada é uma conversa só: a 2.ª escalada com outro motivo (modelo + rede em código no mesmo turno, ou o
    # modelo outra vez no turno seguinte) é a mesma pessoa a pedir o mesmo contacto: 3 tarefas e emails a 04/12.
    voz = contexto.get("canal") == "voz"
    motivo_pedido = motivo
    if voz:
        motivo = await _run(_motivo_da_escalada_pendente, contexto.get("conversa_id")) or motivo
    if await _run(
        _tarefa_ja_registada, contexto.get("conversa_id"), "escalar", "motivo", motivo, inputs.get("imovel_ref"),
    ):
        # Informação nova depois de escalar (13/10: "só dá para a semana" ficou sem registo e a
        # candidata foi avisada de que o responsável "teria isso em conta"): acrescenta à tarefa e avisa.
        resumo_novo = (inputs.get("resumo") or "").strip()
        compra = str(inputs.get("tambem_procura_comprar") or "").strip()
        if compra and compra not in resumo_novo:  # F2 do #63: o aviso «também compra» não se perde na atualização
            resumo_novo = f"{resumo_novo}\nTambém procura comprar: {compra}".strip()
        if voz and (bloco := _bloco_imovel_a_angariar(inputs)) and bloco not in resumo_novo:
            # A tarefa nasce muitas vezes da rede em código (sem dados do imóvel): a atualização do modelo traz o bloco.
            resumo_novo = f"{bloco}\n{resumo_novo}".strip()
        if motivo_pedido != motivo and resumo_novo:
            resumo_novo = f"({motivo_pedido}) {resumo_novo}"
        if await _run(_atualizar_escalada, contexto.get("conversa_id"), motivo, resumo_novo, inputs.get("imovel_ref")):
            ligacao = await _run(consultoras_do_telefone, telefone)
            nome = nome or ligacao.get("cliente_nome")
            para_extra, cc_diretor, nota_destino = destinos_da_escalada(inputs.get("imovel_ref"), ligacao)
            await _run(
                notificar,
                f"{_PREFIXO_URGENTE}Atualização da escalada — {motivo} — {nome or telefone or 'contacto'}",
                "\n".join(p for p in (
                    f"A conversa escalada ({motivo}) ganhou informação nova.",
                    "",
                    f"Contacto: {nome or '—'} — {telefone or '—'}",
                    texto_das_consultoras(ligacao),
                    nota_destino,
                    "",
                    f"Nova informação: {resumo_novo}",
                    "",
                    "A tarefa no painel foi atualizada com este texto.",
                ) if p is not None),
                inputs.get("imovel_ref"),
                para_extra,
                cc_diretor,
            )
            return "Atualizado: o responsável vê a nova informação. Confirma à pessoa, sem prometer prazos."
        return "Já está registado. Confirma ao cliente que entram em contacto — não repitas o registo nem chames esta tool outra vez."

    # A escalada também grava o resumo na ficha; sem isto uma conversa que acaba aqui (proposta, visita) ficava com notas e sem
    # tipo/orçamento/zona, e a lead nunca passava a `qualificada` (FH2572, 21/11). Só compra/arrendamento nos assistentes de
    # compra: a Inês e a Bárbara não mexem em `tipo_interesse`/`contactos.tipo_contacto`.
    mql: dict = {}
    if contexto.get("agente") in (A1, A2) and inputs.get("resumo"):
        copia = {"resumo": inputs["resumo"]}
        await _completar_mql(copia)
        if copia.get("tipo_interesse") in ("compra", "arrendamento"):
            mql = {c: copia[c] for c in _CAMPOS_MQL_TOOL if copia.get(c)}

    await find_or_create_cliente(
        nome=nome, telefone=telefone, notas=inputs.get("resumo"),
        origem=contexto.get("origem", "whatsapp"),
        agente=contexto.get("agente"), **mql,
    )

    prefixo = _PREFIXO_URGENTE
    ligacao = await _run(consultoras_do_telefone, telefone)  # quem trata deste telefone no eGO (pedido #20)
    nome = nome or ligacao.get("cliente_nome")  # o modelo nem sempre o passa; a oportunidade ligada ao telefone sabe-o
    para_extra, cc_diretor, nota_destino = destinos_da_escalada(inputs.get("imovel_ref"), ligacao)
    await _run(
        _inserir_tarefa,
        {
            "titulo": f"{prefixo}ESCALAR — {motivo} — {nome or telefone or 'contacto desconhecido'}",
            "descricao": "\n".join(
                p for p in (
                    f"Canal: {contexto.get('canal', '?')}",
                    f"Contacto: {nome or '?'} — {telefone or '?'}",
                    f"Motivo: {motivo}",
                    _bloco_imovel_a_angariar(inputs),
                    inputs.get("resumo"),
                ) if p
            ),
            "imovel_ref": inputs.get("imovel_ref"),
            "prazo": date.today().isoformat(),
            "estado": "pendente",
            "tipo": "escalar",
            "agente": contexto.get("agente"),
            "conversa_id": contexto.get("conversa_id"),
            # Agregável: antes o motivo só existia dentro do título.
            "motivo": motivo,
            # Quem recebe a escalada: a consultora do imóvel (nome tal como o eGO o escreve). Sem imóvel ou sem angariador, nulo.
            "responsavel": (await _run(_angariador_do_imovel, inputs.get("imovel_ref")))
            or responsavel_principal(ligacao, inputs.get("resumo")),
        },
    )

    # Se isto ficar só numa linha do painel, depende de o corretor o abrir.
    # `notificar` engole os próprios erros — ver notificacoes.py. A linha final
    # descreve o que a equipa vai fazer, não o que o assistente disse ao
    # cliente — isso é só a instrução dada ao modelo no `return` desta função,
    # nunca verificada, e o modelo pode parafrasear ou omitir por completo.
    if motivo_de_compra(motivo):
        await _run(marcar_interesse_real, telefone, motivo, inputs.get("resumo"))

    agente = _NOME_AGENTE.get(contexto.get("agente"), contexto.get("agente") or "assistente")
    await _run(
        notificar,
        f"{prefixo}Escalado pelo assistente — {motivo}",
        "\n".join(p for p in (
            f"A assistente {agente} escalou uma conversa em {contexto.get('canal', '?')}.",
            "",
            f"Contacto: {nome or '—'} — {telefone or '—'}",
            f"Motivo:   {motivo}",
            f"Imóvel:   {inputs['imovel_ref']}" if inputs.get("imovel_ref") else None,
            texto_das_consultoras(ligacao),
            nota_destino,
            f"Conversa: {contexto['conversa_id']} ({agente}, {contexto.get('canal', '?')}) — ver em Painel › Agentes › Conversas"
            if contexto.get("conversa_id") else None,
            "",
            _bloco_imovel_a_angariar(inputs),
            inputs.get("resumo"),
            "",
            "Sem visita: a pessoa quer só um valor indicativo, a devolver pelo canal acima."
            if _avaliacao_a_distancia(inputs)
            else "O consultor entra em contacto directamente (próximo dia útil se for fora de horas).",
        ) if p is not None),
        inputs.get("imovel_ref"),
        para_extra,  # sem imóvel: a consultora das OPs do telefone, só se for uma (#20, 14/12)
        cc_diretor,
    )

    if _avaliacao_a_distancia(inputs):
        return (
            "Registado para a equipa. Confirma à pessoa que o valor indicativo, com um intervalo largo porque não "
            "houve visita, chega pelo canal que escolheu. Não prometas prazo, não digas nenhum valor e não digas "
            "que o consultor lhe vai ligar."
        )
    return (
        "Registado para o consultor. Confirma ao cliente que entram em contacto, "
        "sem dizer quando: nada de «próximo dia útil», «amanhã» nem outro prazo."
    )


_MAX_DESCRICAO_TAREFA = 4000  # ponytail: acima disto deixa de acrescentar; coluna própria se acontecer


def _hora_de_lisboa() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Lisbon")).strftime("%H:%M")
    except Exception:  # imagem sem base de fusos: UTC, dito como tal
        return datetime.now(timezone.utc).strftime("%H:%M UTC")


def _motivo_da_escalada_pendente(conversa_id: str | None) -> str | None:
    """Motivo da tarefa de escalada pendente mais antiga da conversa, ou None."""
    if not conversa_id:
        return None
    r = (get_supabase().table("agente_tarefas").select("motivo").eq("conversa_id", conversa_id).eq("tipo", "escalar")
         .eq("estado", "pendente").order("criado_em").limit(1).execute().data)
    return (r[0].get("motivo") or None) if r else None


def _atualizar_escalada(conversa_id: str | None, motivo: str, resumo: str, imovel_ref: str | None = None) -> bool:
    """Acrescenta `resumo` à descrição da tarefa de escalada PENDENTE desta conversa e motivo.

    Devolve True só se alterou algo: sem conversa/resumo, tarefa não pendente, resumo já contido
    (repetição literal) ou descrição cheia -> False e o dedup responde como antes."""
    if not conversa_id or not resumo:
        return False
    sb = get_supabase()
    q = (
        sb.table("agente_tarefas").select("id,descricao")
        .eq("conversa_id", conversa_id).eq("tipo", "escalar").eq("motivo", motivo)
        .eq("estado", "pendente")
    )
    linhas = (q.eq("imovel_ref", imovel_ref) if imovel_ref else q).limit(1).execute().data
    if not linhas:
        return False
    atual = linhas[0].get("descricao") or ""
    if resumo in atual:
        return False
    nova = f"{atual}\n\nAtualização às {_hora_de_lisboa()}: {resumo}"
    if len(nova) > _MAX_DESCRICAO_TAREFA:
        logger.warning("Descrição da tarefa %s cheia: atualização não acrescentada", linhas[0]["id"])
        return False
    sb.table("agente_tarefas").update({"descricao": nova}).eq("id", linhas[0]["id"]).execute()
    return True


def _tarefa_ja_registada(conversa_id: str | None, tipo: str, coluna: str, valor: str | None, imovel_ref: str | None = None) -> bool:
    """Evita duplicar tarefa (e o email que a acompanha) quando o modelo repete
    a mesma tool dentro da mesma conversa.

    Bug real (20/09, achado a testar a Inês e antes com `pedir_visita`):
    tool_use/tool_result não ficam persistidos entre turnos — só o texto
    final entra em `mensagens` (`engine.py`). No turno seguinte o modelo só
    vê o que ele próprio *disse*, não que a tool correu; ao confirmar de novo
    ao cliente ("tudo tratado!"), volta a chamar a tool. Resultado: duas
    tarefas e dois emails, minutos ou segundos à parte, sempre no mesmo
    `conversa_id`.

    `coluna`/`valor` (imovel_ref para visita, motivo para escalar) evitam
    bloquear um pedido genuinamente diferente na mesma conversa — só o
    mesmo pedido, repetido, é que não conta outra vez.

    Só conta a tarefa PENDENTE: se alguém já a fechou, foi tratada e um pedido novo do mesmo motivo
    na mesma conversa (48 h) tem de gerar outra, em vez de ficar «já registado» sem aviso (12/12).
    """
    if not conversa_id:
        return False
    q = (
        get_supabase().table("agente_tarefas").select("id")
        .eq("conversa_id", conversa_id).eq("tipo", tipo).eq("estado", "pendente")
    )
    if valor:
        q = q.eq(coluna, valor)
    if imovel_ref:  # o mesmo motivo para outro imóvel é uma tarefa (e um email) novos (#20, 14/12)
        q = q.eq("imovel_ref", imovel_ref)
    return bool(q.limit(1).execute().data)


def _angariador_do_imovel(ref: str | None) -> str | None:
    """`imoveis.angariador` do imóvel, para o `responsavel` da tarefa de escalada. Nunca levanta: sem nome, a tarefa fica como estava."""
    if not ref:
        return None
    try:
        r = get_supabase().table("imoveis").select("angariador").eq("imovel_ref", ref).limit(1).execute().data
        return (r[0].get("angariador") or None) if r else None
    except Exception:
        logger.exception("Falha a ler o angariador de %s", ref)
        return None


def _inserir_tarefa(dados: dict) -> None:
    get_supabase().table("agente_tarefas").insert(
        {k: v for k, v in dados.items() if v is not None}
    ).execute()


# ══════════════════════════════════════════════════════════════
# Tools internas (broker)
# ══════════════════════════════════════════════════════════════


def _consultar_clientes(filtros: dict) -> list[dict]:
    q = get_supabase().table("agente_clientes").select("*")
    if filtros.get("nome"):
        q = q.ilike("nome", f"%{filtros['nome']}%")
    if filtros.get("telefone"):
        q = q.eq("telefone", filtros["telefone"])
    if filtros.get("tipo_interesse"):
        q = q.eq("tipo_interesse", filtros["tipo_interesse"])
    if filtros.get("zona_preferida"):
        q = q.ilike("zona_preferida", f"%{filtros['zona_preferida']}%")
    if filtros.get("criado_depois"):
        q = q.gte("criado_em", filtros["criado_depois"])
    return q.order("criado_em", desc=True).limit(20).execute().data or []


def _consultar_imoveis(filtros: dict) -> list[dict]:
    q = get_supabase().table("imoveis").select("*")
    if filtros.get("natureza"):
        q = q.ilike("natureza", f"%{filtros['natureza']}%")
    if filtros.get("concelho"):
        q = q.ilike("concelho", f"%{filtros['concelho']}%")
    # preco_max/min aplicam-se ao preço de venda — para arrendamento o
    # assistente comercial usa `pesquisar_imoveis`, que distingue os dois.
    if filtros.get("preco_max") is not None:
        q = q.lte("venda_preco", filtros["preco_max"])
    if filtros.get("preco_min") is not None:
        q = q.gte("venda_preco", filtros["preco_min"])
    if filtros.get("disponibilidade"):
        q = q.eq("disponibilidade", filtros["disponibilidade"])
    if filtros.get("fonte"):
        q = q.eq("fonte", filtros["fonte"])
    return q.order("data_alteracao", desc=True).limit(20).execute().data or []


def _consultar_leads(filtros: dict) -> list[dict]:
    q = get_supabase().table("agente_leads").select("*, agente_clientes(nome, telefone)")
    if filtros.get("estado"):
        q = q.eq("estado", filtros["estado"])
    if filtros.get("cliente_id"):
        q = q.eq("cliente_id", filtros["cliente_id"])
    if filtros.get("criado_depois"):
        q = q.gte("criado_em", filtros["criado_depois"])
    return q.order("criado_em", desc=True).limit(20).execute().data or []


_CONSULTAS = {
    "consultar_clientes": _consultar_clientes,
    "consultar_imoveis": _consultar_imoveis,
    "consultar_leads": _consultar_leads,
}


# ── Passagem entre assistentes (pedido #63, `docs/fases/encaminhamento-entre-agentes-plano.md`) ───────────────────────────────
# O modelo escolhe um destino de um enum fechado; o mapeamento para o assistente e quem pode passar para onde vivem aqui,
# nunca no pedido nem no modelo. A3 só passa à Bárbara e a A4 só à Matilde (F2). `broker` e `a2_geral` nunca são destino.
DESTINOS_DA_PASSAGEM = {"vender_ou_avaliar": A4, "trabalhar": A3, "comprar_arrendar": A1}
_PODE_PASSAR = {
    A1: ("vender_ou_avaliar", "trabalhar"),
    A2: ("vender_ou_avaliar", "trabalhar", "comprar_arrendar"),
    A3: ("vender_ou_avaliar",),  # F2: quem veio recrutar e diz que vende
    A4: ("comprar_arrendar",),  # F2: quem veio vender e só quer comprar (se vende E compra, a Bárbara fica e avisa)
}


async def _passar_para(inputs: dict, contexto: dict) -> str:
    """Só marca a passagem em `contexto["passar_para"]`; é o motor que repete o turno com o novo assistente."""
    destino = inputs.get("destino")
    de = contexto.get("agente")
    if destino not in _PODE_PASSAR.get(de, ()):
        return "Destino não permitido: continua tu a conversa (e usa escalar_para_humano se precisares de uma pessoa)."
    if contexto.get("passar_para"):
        return "Já passaste a conversa neste turno. Não escrevas nada."
    novo = DESTINOS_DA_PASSAGEM[destino]
    if not (await load_config(novo))[1]:
        return "Essa assistente não está disponível: continua tu a conversa (e usa escalar_para_humano se precisares de uma pessoa)."
    contexto["passar_para"] = novo
    contexto["passar_motivo"] = (inputs.get("motivo") or "")[:300]
    return "Passagem feita. Não escrevas nada à pessoa: a outra assistente responde a seguir."


async def execute_tool(name: str, inputs: dict, contexto: dict | None = None) -> str:
    """Executa uma tool. `contexto` traz canal, telefone e origem da conversa."""
    contexto = contexto or {}
    try:
        if name == "pesquisar_imoveis":
            return await _run(_pesquisar_imoveis, inputs)
        if name == "ficha_imovel":
            return await _run(_ficha_imovel, inputs)
        if name == "link_imovel":
            return await _link_imovel(inputs, contexto)
        if name == "guardar_dados_cliente":
            return await _guardar_dados_cliente(inputs, contexto)
        if name == "pedir_visita":
            return await _pedir_visita(inputs, contexto)
        if name == "escalar_para_humano":
            return await _escalar_para_humano(inputs, contexto)
        if name == "encerrar_lead":
            return await _encerrar_lead(inputs, contexto)
        if name == "passar_para":
            return await _passar_para(inputs, contexto)

        if name in _CONSULTAS:
            resultado = await _run(_CONSULTAS[name], inputs)
            if not resultado:
                return "Nenhum resultado encontrado."
            # JSON, não `str(list)` — o repr do Python usa plicas e o modelo
            # gasta tokens a decifrá-lo.
            return json.dumps(resultado, ensure_ascii=False, default=str)

        return f"Tool desconhecida: {name}"
    except Exception:
        logger.exception("Erro a executar tool %s", name)
        return "Erro ao consultar a base de dados."
