"""Regras de negócio que não podem depender do modelo.

Duas guardas, ambas da spec `assistentes-ia-especificacao.md`:

* **Deduplicação de clientes** (§2.7) — regra transversal a todos os
  assistentes: pesquisar sempre antes de criar, por telefone -> email -> nome.
  Todos os caminhos de escrita passam por `find_or_create_cliente`; é essa
  partilha que a torna eficaz. Antes desta função havia quatro upserts
  artesanais quase iguais (WhatsApp, voz, e cada tool que gravava cliente).

* **Regra dos 80%** (§3.2 SV) — não registar pedido de visita se o orçamento
  declarado for inferior a 80% do preço de venda. Aplicada dentro de
  `pedir_visita`, antes de qualquer escrita: o modelo fica impedido, em vez
  de ser apenas instruído a não o fazer.
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from app.agents.broker.assistants import A1, A2, A3, A4, NOME_A1, NOME_A3, NOME_A4
from app.config import settings
from app.db.supabase_client import get_supabase
from app.notificacoes import notificar

logger = logging.getLogger(__name__)

_NOME_AGENTE = {A1: NOME_A1, A2: "Maria", A3: NOME_A3, A4: NOME_A4}

_LIMIAR_VISITA = 0.80

_SO_DIGITOS = re.compile(r"\D+")


# --- Fim de conversa ------------------------------------------------------------------------------------------------
# Marcadores da despedida da própria assistente — voz nossa, controlada, mais fiável do que adivinhar o tom de quem
# escreve. Substring, não prefixo: aparecem a meio da frase ("Cuide-se, Maria. Até quando precisar!").
_MARCAS_FECHO = (
    "👋", "cuide-se", "boa continuação", "muita força", "boa sorte", "bom resto de dia", "bom fim de semana",
    "até breve", "até logo", "tudo de bom", "boa estadia", "disponha",
)
# Cortesias que só fecham a conversa se estiverem NO FIM da mensagem e sem pergunta («Boa noite, Ana! Aqui está a ficha…»
# abre, não fecha). 05/11: «…e boa noite! 😊», «…estou por aqui. 😊» e «Igualmente! 🌙» não contavam e a pessoa ainda recebeu 3 respostas.
_MARCAS_FECHO_NO_FIM = ("boa noite", "estou por aqui", "abraço", "igualmente", "de nada", "boas melhoras",
                        "à disposição", "quando precisar", "se precisar de mais alguma coisa", "bom dia", "boa tarde", "boa semana")  # 05/11: «Fico à disposição quando precisar. Bom dia!» não fechava e o nudge ainda perguntou «Ainda está interessado?»
_FIM = 45  # caracteres finais onde se procuram
_SO_SIMBOLOS = re.compile(r"^[\W_]*$")  # sem uma única letra ou dígito: emojis, pontuação, espaços


def e_despedida(texto: str | None) -> bool:
    """A assistente fechou a conversa (ou respondeu só com um emoji)."""
    texto = (texto or "").strip().lower()
    fim = texto[-_FIM:]
    return bool(texto) and (
        any(marca in texto for marca in _MARCAS_FECHO) or bool(_SO_SIMBOLOS.match(texto))
        or ("?" not in fim and any(marca in fim for marca in _MARCAS_FECHO_NO_FIM))
    )


# A pessoa fecha a conversa ela própria: «Obrigado.», «Ok, obrigada!», «Muito grato». Mensagem curta que é só
# agradecimento. Curta de propósito: «Obrigado, mas e o preço?» não fecha nada.
_AGRADECIMENTO = re.compile(r"^((ok|certo)[,.! ]*)?((para já )?(é|está) tudo[,.! ]*)?(muito |muit[ií]ssim[oa] )?(obrigad[oa]s?|grat[oa]s?|agradeço)\b[^?]{0,25}$", re.I)
_SAUDACAO_FINAL = re.compile(
    r"^(ok|certo|combinado|está bem|tá bem|até (logo|breve|já|muito breve)|adeus|tchau|chau|chao|igualmente|(um )?abraço|"
    r"boa (noite|tarde|semana)|bom (dia|fim de semana|descanso)|feliz (noite|dia|tarde|semana|fim de semana)|cuide-se)[\s\W]*$", re.I)


def e_agradecimento(texto: str | None) -> bool:
    return bool(_AGRADECIMENTO.match((texto or "").strip())) and "?" not in (texto or "")


def e_fecho_da_pessoa(texto: str | None) -> bool:
    """Mensagem que não pede nada: só emojis, agradecimento ou saudação final («até logo», «tchau»)."""
    texto = (texto or "").strip()
    return bool(texto) and (bool(_SO_SIMBOLOS.match(texto)) or e_agradecimento(texto) or bool(_SAUDACAO_FINAL.match(texto)))


# A pessoa diz que não quer: «não estou interessada», «sem interesse», «já não preciso». Curta e sem pergunta, para
# «Não tenho interesse em arrendar mas quero comprar» continuar a contar como conversa. «não tenho/estou/quero» sozinhos não chegam:
# «Mais não tenho entrada» (11/12) é informação, não recusa; «não quero/preciso/pretendo» só quando acabam a frase ou levam «mais»/«nada».
_RECUSA = re.compile(
    r"\b(n[ãa]o (estou interessad[oa]s?|tenho interesse|me interessa)|n[ãa]o (quero|preciso|pretendo)(?= mais| nada|\s*[,.!]|\s*$)|n[ãa]o,? obrigad[oa]s?|j[áa] n[ãa]o (preciso|quero|tenho)|sem interesse|"
    r"deixe de|n[ãa]o (me )?(contacte|incomode|ligue)|j[áa] (encontrei|comprei|arrendei))\b", re.I)


def e_recusa(texto: str | None) -> bool:
    texto = (texto or "").strip()
    return bool(_RECUSA.search(texto)) and "?" not in texto and len(texto) <= 120


# A pessoa diz que o imóvel não é para ela por dinheiro («está um pouco longe do meu alcance», «fora do meu orçamento»): sem limite de
# tamanho, ao contrário de `e_recusa`; a lead nova de quem respondeu depois de convertida não se cria a quem disse isto (23/11, DJ).
_FORA_DO_ALCANCE = re.compile(
    r"\b(fora|longe|acima) d[oa] meu (alcance|or[çc]amento)|\b(est[áa]|é|ficou) (um pouco |muito |demasiado )?caro\b|"
    r"n[ãa]o (tenho|disponho de) (or[çc]amento|dinheiro)|al[ée]m d[ae]s? (minhas|nossas) possibilidades|acima das minhas possibilidades", re.I)


def e_fora_do_alcance(texto: str | None) -> bool:
    return bool(_FORA_DO_ALCANCE.search(texto or ""))


# Pedido explícito de não ser contactada: marca o opt-out logo, em código, sem esperar que o modelo chame `encerrar_lead`
# (pedido #49). Estrito de propósito: «não tenho interesse em arrendar, só comprar» NÃO é um opt-out.
_OPTOUT = re.compile(
    r"\b(n[ãa]o (me )?(contactem|contacte|liguem|ligue|incomodem|incomode|escrevam|escreva|enviem|envie)|"
    r"deix(e|em) de (me )?(contactar|ligar|escrever|enviar|incomodar)|par(e|em) de (me )?(contactar|ligar|escrever|enviar|incomodar)|"
    r"n[ãa]o quero (mais )?(ser contactad[oa]|receber (mais )?(mensagens|contactos|chamadas))|retirem-me|tirem-me|"
    r"stop|unsubscribe|cancelar subscri[cç][ãa]o)\b", re.I)


def e_optout_explicito(texto: str | None) -> bool:
    return bool(_OPTOUT.search((texto or "").strip())) and len(texto or "") <= 200


def marcar_nao_contactar(telefone: str | None) -> int:
    """`contactos.nao_contactar_em` = agora para as linhas deste número que ainda não o têm (a 1.ª marca fica). Bloqueia os
    envios proativos (nudge, follow-ups, cascata, reativação), não a conversa: se a pessoa escrever, responde-se.
    Nunca levanta. Devolve quantas linhas marcou."""
    try:
        numero = normalizar_telefone(telefone)
        if not numero:
            return 0
        lista = ",".join(variantes_telefone(numero))
        r = (
            get_supabase().table("contactos")
            .update({"nao_contactar_em": datetime.now(timezone.utc).isoformat()})
            .or_(f"telefone.in.({lista}),telemovel.in.({lista})")
            .is_("nao_contactar_em", "null").execute()
        )
        return len(r.data or [])
    except Exception:
        logger.exception("Falha a marcar nao_contactar_em")
        return 0


def normalizar_telefone(raw: str | None) -> str | None:
    """Reduz um número português à sua forma nacional de 9 dígitos.

    A Meta entrega `351912345678`, o cliente escreve `+351 912 345-678` e o
    painel guarda `912345678` — todos a mesma pessoa.
    Números não-portugueses ficam só sem pontuação.
    """
    if not raw:
        return None
    digitos = _SO_DIGITOS.sub("", raw)
    digitos = digitos.lstrip("0")  # prefixo internacional 00; nº PT nunca começa por 0
    if len(digitos) > 9 and digitos.startswith("351"):
        digitos = digitos[3:]
    return digitos or None


def normalizar_email(raw: str | None) -> str | None:
    if not raw:
        return None
    return raw.strip().lower() or None


def variantes_telefone(numero: str) -> list[str]:
    """Formatos sob os quais o mesmo número pode já estar gravado.

    As linhas existentes em produção guardam o que a Meta enviou. Normalizar
    só para a frente faria os lookups novos falharem e duplicarem o cliente.
    """
    return [numero, f"351{numero}", f"+351{numero}", f"00351{numero}"]


# MQL segundo o CLAUDE.md: orçamento + zona + tipo de interesse. O `prazo_compra`
# (migration 0020) fica de fora de propósito — só o gate das landing pages o
# recolhe, e exigi-lo aqui deixava toda a lead de WhatsApp por qualificar.
_CAMPOS_MQL = ("tipo_interesse", "orcamento", "zona_preferida")

_TAREFA_QUALIFICADA = "Lead qualificada — passar ao eGO"
_JANELA_AVISO_HORAS = 24  # um aviso (tarefa + email) por pessoa nesta janela

# Só estes tipos promovem: o MQL (tipo + orçamento + zona) é de comprador, e a tarefa
# diz "criar o contacto no eGO e associar a oportunidade". Recrutamento e venda já têm o
# seu aviso (`escalar_para_humano`: tarefa + email) — promovê-los duplicava notificações,
# e um candidato nunca tem "orçamento". Decisão de 08/10 (`leads-do-assistente-plano.md`).
# Uma lead sem `tipo` conta como `compra` (o default da coluna).
_TIPOS_QUE_PROMOVEM = ("compra", "arrendamento")


# --- Interesse real (pedido #17, `docs/fases/lead-interesse-real-ego-plano.md`) ---------------------------------------
# Escalada de quem é comprador conta sempre como interesse real (pedido #17, 01/11): ficam de fora só os motivos que
# não são compra. `marcar_interesse_real` só marca contactos Meta de comprador, por isso recrutamento e angariação
# nunca entram por aqui, mesmo com um motivo que não os nomeie.
_MOTIVO_FORA = re.compile(r"recrut|angaria|reclama|legal|jur[ií]dic|equipa", re.I)
_MAX_RESUMO = 1500


def motivo_de_compra(motivo: str | None) -> bool:
    motivo = (motivo or "").strip()
    return bool(motivo) and not _MOTIVO_FORA.search(motivo)


# Pedido do comprador sobre o imóvel (preço, localização, fotos, visita, condições, informação, proposta, «ligue-me»,
# «tenho interesse»). Apanhado pelo texto da pessoa e não pela `ficha_imovel`: a Matilde chama-a logo no 1.º turno em
# 73 % das conversas (medido a 01/11), até a um «Sim». Calibrado com as mensagens reais de 20/10 a 01/11.
_PEDIDO_INFO = re.compile(
    r"\b(pre[cç]o|valor|quanto|custa|custo|localiza[cç][ãa]o|onde (fica|[eé]|se situa)|morada|fotos?|fotografias?|imagens|v[ií]deo|"
    r"visita|visitar|ver o im[oó]vel|informa[cç][ãaõo]\w*|saber (mais|tudo)|condi[cç][õo]es|negoci\w*|dispon[ií]vel|condom[ií]nio|"
    r"propost\w*|interess\w*|ligar|liguem|telefon\w*)\b", re.I)


_NEGACAO = re.compile(r"\b(n[ãa]o|nunca|sem|deixei)\b", re.I)

# Texto que o botão do formulário da Meta pré-preenche no WhatsApp («Olá! Preenchi o teu formulário e gostaria de saber mais
# sobre o teu negócio…»): a pessoa só o envia, não diz nada sobre o imóvel (23/11: marcava interesse real e ia para o OBS do eGO).
# 28/11: «Preenchi seu formulário» (PT-BR) escapava. 10/12: o telemóvel em inglês manda «Hello! I filled in/out your form» (3 de 7 nudges a quem escreve em inglês).
_PRE_PREENCHIDA = re.compile(
    r"^\s*(?:ol[áa]!?\s*preenchi\s+(?:o\s+|a\s+)?(?:teu\s+|seu\s+|vosso\s+)?formul[áa]rio|hello!?\s*i\s+filled\s+(?:in|out)\s+your\s+form)", re.I)


def e_mensagem_pre_preenchida(texto: str | None) -> bool:
    return bool(_PRE_PREENCHIDA.search(texto or ""))


# Nudge em inglês (10/12): 7 de 159 lembretes foram em português a quem escreve em inglês. Conta palavras comuns de cada língua só no que a
# pessoa escreveu (a pré-preenchida da Meta vem na língua do telemóvel, não da pessoa); na dúvida, português.
_PALAVRAS_EN = re.compile(
    r"\b(the|i|i'm|you|your|is|are|am|want|would|like|have|thanks|thank|hello|hi|please|yes|my|can|what|how|when|where|will|it|this|"
    r"interested|house|apartment|price|send|me|know|about|office|ok)\b", re.I)
_PALAVRAS_PT = re.compile(
    r"\b(n[ãa]o|sim|ol[áa]|oi|obrigad\w*|bom|boa|quero|tenho|est[áa]|para|com|[ée]|eu|de|que|um|uma|casa|pre[çc]o|gostaria|queria|"
    r"pode|im[óo]vel|visita|sou|meu|minha)\b", re.I)


def escreve_em_ingles(textos: list[str]) -> bool:
    """A pessoa escreve claramente em inglês: ≥2 palavras inglesas e mais do que portuguesas, sem a mensagem pré-preenchida."""
    t = " ".join(x for x in textos if isinstance(x, str) and not e_mensagem_pre_preenchida(x))
    en, pt = len(_PALAVRAS_EN.findall(t)), len(_PALAVRAS_PT.findall(t))
    return en >= 2 and en > pt

# Pedido #20 (21/11): mensagens que precisam de uma pessoa. Ensaio com o modelo real (23/11): o prompt sozinho escalava 100% das
# visitas e só 0–3 em 3 dos pedidos para falar com alguém e das reclamações (temperatura 0,4: varia de corrida para corrida).
# Rede em código: se o modelo não registou nada naquele turno, o motor escala por ele (`engine._escalar_se_precisa`).
_PROPOSTA = re.compile(r"\b(proposta|oferta|ofere[çc]o|proponho)\b[^.?!]{0,60}\d", re.I)
_RECLAMACAO = re.compile(
    r"\b(reclama\w*|queixa|queixo|desiludid\w*|inadmiss[ií]vel|p[ée]ssim\w*|vergonh\w*|ningu[ée]m (me )?(responde|atende|liga)"
    r"|n[ãa]o me respond\w*|sem resposta h[áa])", re.I)
_PEDE_PESSOA_BASE = (
    r"\b(falar|passe[- ]?me|passar[- ]?me|ligar)\b[^.?!]{0,50}\b(consultor\w*|respons[áa]vel|algu[ée]m|uma pessoa|pessoa|humano|gestor\w*|diretor|director)\b"
    r"|\bn[ãa]o (quero|gosto de) (falar com )?(um |uma )?(rob[ôo]|bot|m[áa]quina)\b")
_PEDE_PESSOA = re.compile(_PEDE_PESSOA_BASE + r"|\brob[ôo]\b", re.I)
# Na voz «é um robô?» não é pedido de pessoa: a saudação diz que é assistente virtual e quem liga pergunta (02/12, voz-rede-em-codigo-plano.md).
_PEDE_PESSOA_VOZ = re.compile(_PEDE_PESSOA_BASE, re.I)
_VISITA_COMBINADA = re.compile(
    r"\bvisita\b[^.?!]{0,60}(\b(confirm\w*|desmarc\w*|cancel\w*|adi\w*|remarc\w*|mant[ée]m)\b|\b[àa]s? \d|\b\d{1,2}[h:]\d{0,2})"
    r"|\b(confirm\w*|desmarc\w*|cancel\w*|remarc\w*)\b[^.?!]{0,40}\bvisita\b"
    r"|\bamanh[ãa]\b[^.?!]{0,30}\b\d{1,2}[h:]\d{0,2}[^.?!]{0,60}\bvisit\w*"
    r"|\b\d{1,2}[h:]\d{2}\b[^.?!]{0,40}\bvisita\b", re.I)
_PROPRIETARIO = re.compile(r"\bsou (o|a) (propriet[áa]ri[oa]|dono|dona)\b", re.I)
# C10 (29/11): «I will come your office Wednesday» ficou sem registo e a equipa não soube que a pessoa vinha. É pedido de contacto, não visita a um imóvel.
_VAI_AO_ESCRITORIO = re.compile(
    r"\b(vou|vamos|venho|vimos|irei|passo|passarei|posso (ir|passar)|quero (ir|passar)|queria (ir|passar)|gostava de (ir|passar)|gostaria de (ir|passar))\b"
    r"[^.?!]{0,25}\b(escrit[óo]rio|ag[êe]ncia)\b"
    r"|\b(ir|passar|passo|vou|venho)( por)? (a[ií]|c[áa])\b"
    r"|\b(come|coming|visit|drop by|stop by|pass by|go)\b[^.?!]{0,20}\b(your|the) (office|agency)\b", re.I)


# C6 (29/11): a Matilde perguntou «Quer que lhe entre em contacto?», a pessoa disse «Sim» e ela voltou a perguntar (e a pedir o nome que já tinha),
# sem registar nada: o pedido perdia-se. Um «sim» curto à oferta de contacto da consultora é um pedido de contacto.
_OFERTA_DE_CONTACTO = re.compile(
    r"\b(quer|gostaria|prefere|deseja)\b[^.?!]{0,60}\b(entre|entrar|contacte|contactar|ligue|ligar|fale|falar)\b[^.?!]{0,60}\b(contacto|consigo|consultor\w*|respons[áa]vel)\b"
    r"|\b(quer|prefere|deseja|gostaria) que (a |o )?(consultor\w*|respons[áa]vel)\b[^.?!]{0,40}\b(contacte|entre|ligue|fale)"
    # A pergunta da voz: «Um consultor pode ligar-lhe para este mesmo número?»
    r"|\b(consultor\w*|respons[áa]vel|corretor\w*)\b[^.?!]{0,30}\bpode\w* (ligar|contactar|entrar em contacto)"
    # ...e a frase partida em duas, como saiu na chamada de 02/12: «...entrar em contacto consigo. Pode ligar-lhe para este mesmo número?»
    r"|\bpode\w* (ligar-lhe|contact[áa]-lo|contact[áa]-la)\b", re.I)
# Em qualquer ponto da frase curta, não só ao início: na voz 04/12 «É sim, pode.» e «Disse que pode ser, ok.» ficaram sem registo.
_AFIRMA = re.compile(r"\b(sim|claro|pode( ser)?|quero|por favor|com certeza|ok|okay|sff|yes)\b", re.I)


def aceitou_contacto(mensagem: str | None, ultima_resposta: str | None, canal: str = "whatsapp") -> bool:
    """A mensagem é um «sim» curto e a última frase da assistente oferecia o contacto da consultora. Na voz o «sim» vem
    com mais palavras («Sim, o corretor pode me ligar para este número»: 46 caracteres)."""
    t = (mensagem or "").strip()
    return bool(t and len(t) <= (60 if canal == "voz" else 30) and "?" not in t and _AFIRMA.search(t) and not _NEGACAO.search(t)
                and _OFERTA_DE_CONTACTO.search(ultima_resposta or ""))


MOTIVO_VENDER_NA_VOZ = "angariação — quer vender ou avaliar"


def precisa_de_pessoa(texto: str | None, canal: str = "whatsapp") -> str | None:
    """Motivo de escalada se a mensagem precisa de uma pessoa (proposta, reclamação, falar com alguém, visita já combinada,
    proprietário), ou `None`. Só para a rede em código: o modelo continua a ser o primeiro a decidir."""
    t = texto or ""
    if _PROPOSTA.search(t):
        return "proposta de compra"
    if _RECLAMACAO.search(t):
        return "reclamação"
    if _VAI_AO_ESCRITORIO.search(t):
        return "vem ao escritório"
    # Voz (C3 de 19/12): sem passagem à Bárbara, quem diz que quer vender fica registado para a angariação. «angaria» no motivo
    # tira-o de `motivo_de_compra` (não marca interesse de compra). Vale também para «quero comprar e vender».
    if canal == "voz" and quer_passar_para(t) == "vender_ou_avaliar":
        return MOTIVO_VENDER_NA_VOZ
    if (_PEDE_PESSOA_VOZ if canal == "voz" else _PEDE_PESSOA).search(t) or _VISITA_COMBINADA.search(t) or _PROPRIETARIO.search(t):
        return "mensagem para a equipa"
    return None

# Rede em código da passagem entre assistentes (pedido #63): frases CLARAS de quem quer vender o seu imóvel ou trabalhar na agência,
# ditas a quem não é a Bárbara nem a Inês. Mais apertadas do que o router (que apanha «avaliar», «consultor imobili…»): um comprador
# diz «quanto vale», «está à venda?» e «falar com um consultor imobiliário».
_IMOVEL = r"(casa|apartamento|moradia|terreno|im[óo]vel|propriedade|andar|loja|armaz[ée]m|pr[ée]dio|quinta|herdad\w*)"
_QUER_VENDER = re.compile(
    r"\b(quer\w*|queria\w*|pretend\w*|gostaria de|gostava de|vou|vamos|penso em|pensamos em|preciso de|precisamos de|decidi|decidimos)\b"
    r"[^.?!]{0,25}\b(vender|(colocar|p[ôo]r)\b[^.?!]{0,30}\b[àa] venda|arrendar (a|o)s? (minh|nossa|nosso)\w*)"
    r"|\btenho\b[^.?!]{0,50}\b(para|a) (vender|venda|arrendar)\b"
    r"|\b(herd(ei|[áa]mos)|herdou|herdaram)\b[^.?!]{0,60}\b(vender|venda)\b"
    r"|\b(quer\w*|queria\w*|pretend\w*|gostaria de|gostava de|vou|vamos)\b[^.?!]{0,10}\btrocar\b[^.?!]{0,40}\bpor\b[^.?!]{0,15}\b(pequen|grand|nov|barat|menor|maior)\w*"  # «trocar por mais pequena» = vende a que tem
    r"|\bvender\b[^.?!]{0,12}\b(a|o|as|os) (minh|nossa|nosso)\w*\s*" + _IMOVEL, re.I)
_NAO_VENDER = re.compile(r"\bn[ãa]o\b[^.?!]{0,20}\b(vender|venda|arrendar)\b", re.I)
_QUER_TRABALHAR = re.compile(
    r"\b(quer\w*|queria\w*|gostava|gostaria|pretend\w*)\b[^.?!]{0,15}\btrabalhar\b[^.?!]{0,25}\b(convosco|connosco|com v[óo]s|com voc[êe]s|na (vossa )?ag[êe]ncia|como consultor\w*)"
    r"|\bfazer parte da (vossa |nossa )?equipa\b|\b(procuro|oferta de|vagas? de) emprego\b|\b(candidatar|candidatura)\b", re.I)


def quer_passar_para(texto: str | None) -> str | None:
    """`vender_ou_avaliar` ou `trabalhar` se a mensagem é um pedido claro, senão `None` (usa-se só quando o modelo não chamou `passar_para`)."""
    t = texto or ""
    if _QUER_TRABALHAR.search(t):
        return "trabalhar"
    if _QUER_VENDER.search(t) and not _NAO_VENDER.search(t):
        return "vender_ou_avaliar"
    return None


# F2 do #63: quem entrou pela Bárbara (vende) e diz que quer COMPRAR ou arrendar para si passa à Matilde. Quem diz que quer vender E
# comprar fica na Bárbara (decisão 4: a compra vai como aviso na escalada), por isso `quer_vender` anula esta rede.
_QUER_COMPRAR = re.compile(
    r"\b(quer\w*|queria\w*|gostaria de|gostava de|pretend\w*|preciso de|precisamos de|vou|vamos|penso em)\b[^.?!]{0,25}\bcomprar\b"
    r"|\b(quer\w*|queria\w*|gostaria de|gostava de|pretend\w*|procuro|procuramos|estou [àa] procura de)\b[^.?!]{0,25}\barrendar\b[^.?!]{0,12}\b(um|uma|uns|umas|casa|apartamento|moradia|quarto)\b"
    r"|\b(procuro|procuramos|estou [àa] procura de|estamos [àa] procura de)\b[^.?!]{0,30}\b" + _IMOVEL + r"\b[^.?!]{0,30}\bpara (comprar|arrendar)\b", re.I)
_NAO_COMPRAR = re.compile(r"\bn[ãa]o\b[^.?!]{0,20}\bcomprar\b", re.I)


def quer_comprar(texto: str | None) -> bool:
    """Pedido claro de compra/arrendamento para si, sem falar em vender o seu (usado só na rede da Bárbara)."""
    t = texto or ""
    return bool(_QUER_COMPRAR.search(t)) and not _NAO_COMPRAR.search(t) and not _QUER_VENDER.search(t)


def e_pedido_de_informacao(texto: str | None) -> bool:
    texto = texto or ""
    if e_mensagem_pre_preenchida(texto):
        return False
    termos = [m.group(0).lower() for m in _PEDIDO_INFO.finditer(texto)]
    if not termos or e_recusa(texto) or e_optout_explicito(texto):
        return False
    # «Já não tou interessado» (01/11: criou uma lead a quem disse que não): só «interess…» + negação não é pedido.
    return not (_NEGACAO.search(texto) and all(t.startswith("interess") for t in termos))


def vale_para_a_entrada(linha: dict, campo: str) -> bool:
    """O campo de `contactos` está preenchido **e é desta entrada Meta**. A pessoa que volta a pedir informação reaproveita a
    linha (o RPC só muda `meta_lead_id`/`meta_created_at`): `ego_lead_em`, `respondeu_em`, `contacto_humano_em` e
    `interesse_real_em` ficam da entrada anterior e bloqueavam a nova (21/11). Anterior a `meta_created_at` = de outra
    entrada = conta como vazio. Sem `meta_created_at` não há como provar que é antigo: conta."""
    def _dt(v):
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    valor = _dt(linha.get(campo))
    if not valor:
        return False
    entrada = _dt(linha.get("meta_created_at"))
    return not entrada or valor >= entrada


def marcar_interesse_real(telefone: str | None, motivo: str, resumo: str | None) -> bool:
    """Marca o contacto Meta de comprador com interesse real; o cron `leads-compra-para-ego` cria a lead no eGO.

    A conversa nunca fala com o eGO: só grava a marca. Sem efeito (e sem escrita) com `LEAD_INTERESSE_EGO` vazio, para
    nada ficar marcado e ser criado de repente quando se ligar. O 1.º sinal grava; os seguintes, antes de a lead ser
    criada, acrescentam ao resumo. Nunca levanta: um erro aqui não pode estragar a resposta ao cliente."""
    if not settings.lead_interesse_ego:
        return False
    try:
        numero = normalizar_telefone(telefone)
        if not numero:
            return False
        lista = ",".join(variantes_telefone(numero))
        linhas = (
            get_supabase().table("contactos")
            .select("id,interesse_real_em,interesse_real_resumo,ego_lead_em,meta_created_at")
            .or_(f"telefone.in.({lista}),telemovel.in.({lista})")
            .not_.is_("meta_lead_id", "null").contains("tipo_contacto", ["comprador"])
            .order("criado_em", desc=True).limit(1).execute().data
        )
        # lead já criada para esta entrada: nada a marcar (uma marca de entrada anterior não conta)
        if not linhas or vale_para_a_entrada(linhas[0], "ego_lead_em"):
            return False
        linha = linhas[0]
        resumo = (resumo or "").strip()
        if vale_para_a_entrada(linha, "interesse_real_em"):  # interesse antigo (outra entrada): recomeça abaixo
            antigo = linha.get("interesse_real_resumo") or ""
            if resumo and resumo not in antigo:
                junto = (antigo + "\n" + resumo).strip()[:_MAX_RESUMO]
                get_supabase().table("contactos").update({"interesse_real_resumo": junto}).eq("id", linha["id"]).execute()
            return True
        get_supabase().table("contactos").update({
            "interesse_real_em": datetime.now(timezone.utc).isoformat(),
            "interesse_real_motivo": (motivo or "interesse real")[:80],
            "interesse_real_resumo": resumo[:_MAX_RESUMO] or None,
        }).eq("id", linha["id"]).execute()
        return True
    except Exception:
        logger.exception("Falha a marcar o interesse real")
        return False


def lead_qualificada(cliente: dict | None) -> bool:
    """Os três campos do MQL preenchidos. Função pura, sem DB."""
    if not cliente:
        return False
    return all(cliente.get(campo) not in (None, "") for campo in _CAMPOS_MQL)


def _contacto_ja_no_ego(supabase, telefone: str | None) -> bool:
    """O contacto Meta deste telefone já tem lead no eGO (`ego_lead_em`). Falha para False: o aviso normal sai na mesma."""
    if not telefone:
        return False
    try:
        lista = ",".join(variantes_telefone(telefone))
        linhas = (
            supabase.table("contactos").select("ego_lead_em,meta_created_at")
            .or_(f"telefone.in.({lista}),telemovel.in.({lista})")
            .not_.is_("meta_lead_id", "null").not_.is_("ego_lead_em", "null").limit(5).execute().data
        )
        return any(vale_para_a_entrada(l, "ego_lead_em") for l in linhas or [])  # a marca de uma entrada anterior é de outro imóvel
    except Exception:
        logger.exception("Falha a ver se o contacto já está no eGO")
        return False


def _avisar_lead_ja_no_ego(supabase, cliente: dict, lead: dict, titulo: str, agente: str | None,
                           telefone: str | None, email: str | None) -> None:
    """A lead já existe no eGO (criada às 2 h «sem resposta», OBS desatualizado) e a pessoa respondeu e qualificou: não há
    lead nova para criar, por isso em vez da tarefa `lead_ego` (ficava pendente para sempre) avisa-se a consultora do imóvel.
    A tarefa `lead_ego_aviso` nasce concluída: só serve para o aviso não repetir em 24 h (mesma chave do aviso normal)."""
    supabase.table("agente_tarefas").insert({
        "titulo": titulo, "tipo": "lead_ego_aviso", "estado": "concluida", "agente": agente,
        "descricao": "Lead já no eGO voltou a responder à assistente; consultora avisada por email.",
    }).execute()
    arrendar = (cliente.get("tipo_interesse") or "") == "arrendamento"
    notificar(
        f"Lead já no eGO voltou a responder — {cliente.get('nome') or telefone or email}",
        "\n".join(p for p in (
            f"Uma lead que já está no eGO respondeu à {_NOME_AGENTE.get(agente, 'assistente')} e qualificou.",
            "Se a lead já estiver em tratamento (oportunidade), abre-se uma lead nova quando a conversa assentar.",
            "",
            f"Nome:      {cliente.get('nome') or '—'}",
            f"Telefone:  {telefone or '—'}",
            f"Interesse: {cliente.get('tipo_interesse') or '—'}",
            f"Orçamento: {cliente.get('orcamento') or '—'}",
            f"Zona:      {cliente.get('zona_preferida') or '—'}",
            f"Imóvel do anúncio: {lead.get('imovel_ref') or '—'}",
            "",
            "Atenção: quer ARRENDAR (o imóvel do anúncio está à venda): confirmar se quer comprar ou arrendar." if arrendar else "",
            "Não se criou lead nova agora.",
        ) if p is not None),
        imovel_ref=lead.get("imovel_ref"),
    )
    logger.info("Lead %s já no eGO; consultora avisada", lead["id"])


_MAX_RESUMO_AVISO = 600


def _resumo_para_aviso(notas: str | None) -> str:
    """O que a pessoa disse, para o email e a tarefa de «lead qualificada» (pedido #20). Corta a 600, de preferência no fim de frase."""
    texto = (notas or "").strip()
    if len(texto) <= _MAX_RESUMO_AVISO:
        return texto
    corte = texto[:_MAX_RESUMO_AVISO]
    ponto = max(corte.rfind(". "), corte.rfind("\n"))
    return (corte[:ponto + 1] if ponto > _MAX_RESUMO_AVISO // 2 else corte.rstrip()) + " […]"


def _promover_lead(
    supabase, cliente: dict, estados: tuple[str, ...] = ("contactada",),
    agente: str | None = None,
) -> None:
    """Marca a lead como qualificada e cria a tarefa para o corretor.

    A passagem ao eGO é manual: `contactos` é espelho do eGO (upsert por
    `ego_link`, que só o eGO atribui) e um insert nosso ficaria órfão — ver
    `docs/decisoes.md`. Não existe API de escrita do eGO configurada, por isso
    esta fase pára aqui, na tarefa.

    Chamada de dentro de `find_or_create_cliente` porque é o ponto único por
    onde todos os caminhos de escrita passam — WhatsApp, painel e landing pages
    ganham a regra sem a repetir.
    """
    telefone = normalizar_telefone(cliente.get("telefone"))
    email = normalizar_email(cliente.get("email"))
    if not telefone and not email:
        return

    # `estados` é quem decide o que conta como "já respondeu". Por omissão só
    # `contactada`, porque este caminho (escrita de cliente) inclui a semeadura,
    # que chama `find_or_create_cliente` com os campos do formulário: sem o
    # filtro criava a tarefa antes de a pessoa dizer fosse o que fosse — e o
    # `contactada` que o endpoint escreve a seguir apagava a promoção na mesma.
    # `promover_se_qualificada` alarga a `nova` porque aí houve mesmo um turno.
    colunas = "id,estado,cliente_id,imovel_ref,tipo,origem"
    q = supabase.table("leads").select(colunas).in_("estado", list(estados))
    q = q.in_("telefone", variantes_telefone(telefone)) if telefone else q.eq("email", email)
    leads = q.limit(1).execute().data
    if not leads and cliente.get("id"):
        # As leads criadas por assistentes só traziam `cliente_id` (sem telefone nem
        # email na linha) — ver `tools._criar_lead_se_preciso`. Sem este fallback a
        # promoção nunca as encontrava, e no chat do site (sem telefone de canal) a
        # lead com o MQL completo ficava `nova` para sempre (08/10).
        leads = (
            supabase.table("leads").select(colunas)
            .in_("estado", list(estados)).eq("cliente_id", cliente["id"])
            .limit(1).execute().data
        )
    if not leads:
        return
    lead = leads[0]
    if (lead.get("tipo") or "compra") not in _TIPOS_QUE_PROMOVEM:
        return

    agora = datetime.now(timezone.utc).isoformat()
    supabase.table("leads").update({
        "estado": "qualificada",
        "qualificada_em": agora,
        "cliente_id": cliente.get("id"),
        "atualizado_em": agora,
    }).eq("id", lead["id"]).execute()

    marcar_interesse_real(
        telefone, "qualificada",
        ", ".join(p for p in (
            f"procura {cliente['tipo_interesse']}" if cliente.get("tipo_interesse") else None,
            f"orçamento {cliente['orcamento']}" if cliente.get("orcamento") else None,
            f"zona {cliente['zona_preferida']}" if cliente.get("zona_preferida") else None,
        ) if p),
    )

    quem = cliente.get("nome") or telefone or email
    titulo = f"{_TAREFA_QUALIFICADA} — {quem}"
    resumo = _resumo_para_aviso(cliente.get("notas"))
    # Um aviso por pessoa: a lead já ficou `qualificada` (cada lead é um registo próprio), mas
    # várias leads da mesma pessoa ou a tool repetida davam 3 tarefas e 3 emails em 29 s (08/10).
    # ponytail: a chave é o título (nome ou telefone); duas pessoas com o mesmo nome e sem
    # telefone na mesma janela partilhariam o aviso — coluna `cliente_id` em agente_tarefas se acontecer.
    try:
        desde = (datetime.now(timezone.utc) - timedelta(hours=_JANELA_AVISO_HORAS)).isoformat()
        ja_avisada = (
            supabase.table("agente_tarefas").select("id")
            .eq("titulo", titulo).gte("criado_em", desde).limit(1).execute().data
        )
    except Exception:
        # Falha no sentido seguro: um email a mais custa menos do que uma lead sem aviso.
        logger.exception("Falha a verificar aviso anterior (%s)", titulo)
        ja_avisada = []
    if ja_avisada:
        logger.info("Lead %s qualificada; aviso já enviado nas últimas %sh", lead["id"], _JANELA_AVISO_HORAS)
        return
    if _contacto_ja_no_ego(supabase, telefone):
        _avisar_lead_ja_no_ego(supabase, cliente, lead, titulo, agente, telefone, email)
        return
    supabase.table("agente_tarefas").insert({
        "titulo": titulo,
        "tipo": "lead_ego",  # o cron `leads-compra-para-ego` fecha-a quando a lead entra no eGO
        "agente": agente,
        "descricao": (
            f"{'Lead da Meta' if lead.get('origem') == 'meta' else 'Lead'} "
            "qualificada pelo assistente "
            f"(interesse: {cliente.get('tipo_interesse')}, "
            f"orçamento: {cliente.get('orcamento')}, "
            f"zona: {cliente.get('zona_preferida')}). "
            "Criar o contacto no eGO e associar a oportunidade."
            + (f"\n\nO que a pessoa disse: {resumo}" if resumo else "")
        ),
    }).execute()
    logger.info("Lead %s qualificada (cliente %s)", lead["id"], cliente.get("id"))

    # A tarefa é o registo; isto é o toque no ombro. Uma lead imobiliária é
    # perecível e ninguém tem o painel aberto às 23h. `notificar` engole os
    # próprios erros de propósito — ver `app/notificacoes.py`.
    nome_agente = _NOME_AGENTE.get(agente, "o assistente")
    notificar(
        f"Lead qualificada — {quem}",
        "\n".join((
            f"Uma lead acabou de qualificar na conversa com {nome_agente}.",
            "",
            f"Nome:      {cliente.get('nome') or '—'}",
            f"Telefone:  {telefone or '—'}",
            f"Email:     {email or '—'}",
            f"Interesse: {cliente.get('tipo_interesse') or '—'}",
            f"Orçamento: {cliente.get('orcamento') or '—'}",
            f"Zona:      {cliente.get('zona_preferida') or '—'}",
            "",
            f"Imóvel do anúncio: {lead.get('imovel_ref') or '—'}",
            "",
            *(("O que a pessoa disse:", resumo, "") if resumo else ()),
            "Passo seguinte: criar o contacto no eGO e associar a oportunidade.",
            "A tarefa também está no painel.",
        )),
        imovel_ref=lead.get("imovel_ref"),
    )


def promover_lead_do_cliente(cliente: dict | None, agente: str | None = None) -> None:
    """Promove a lead que ACABOU de ser criada para este cliente, se o perfil já está completo.

    `_promover_lead` corre dentro de `find_or_create_cliente`, **antes** de
    `tools._criar_lead_se_preciso` criar a lead (`nova`) no mesmo `guardar_dados_cliente`,
    e só olha a `contactada`; `promover_se_qualificada` (fim do turno) só corre com
    telefone de canal. Resultado, medido a 07/10: das 25 leads criadas por assistentes
    nenhuma foi qualificada, incluindo a do chat do site com tipo + orçamento + zona.
    Chamada depois de a lead existir, serve WhatsApp e site com o mesmo código.

    Síncrona (corre em executor, via `tools._run`). Idempotente: depois de `qualificada`
    a lead já não bate no filtro, por isso a tarefa e o email saem uma vez. Nunca levanta:
    falhar aqui não pode derrubar a gravação do cliente (já feita) nem a conversa.
    """
    if not lead_qualificada(cliente):
        return
    try:
        _promover_lead(get_supabase(), cliente, _ESTADOS_LEAD_ABERTA, agente=agente)
    except Exception:
        logger.exception("Falha ao promover lead do cliente %s", (cliente or {}).get("id"))


# Uma lead da Meta responde ao template quando lhe apetece. A thread semeada
# expira às 48h (`conversation._CONVERSATION_TTL_HOURS`) e a partir daí a
# resposta ("Sim", "Olá") deixa de ter routing colado e cai no A2. Esta janela
# cobre esse intervalo sem forçar o A1 para sempre a quem já foi trabalhado.
_JANELA_LEAD_DIAS = 60  # 30 até 12/12: a lead em `pausa` pediu contacto daí a 60 dias (lead-pausa-resumo.md)
#
# `sem_resposta` conta como aberta: é o estado que o follow-up das 48h escreve, e
# quer dizer "desistimos de insistir", não "não falar com esta pessoa". Quem
# responde uma semana depois tem de manter a A1 e o `imovel_ref` do anúncio.
# Como esta mesma tupla é o filtro de `promover_se_qualificada`, uma resposta
# tardia que traga o MQL completo continua a ser promovida.
#
# `pausa` (achado 28/09) pelo mesmo motivo: sem isto, `lead_aberta` devolvia
# `None` quando a pessoa voltasse a escrever, e ela chegava ao A2 sem contexto
# do imóvel — exactamente o que aconteceria a alguém "sem_resposta".
_ESTADOS_LEAD_ABERTA = ("nova", "contactada", "sem_resposta", "pausa")


# `ficha` (respostas do formulário da Meta) → colunas do MQL. Vive aqui, ao lado
# de `_CAMPOS_MQL`, porque tem dois leitores: o endpoint de semeadura
# (`api/leads_meta.py`, hoje inerte) e o contexto que o `engine` monta quando a
# lead responde sem ter havido semeadura.
#
# Os alias vieram do que `leads_angariacao` já usava. **São palpites**: o
# formulário de venda do Meta Lead Ads ainda não existe. Se os nomes reais não
# baterem, o A1 fica sem contexto e a lead nunca é qualificada — confirmar os
# campos antes de assumir que este mapa cobre alguma coisa.
_ALIAS_FICHA = {
    "tipo_interesse": ("tipo_interesse", "tipo_imovel", "interesse"),
    "orcamento": ("orcamento", "expectativa_preco", "valor_expectativa"),
    "zona_preferida": ("zona_preferida", "zona", "freguesia", "local"),
}


def campos_mql_da_ficha(ficha: dict | None) -> dict:
    """Os três campos do MQL, tirados da ficha seja qual for o alias usado."""
    if not isinstance(ficha, dict):
        return {}
    campos = {}
    for coluna, chaves in _ALIAS_FICHA.items():
        for chave in chaves:
            valor = ficha.get(chave)
            if valor not in (None, ""):
                campos[coluna] = valor
                break
    return campos


async def motivos_escalados(conversa_id: str | None) -> list[str]:
    """Motivos já escalados a um humano nesta conversa (`agente_tarefas` tipo `escalar`, só as PENDENTES: uma tarefa
    fechada já foi tratada e uma escalada nova não deve ser dada como feita, 12/12),
    distintos e ORDENADOS (texto estável: a nota que daqui sai vai no system prompt e uma
    ordem instável partia a cache). Falha aberta: sem saber, devolve [] e o turno corre
    como antes — ao contrário do nudge, o erro aqui não envia nada a ninguém."""
    if not conversa_id:
        return []

    def _fetch():
        return (
            get_supabase().table("agente_tarefas").select("motivo")
            .eq("conversa_id", conversa_id).eq("tipo", "escalar").eq("estado", "pendente").execute()
        )

    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, _fetch)
    except Exception:
        logger.exception("Falha a consultar escaladas da conversa %s", conversa_id)
        return []
    return sorted({(t.get("motivo") or "").strip()[:80] for t in resp.data} - {""})


# Tools de registo: repeti-las à toa duplica efeitos (tarefa, email) ou gasta turnos. A pesquisa
# de imóveis fica de fora de propósito — repetir uma pesquisa é normal.
_TOOLS_DE_REGISTO = ("encerrar_lead", "escalar_para_humano", "guardar_dados_cliente", "pedir_visita")


async def tools_ja_usadas(conversa_id: str | None) -> list[str]:
    """Tools de registo já usadas nesta conversa, lidas de `agente_interacoes.tools_usadas`
    (o `tool_use` não fica no histórico, o modelo não sabe que já correram). Distintas e
    ORDENADAS, para o texto do prompt ser estável. Falha aberta: erro -> []."""
    if not conversa_id:
        return []

    def _fetch():
        return (
            get_supabase().table("agente_interacoes").select("tools_usadas")
            .eq("conversa_id", conversa_id).execute()
        )

    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, _fetch)
    except Exception:
        logger.exception("Falha a consultar tools usadas da conversa %s", conversa_id)
        return []
    usadas = {t for linha in resp.data for t in (linha.get("tools_usadas") or [])}
    return sorted(usadas & set(_TOOLS_DE_REGISTO))


async def lead_aberta(telefone: str | None) -> dict | None:
    """A lead ainda em aberto deste número, ou `None`.

    Ponto único da consulta: serve o router (`agente_de_lead`) e o contexto que
    o `engine` monta ao primeiro turno. Devolve `None` em qualquer falha —
    incluindo a tabela ainda não existir — para tudo continuar a decidir como
    decidia antes.
    """
    numero = normalizar_telefone(telefone)
    if not numero:
        return None

    limite = (datetime.now(timezone.utc) - timedelta(days=_JANELA_LEAD_DIAS)).isoformat()

    def _fetch():
        return (
            get_supabase()
            .table("leads")
            .select("id,tipo,nome,ficha,template_enviado,imovel_ref")
            .in_("telefone", variantes_telefone(numero))
            .in_("estado", list(_ESTADOS_LEAD_ABERTA))
            .gte("criado_em", limite)
            .limit(1)
            .execute()
        )

    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, _fetch)
    except Exception:
        logger.exception("Falha a procurar lead para %s", numero)
        return None

    return resp.data[0] if resp.data else None


async def contacto_meta_aberto(telefone: str | None, tipo_contacto: str) -> dict | None:
    """Contacto da Meta ainda em aberto deste número, para um dado `tipo_contacto`
    (`'recrutamento'` ou `'vendedor'`), ou `None`.

    Espelha `lead_aberta`, mas contra `contactos` — é onde `lead_meta_recrutamento`
    e `lead_meta_angariacao` (RPCs) escrevem, nunca em `leads`. Sem estado
    equivalente a `_ESTADOS_LEAD_ABERTA` (nem recrutamento nem angariação via
    Meta têm hoje forma de "fechar" um contacto); fica só a janela de tempo e
    o template já enviado.

    A janela conta a partir de `template_enviado_em`, não `criado_em` —
    `contactos` é escrita por 3+ pipelines diferentes (scraper, Miguel, RPCs
    da Meta) e uma RPC pode "linkar" um contacto com anos (`criado_em` de
    2017, por exemplo). Contar a partir de `criado_em` fazia a janela nunca
    bater para esses casos — o contacto ficava sempre "fora da janela" mesmo
    tendo recebido o template hoje. Achado ao vivo 25/09 (Sandra Pinto: RPC
    linkou-a, ela respondeu ao template, caiu no router genérico em vez da
    Inês).
    """
    numero = normalizar_telefone(telefone)
    if not numero:
        return None

    limite = (datetime.now(timezone.utc) - timedelta(days=_JANELA_LEAD_DIAS)).isoformat()

    def _fetch():
        # `telefone`/`telemovel` por quem escreveu (achado 28/09): scraper só
        # grava `telemovel`, `_espelhar_em_contactos` só `telefone`, as RPCs
        # da Meta gravam os dois. Procurar só `telefone` deixava de fora um
        # contacto que só tivesse `telemovel` — sem prova de ter acontecido
        # em produção (RPCs sempre preenchem os dois ao ligar), mas é o
        # mesmo tipo de assunção frágil que já rebentou com `criado_em` a
        # 25/09 (Sandra Pinto).
        variantes = ",".join(variantes_telefone(numero))
        return (
            get_supabase()
            .table("contactos")
            .select("id,nome,template_enviado,respondeu_em")
            .or_(f"telefone.in.({variantes}),telemovel.in.({variantes})")
            .contains("tipo_contacto", [tipo_contacto])
            .not_.is_("template_enviado_em", "null")
            .gte("template_enviado_em", limite)
            .limit(1)
            .execute()
        )

    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, _fetch)
    except Exception:
        logger.exception("Falha a procurar contacto '%s' para %s", tipo_contacto, numero)
        return None

    return resp.data[0] if resp.data else None


async def agente_de_lead(telefone: str | None) -> str | None:
    """Assistente dono da lead/candidato/contacto ainda em aberto deste
    número, ou `None`.

    Devolve `None` em qualquer outro caso, para o router decidir como decidia.
    """
    lead = await lead_aberta(telefone)
    if lead:
        tipo = lead.get("tipo")
        if tipo in ("compra", "arrendamento"):
            return "a1_vendedor"
        if tipo == "angariacao":
            return "a4_angariador"
        if tipo == "recrutamento":
            return "a3_recrutamento"
        return None
    if await contacto_meta_aberto(telefone, "recrutamento"):
        return "a3_recrutamento"
    if await contacto_meta_aberto(telefone, "vendedor"):
        return "a4_angariador"
    return None


# ── Lead que escreve de OUTRO número (docs/fases/lead-outro-numero-plano.md) ─────────────────────────────────────────────────
# A mensagem pré-preenchida da Meta traz o email e o nome do formulário; é com eles que se acha a lead quando o número que
# escreve não é o do formulário (C4/C5 de 06/12: 12 de 36 conversas em 21 dias, 8 abriram na Maria sem contexto).

_CAMPO_FORMULARIO_RE = re.compile(r"^\s*(Email|Full name|Phone number)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def dados_do_formulario(texto: str | None) -> dict | None:
    """`{"email", "nome", "telefone"}` (o que vier) da mensagem pré-preenchida da Meta; `None` para qualquer outro texto."""
    if not e_mensagem_pre_preenchida(texto):
        return None
    campos = {c.lower(): v for c, v in _CAMPO_FORMULARIO_RE.findall(texto)}
    dados = {
        "email": normalizar_email(campos.get("email")),
        "nome": " ".join(campos.get("full name", "").split()).casefold() or None,
        "telefone": normalizar_telefone(campos.get("phone number")),
    }
    return dados if dados["email"] else None  # sem email não há como achar a lead (o nome sozinho nunca identifica)


def _nome_compativel(candidato: dict, nome: str | None) -> bool:
    nome_c = " ".join(str(candidato.get("nome") or "").split()).casefold()
    return not (nome and nome_c and nome != nome_c)


async def telefone_da_lead_pelo_formulario(texto: str | None, primeira_mensagem: str | None = None) -> str | None:
    """Telefone (9 dígitos) da lead da Meta que escreveu de um número diferente do formulário, ou `None`.

    O chamador só a usa quando o número que escreve não tem lead (`agente_de_lead` vazio). Os dados vêm da mensagem atual ou, nos turnos
    seguintes, da 1.ª mensagem da conversa (`primeira_mensagem`). Acha a lead aberta por email exato, confirmado pelo nome
    (um contradizer rejeita); mais de um telefone possível = ambíguo = `None`. Nunca levanta: falhar é o comportamento de antes."""
    try:
        dados = dados_do_formulario(texto) or dados_do_formulario(primeira_mensagem)
        if not dados:
            return None
        limite = (datetime.now(timezone.utc) - timedelta(days=_JANELA_LEAD_DIAS)).isoformat()
        email = dados["email"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # ilike: sem curingas

        def _fetch():
            sb = get_supabase()
            leads = (
                sb.table("leads").select("telefone,nome").ilike("email", email)
                .in_("estado", list(_ESTADOS_LEAD_ABERTA)).gte("criado_em", limite).limit(5).execute().data
            )
            if leads:
                return leads
            return (  # recrutamento e angariação só vivem em `contactos`
                sb.table("contactos").select("telefone,telemovel,nome").ilike("email", email)
                .overlaps("tipo_contacto", ["recrutamento", "vendedor"])
                .not_.is_("template_enviado_em", "null").gte("template_enviado_em", limite).limit(5).execute().data
            )

        linhas = await asyncio.get_event_loop().run_in_executor(None, _fetch)
        numeros = {
            normalizar_telefone(l.get("telefone") or l.get("telemovel"))
            for l in linhas if _nome_compativel(l, dados["nome"])
        } - {None}
        return numeros.pop() if len(numeros) == 1 else None
    except Exception:
        logger.exception("Falha a achar a lead pelo formulário")
        return None


async def marcar_contacto_respondeu(contacto_id: str) -> None:
    """Regista a primeira resposta de um candidato de recrutamento.

    Espelha `marcar_lead_respondeu` — mesmo propósito, tabela `contactos`.
    Sem isto o follow-up diário reenviaria a quem já está a falar com a Inês.
    """
    agora = datetime.now(timezone.utc).isoformat()

    def _marcar():
        return (
            get_supabase()
            .table("contactos")
            .update({"respondeu_em": agora})
            .eq("id", contacto_id)
            .is_("respondeu_em", "null")
            .execute()
        )

    try:
        await asyncio.get_event_loop().run_in_executor(None, _marcar)
    except Exception:
        logger.exception("Falha a marcar resposta do contacto %s", contacto_id)


async def marcar_lead_respondeu(lead_id: str, conversa_id: str | None) -> None:
    """Regista a **primeira** resposta da lead (migration 0027).

    Sem isto, uma lead que responde mas não qualifica fica `contactada` —
    indistinguível de uma que nunca respondeu — e o follow-up às 48h mandava
    segunda mensagem a quem já está a falar com o A1.

    O filtro `respondeu_em is null` faz duas coisas de uma vez: guarda o
    primeiro turno em vez do último, e evita ter de ler antes de escrever.
    """
    agora = datetime.now(timezone.utc).isoformat()
    dados = {"respondeu_em": agora, "atualizado_em": agora}
    if conversa_id:
        dados["conversa_id"] = conversa_id

    def _marcar():
        return (
            get_supabase()
            .table("leads")
            .update(dados)
            .eq("id", lead_id)
            .is_("respondeu_em", "null")
            .execute()
        )

    try:
        await asyncio.get_event_loop().run_in_executor(None, _marcar)
    except Exception:
        # Corre depois de a resposta já ter ido para o cliente. Falhar aqui
        # custa um follow-up a mais, não uma conversa.
        logger.exception("Falha a marcar resposta da lead %s", lead_id)


async def promover_se_qualificada(telefone: str | None, agente: str | None = None) -> None:
    """Promove ao fim do turno a lead cujo perfil já veio completo do formulário.

    `_promover_lead` só corre de dentro de `find_or_create_cliente`, que exige
    que o assistente **escreva** dados do cliente. Quando o formulário da Meta
    já trouxe os três campos do MQL — o caso normal, não a excepção — o A1 não
    tem nada para escrever, nunca chama, e a lead ficava por qualificar para
    sempre. A condição real é "respondeu" **e** "perfil completo"; o fim de um
    turno de `engine.responder` é o único sítio que sabe as duas coisas.

    Aceita `nova` além de `contactada`: aqui o turno é prova directa de que a
    pessoa respondeu, ao contrário da semeadura, que corre antes disso. Apanha
    assim a lead que escreve sem nunca ter recebido template.
    """
    numero = normalizar_telefone(telefone)
    if not numero:
        return

    def _run():
        supabase = get_supabase()
        resp = (
            supabase.table("agente_clientes")
            .select("id,nome,telefone,email,tipo_interesse,orcamento,zona_preferida,notas")
            .in_("telefone", variantes_telefone(numero))
            .limit(1)
            .execute()
        )
        cliente = resp.data[0] if resp.data else None
        if lead_qualificada(cliente):
            _promover_lead(supabase, cliente, _ESTADOS_LEAD_ABERTA, agente=agente)

    try:
        await asyncio.get_event_loop().run_in_executor(None, _run)
    except Exception:
        # Corre depois de a resposta estar entregue ao cliente: falhar aqui não
        # pode derrubar a conversa. Repete-se no turno seguinte na mesma.
        logger.exception("Falha ao promover lead de %s", numero)


_MOTIVOS_ENCERRAMENTO = ("engano", "sem_interesse", "pausa")


async def encerrar_lead_do_telefone(
    telefone: str | None, motivo: str, nota: str | None = None
) -> bool:
    """Regista o desfecho da lead deste número. Desfecho "Engano"/"Sem
    interesse" da spec §2.2, mais "pausa" (achado 28/09 — Sandra Nascimento,
    problema de saúde em família, pediu para não ser contactada por 60 dias).

    A spec diz "Regista o contacto na base de dados com o estado 'engano'. Sem
    mais ações" — e é à letra: nem cliente, nem tarefa, nem email. O único efeito
    é o estado, e o estado é o que faz a pessoa deixar de ser perseguida:
    `engano`/`sem_interesse` estão em `ESTADOS_FECHADOS`, logo `lead_aberta`
    passa a devolver `None` (o router larga a A1), `_criar_lead_se_preciso` não
    reabre, e o follow-up das 48h filtra por `estado in (nova, contactada)`.

    `pausa` fica de fora de propósito, mesmo princípio do `sem_resposta`: a
    pessoa continua interessada, só não agora — fechar rompia `lead_aberta` e
    ela chegava ao A2 sem contexto quando voltasse a escrever. O único
    consumidor de `pausa` é o nudge (`nudge._pode_enviar_a1`), que passa a
    recusar enviar. Sem expiração automática: ao fim do prazo que ela pediu,
    ou volta a escrever (routing normal, sem nudge), ou ninguém a incomoda —
    aceitável, é melhor que insistir.

    Quem decide o desfecho é o modelo, via tool; quem escreve é isto. Só mexe
    em leads abertas: uma segunda chamada sobre algo já fechado/pausado não
    reescreve o motivo original.
    """
    numero = normalizar_telefone(telefone)
    if not numero or motivo not in _MOTIVOS_ENCERRAMENTO:
        return False

    # A recusa fica gravada em `contactos` mesmo sem linha em `leads` (angariação e recrutamento só vivem lá): foi isso
    # que deixou o nudge escrever a quem tinha dito que não (24/10, pedido #49).
    marcados = await asyncio.get_event_loop().run_in_executor(None, marcar_nao_contactar, numero)

    agora = datetime.now(timezone.utc).isoformat()
    dados = {"estado": motivo, "atualizado_em": agora}
    if nota:
        dados["notas"] = nota

    def _fechar():
        return (
            get_supabase()
            .table("leads")
            .update(dados)
            .in_("telefone", variantes_telefone(numero))
            .in_("estado", list(_ESTADOS_LEAD_ABERTA))
            .execute()
        )

    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, _fechar)
    except Exception:
        logger.exception("Falha a encerrar lead de %s (%s)", numero, motivo)
        return marcados > 0

    fechadas = len(resp.data or [])
    logger.info("Lead de %s encerrada como '%s' (%d linha(s) em leads, %d contacto(s) marcados)", numero, motivo, fechadas, marcados)
    return fechadas > 0 or marcados > 0


def visita_permitida(orcamento: float | None, preco: float | None) -> bool:
    """Regra dos 80% (spec §3.2 SV).

    Limiar inclusivo: a spec dá o exemplo de €240k sobre €300k a avançar
    (com ressalva verbal do assistente). Sem orçamento declarado recusa —
    a spec manda insistir e, se o cliente persistir, escalar.
    Sem preço recusa também, em vez de dividir por zero.
    """
    if not orcamento or not preco or preco <= 0:
        return False
    return orcamento / preco >= _LIMIAR_VISITA


def _procurar_cliente(supabase, telefone: str | None, email: str | None, nome: str | None):
    """Telefone -> email -> nome, a ordem de prioridade da spec §2.7."""
    if telefone:
        resp = (
            supabase.table("agente_clientes")
            .select("id,nome,telefone,email")
            .in_("telefone", variantes_telefone(telefone))
            .limit(1)
            .execute()
        )
        if resp.data:
            return resp.data[0]

    if email:
        resp = (
            supabase.table("agente_clientes")
            .select("id,nome,telefone,email")
            .eq("email", email)
            .limit(1)
            .execute()
        )
        if resp.data:
            return resp.data[0]

    # Nome é só confirmação (spec §2.7) — mas é preciso tentá-lo mesmo quando
    # há telefone ou email que não deram correspondência.
    #
    # Bug real (2026-08-03): `guardar_dados_cliente` gravava o nome sem
    # telefone (o modelo nem sempre o passa) e, no turno seguinte,
    # `agendar_visita` trazia o telefone. A procura por telefone falhava e a
    # procura por nome era saltada — duas linhas para a mesma pessoa. É o
    # padrão normal de uma conversa: dados parciais primeiro, completos depois.
    #
    # Só se aceita a correspondência por nome quando o registo encontrado
    # **não contradiz** os identificadores que trazemos: telefone/email vazios
    # ou iguais. Dois "João Silva" com telefones diferentes continuam a ser
    # duas pessoas — a spec proíbe fundir por nome sozinho.
    if nome:
        resp = (
            supabase.table("agente_clientes")
            .select("id,nome,telefone,email")
            .ilike("nome", nome.strip())
            .limit(5)
            .execute()
        )
        for candidato in resp.data or []:
            if _compativel(candidato, telefone, email):
                return candidato

    return None


def _compativel(candidato: dict, telefone: str | None, email: str | None) -> bool:
    """O candidato pode ser a mesma pessoa? Só se nada contradisser."""
    tel_c = normalizar_telefone(candidato.get("telefone"))
    if telefone and tel_c and tel_c != telefone:
        return False
    email_c = normalizar_email(candidato.get("email"))
    if email and email_c and email_c != email:
        return False
    return True


_TIPO_CONTACTO = {
    "compra": "comprador",
    "arrendamento": "comprador",
    "venda": "vendedor",
    "recrutamento": "recrutamento",
}


def _espelhar_em_contactos(
    supabase, *, nome, telefone, email, agente, tipo_interesse
) -> None:
    """Espelho aditivo em `contactos` (2026-09-21, pedido do utilizador —
    ver `docs/fases/contactos-unificado-assistentes-plano.md`, Opção B).

    `contactos` tem dois escritores de fora (scraper + pipeline do Miguel) e
    `(nome, criado_em)` como chave suave — nada confiável para dedup contra
    dados alheios. Por isso esta função **nunca mexe numa linha que não seja
    dela**: só procura/actualiza onde `agente is not null`. Uma pessoa já
    existente no `contactos` do Miguel ganha uma segunda linha, atribuída a
    nós — não junta as duas, mas também nunca lhe corrompe a dele.

    Best-effort só nisto: quem chama envolve em try/except, uma falha aqui
    nunca pode derrubar a escrita (essa sim crítica) em `agente_clientes`.
    """
    if not agente or (not telefone and not email):
        return

    q = supabase.table("contactos").select("id,nome,tipo_contacto").not_.is_("agente", "null")
    q = q.in_("telefone", variantes_telefone(telefone)) if telefone else q.eq("email", email)
    existente = (q.limit(1).execute().data or [None])[0]

    tipo = _TIPO_CONTACTO.get(tipo_interesse)

    if existente:
        tipos = set(existente.get("tipo_contacto") or [])
        if tipo:
            tipos.add(tipo)
        dados = {"agente": agente, "tipo_contacto": sorted(tipos)}
        if nome and not existente.get("nome"):
            dados["nome"] = nome
        if telefone:
            # `telefone`/`telemovel` são a mesma coisa para nós — gravar as
            # duas evita cegar quem só leia uma (achado 28/09).
            dados["telemovel"] = telefone
        supabase.table("contactos").update(dados).eq("id", existente["id"]).execute()
    else:
        dados = {
            "nome": nome,
            "telefone": telefone,
            "telemovel": telefone,
            "email": email,
            "agente": agente,
            "estado": "nova",
            "criado_em": datetime.now(timezone.utc).isoformat(),
            "tipo_contacto": [tipo] if tipo else [],
        }
        dados = {k: v for k, v in dados.items() if v is not None}
        supabase.table("contactos").insert(dados).execute()


async def find_or_create_cliente(
    nome: str | None = None,
    telefone: str | None = None,
    email: str | None = None,
    agente: str | None = None,
    **campos,
) -> dict | None:
    """Devolve o cliente existente (actualizado) ou cria um novo.

    Devolve `None` sem telefone nem email — nome sozinho não é um contacto.
    É assim que o banco de ensaio do painel (participante `painel_a1_vendedor`,
    sem telefone) não polui `agente_clientes`.

    Bug real (2026-09-02, chat do site): o gate antigo aceitava `nome`
    sozinho como identificador (`not telefone and not email and not nome`),
    ao contrário do que este docstring sempre disse. No WhatsApp nunca dava
    para ver — `contexto.get("telefone")` preenche sempre, é o próprio
    número do participante. No site, um visitante que só diga o nome fazia
    nascer um cliente sem contacto nenhum e, por causa do `tipo_interesse`,
    uma lead atrás dele — impossível de voltar a contactar. `_procurar_cliente`
    continua a usar o nome para desempate (spec §2.7); só a criação exige
    telefone ou email.
    """
    telefone = normalizar_telefone(telefone)
    email = normalizar_email(email)
    if not telefone and not email:
        return None

    dados = {"nome": nome, "telefone": telefone, "email": email, **campos}
    dados = {k: v for k, v in dados.items() if v is not None}

    def _run():
        supabase = get_supabase()
        existente = _procurar_cliente(supabase, telefone, email, nome)

        if existente:
            resp = (
                supabase.table("agente_clientes")
                .update(dados)  # grava já na forma normalizada
                .eq("id", existente["id"])
                .execute()
            )
            cliente = resp.data[0] if resp.data else existente
        else:
            resp = supabase.table("agente_clientes").insert(dados).execute()
            cliente = resp.data[0] if resp.data else None

        # A promoção nunca pode derrubar a gravação do cliente nem a conversa em
        # curso: se a `leads` não existir (migration 0021 por aplicar) ou falhar,
        # fica o aviso e o cliente é devolvido na mesma.
        if lead_qualificada(cliente):
            try:
                _promover_lead(supabase, cliente, agente=agente)
            except Exception:
                logger.exception("Falha ao promover lead (cliente=%s)", cliente.get("id"))

        try:
            _espelhar_em_contactos(
                supabase,
                nome=nome,
                telefone=telefone,
                email=email,
                agente=agente,
                tipo_interesse=campos.get("tipo_interesse"),
            )
        except Exception:
            logger.exception("Falha ao espelhar em contactos (cliente=%s)", cliente.get("id") if cliente else None)

        return cliente

    try:
        cliente = await asyncio.get_event_loop().run_in_executor(None, _run)
    except Exception:
        logger.exception("Falha ao guardar cliente (telefone=%s)", telefone)
        return None

    if cliente:
        logger.info("Cliente %s (telefone=%s)", cliente.get("id"), telefone)
    return cliente


def demo() -> None:
    """Auto-verificação das funções puras. `python -m app.agents.broker.guards`"""
    assert normalizar_telefone("+351 912 345-678") == "912345678"
    assert normalizar_telefone("00351912345678") == "912345678"
    assert normalizar_telefone("351912345678") == "912345678"
    assert normalizar_telefone("912345678") == "912345678"
    assert normalizar_telefone("") is None
    assert normalizar_telefone(None) is None

    assert normalizar_email("  A@B.COM ") == "a@b.com"
    assert normalizar_email(None) is None

    assert visita_permitida(240000, 300000) is True  # limiar exacto: avança
    assert visita_permitida(239999, 300000) is False
    assert visita_permitida(None, 300000) is False
    assert visita_permitida(100000, None) is False
    assert visita_permitida(100000, 0) is False

    print("guards OK")


if __name__ == "__main__":
    demo()
