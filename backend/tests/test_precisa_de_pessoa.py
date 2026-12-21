"""Pedido #20: rede em código quando o modelo não escala uma mensagem que precisa de uma pessoa
(`docs/fases/escalar-aviso-imediato-plano.md`). Sem rede: `execute_tool` é um duplo."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.broker import engine  # noqa: E402
from app.agents.broker.guards import precisa_de_pessoa  # noqa: E402


@pytest.mark.parametrize("texto,motivo", [
    ("Olá, Amanhã pelas 18:30 poderá visitar o apartamento da Rua do Matadouro.", "mensagem para a equipa"),
    ("Confirmo a visita de amanhã às 18:30", "mensagem para a equipa"),
    ("Não vou poder estar na visita de sexta, podemos desmarcar?", "mensagem para a equipa"),
    ("Pode ser às 19:00 em vez das 18:30 na visita?", "mensagem para a equipa"),
    ("Bom dia, a visita de hoje às 15h mantém-se?", "mensagem para a equipa"),
    ("Sou o proprietário do apartamento da Rua X, queria saber como vai a venda", "mensagem para a equipa"),
    ("Passe-me por favor à consultora Sandra, preciso de falar com ela", "mensagem para a equipa"),
    ("Gostava de falar com uma pessoa, não com um robô", "mensagem para a equipa"),
    ("Quero fazer uma proposta de 250 mil euros pelo FH2572", "proposta de compra"),
    ("Estou muito desiludido, ninguém me responde há uma semana", "reclamação"),
    ("Vou ao escritório na quarta-feira", "vem ao escritório"),
    ("Quero passar aí no escritório", "vem ao escritório"),
    ("Vou aí amanhã de manhã", "vem ao escritório"),
    ("Posso ir à agência?", "vem ao escritório"),
    ("I will come to your office on Wednesday", "vem ao escritório"),
    ("Thank you I will come your office Wednesday ok", "vem ao escritório"),
    ("Quero apresentar uma reclamação", "reclamação"),
])
def test_deteta_o_que_precisa_de_uma_pessoa(texto, motivo):
    assert precisa_de_pessoa(texto) == motivo


@pytest.mark.parametrize("texto", [
    "Quero saber mais sobre o T3 em Buarcos", "Olá, bom dia", "Que imóveis têm para comprar na Figueira da Foz até 200 mil?",
    "Queria visitar o FH2572 no sábado de manhã", "Qual o preço?", "Obrigado, até breve", "Tenho um orçamento de 250 mil", "", None,
    "Onde fica o escritório?", "Qual o horário da agência?", "Quero visitar o apartamento FH2588", "I want to visit the apartment", "Can I see the photos?",
])
def test_nao_dispara_em_conversa_normal(texto):
    assert precisa_de_pessoa(texto) is None


CTX = {"canal": "whatsapp", "telefone": "912345678", "agente": "a1_vendedor", "conversa_id": "c-1"}


@pytest.fixture
def chamadas(monkeypatch):
    registo = []

    async def _tool(nome, inputs, contexto):
        registo.append((nome, inputs))
        return "ok"

    monkeypatch.setattr(engine, "execute_tool", _tool)
    return registo


def _rede(msg, agente="a1_vendedor", canal="whatsapp", usadas=()):
    return asyncio.run(engine._escalar_se_precisa(msg, agente, canal, list(usadas), CTX))


def test_modelo_nao_registou_nada_o_motor_escala_com_a_mensagem_tal_e_qual(chamadas):
    msg = "Gostava de falar com uma pessoa, não com um robô"
    assert _rede(msg) is True
    (nome, inputs), = chamadas
    assert nome == "escalar_para_humano" and inputs["resumo"] == msg and inputs["telefone"] == "912345678"
    assert inputs["motivo"] == "mensagem para a equipa"


@pytest.mark.parametrize("usadas", [("escalar_para_humano",), ("pedir_visita",), ("encerrar_lead",)])
def test_se_o_modelo_ja_registou_nao_duplica(chamadas, usadas):
    assert _rede("Confirmo a visita de amanhã às 18:30", usadas=usadas) is False and not chamadas


def test_so_whatsapp_matilde_e_maria(chamadas):
    assert _rede("Confirmo a visita de amanhã às 18:30", canal="site") is False
    assert _rede("Confirmo a visita de amanhã às 18:30", agente="a3_recrutamento") is False
    assert _rede("Confirmo a visita de amanhã às 18:30", agente="a4_angariador") is False
    assert _rede("Confirmo a visita de amanhã às 18:30", agente="a2_geral") is True


def test_conversa_normal_nao_escala_e_falha_da_tool_nao_levanta(chamadas, monkeypatch):
    assert _rede("Quero saber mais sobre o T3 em Buarcos") is False and not chamadas

    async def _rebenta(*a):
        raise RuntimeError("bd em baixo")

    monkeypatch.setattr(engine, "execute_tool", _rebenta)
    assert _rede("Estou muito desiludido, ninguém me responde") is False


# ── «Sim» à oferta de contacto da consultora (C6, 29/11) ─────────────────────────────────────────────────────────────────────

OFERTA = "A consultora responsável pelo imóvel pode enviar-lhe o vídeo. Quer que lhe entre em contacto?"


@pytest.mark.parametrize("msg,oferta,esperado", [
    ("Sim", OFERTA, True), ("sim, por favor", OFERTA, True), ("Pode ser", OFERTA, True), ("Claro!", OFERTA, True),
    ("Sim", "Quer que lhe passe o contacto para ela entrar em contacto consigo?", True),
    ("Sim", "Prefere que o responsável lhe ligue?", True),
    ("Não", OFERTA, False), ("Sim, mas só amanhã?", OFERTA, False), ("Sim quero saber o preço e a localização", OFERTA, False),
    ("Sim", "Qual o seu orçamento?", False), ("Sim", "Quer visitar o imóvel?", False),
    ("Sim", "Ainda está interessado? Fico a postos para continuar, ou diga-me só que não.", False), ("Sim", None, False),
])
def test_sim_curto_a_oferta_de_contacto_da_consultora(msg, oferta, esperado):
    from app.agents.broker import guards
    assert guards.aceitou_contacto(msg, oferta) is esperado


def test_rede_escala_o_sim_a_oferta_de_contacto_quando_o_modelo_nao_registou(chamadas):
    assert asyncio.run(engine._escalar_se_precisa("Sim", "a1_vendedor", "whatsapp", [], CTX, OFERTA)) is True
    (nome, inputs), = chamadas
    assert nome == "escalar_para_humano" and inputs["motivo"] == "pedido de contacto da consultora" and inputs["resumo"] == "Sim"


def test_rede_nao_escala_o_sim_sem_oferta_nem_se_o_modelo_ja_registou(chamadas):
    assert asyncio.run(engine._escalar_se_precisa("Sim", "a1_vendedor", "whatsapp", [], CTX, "Qual o seu orçamento?")) is False
    assert asyncio.run(engine._escalar_se_precisa("Sim", "a1_vendedor", "whatsapp", ["escalar_para_humano"], CTX, OFERTA)) is False
    assert asyncio.run(engine._escalar_se_precisa("Sim", "a1_vendedor", "site", [], CTX, OFERTA)) is False
    assert not chamadas


def test_nota_da_visita_registada_proibe_repetir_o_dia_a_cada_resposta():
    """C3 (29/11): 40 respostas seguidas a acabar em «Até quarta-feira, <nome>!»."""
    nota = engine._nota_de_estado([], ["pedir_visita"])
    assert "não o repitas" in nota and "até <dia>" in nota and "responde só ao que a pessoa perguntou" in nota


# ── Rede na voz (02/12, voz-rede-em-codigo-plano.md) ─────────────────────────────────────────────────────────────────────────

OFERTA_VOZ = "Com um orçamento de 300 mil euros, um consultor vai identificar as melhores opções. Um consultor pode ligar-lhe para este mesmo número?"
CTX_VOZ = {**CTX, "canal": "voz"}


@pytest.mark.parametrize("msg", ["Sim, pode ligar.", "Sim, o corretor pode me ligar para este número.", "Sim, pode.", "Sim, prefiro."])
def test_voz_sim_a_pergunta_da_chamada_e_pedido_de_contacto(msg):
    from app.agents.broker import guards
    assert guards.aceitou_contacto(msg, OFERTA_VOZ, "voz") is True


def test_voz_aceita_mais_palavras_que_o_texto_e_nao_aceita_outras_perguntas():
    from app.agents.broker import guards
    msg = "Sim, o corretor pode me ligar para este número."
    assert guards.aceitou_contacto(msg, OFERTA_VOZ, "whatsapp") is False  # 30 caracteres no texto
    assert guards.aceitou_contacto("Sim, moradia.", "Que tipologia procura, apartamento ou moradia?", "voz") is False
    assert guards.aceitou_contacto("Não quero muito esse número.", OFERTA_VOZ, "voz") is False


def test_voz_robo_sozinho_nao_escala_mas_pedir_pessoa_sim():
    from app.agents.broker import guards
    assert guards.precisa_de_pessoa("Isto é um robô?", "voz") is None
    assert guards.precisa_de_pessoa("Isto é um robô?", "whatsapp") == "mensagem para a equipa"  # o texto não muda
    assert guards.precisa_de_pessoa("Não quero falar com um robô", "voz") == "mensagem para a equipa"
    assert guards.precisa_de_pessoa("Quero falar com um consultor", "voz") == "mensagem para a equipa"


@pytest.mark.parametrize("agente", ["a1_vendedor", "a2_geral", "a3_recrutamento", "a4_angariador"])
def test_voz_rede_vale_para_os_4_assistentes_e_so_o_whatsapp_fica_com_2(chamadas, agente):
    assert asyncio.run(engine._escalar_se_precisa("Sim, pode ligar.", agente, "voz", [], CTX_VOZ, OFERTA_VOZ)) is True
    assert chamadas[-1][1]["motivo"] == "pedido de contacto da consultora"
    assert asyncio.run(engine._escalar_se_precisa("Sim", agente, "whatsapp", [], CTX, OFERTA)) is (agente in ("a1_vendedor", "a2_geral"))


def test_voz_escalada_corre_depois_da_frase_e_nao_duplica(chamadas):
    diferir = []
    assert asyncio.run(engine._escalar_se_precisa("Sim, pode ligar.", "a1_vendedor", "voz", [], CTX_VOZ, OFERTA_VOZ, diferir)) is True
    assert not chamadas and len(diferir) == 1  # ainda nada: só depois de a frase sair
    asyncio.run(diferir[0]())
    (nome, inputs), = chamadas
    assert nome == "escalar_para_humano" and inputs["telefone"] == "912345678"
    # se o modelo já escalou neste turno, a rede não faz nada
    outra = []
    assert asyncio.run(engine._escalar_se_precisa("Sim, pode ligar.", "a1_vendedor", "voz", ["escalar_para_humano"], CTX_VOZ, OFERTA_VOZ, outra)) is False and not outra


def test_voz_oferta_partida_em_duas_frases_como_na_chamada_real():
    from app.agents.broker.guards import aceitou_contacto
    oferta = "Um consultor vai analisar as opções e entrar em contacto consigo. Pode ligar-lhe para este mesmo número?"
    for msg in ("Sim, pode ligar para isso.", "Sim, pode me ligar para isso."):
        assert aceitou_contacto(msg, oferta, "voz")
    assert not aceitou_contacto("Sim, pode ligar para isso.", "Ficou tudo registado.", "voz")


def test_voz_sim_que_nao_comeca_por_sim_como_na_chamada_de_04_12():
    from app.agents.broker.guards import aceitou_contacto
    oferta = "Um consultor vai analisar as opções e entrará em contacto consigo. Um consultor pode ligar-lhe para este mesmo número?"
    for msg in ("É sim, pode.", "Disse que pode ser, ok."):
        assert aceitou_contacto(msg, oferta, "voz")
    assert not aceitou_contacto("Não, prefiro que não.", oferta, "voz")
    assert not aceitou_contacto("É moradia.", oferta, "voz")


# ── Voz: quem diz «quero vender» (C3 de 19/12, voz-vender-plano.md) ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("msg", ["Quero vender", "Quero comprar e vender uma casa", "Queria vender a minha casa em Buarcos", "Tenho um apartamento para vender"])
def test_voz_quem_quer_vender_escala_como_angariacao(chamadas, msg):
    from app.agents.broker import guards
    assert guards.precisa_de_pessoa(msg, "voz") == guards.MOTIVO_VENDER_NA_VOZ
    assert asyncio.run(engine._escalar_se_precisa(msg, "a1_vendedor", "voz", [], CTX_VOZ)) is True
    assert chamadas[-1][1]["motivo"] == guards.MOTIVO_VENDER_NA_VOZ
    assert not guards.motivo_de_compra(guards.MOTIVO_VENDER_NA_VOZ)  # não marca interesse de compra


@pytest.mark.parametrize("msg", ["Quero comprar uma casa", "Não quero vender", "Está à venda?", "Quanto vale este anúncio?", "Bom dia"])
def test_voz_quem_so_compra_nao_escala_como_venda(chamadas, msg):
    from app.agents.broker import guards
    assert guards.precisa_de_pessoa(msg, "voz") != guards.MOTIVO_VENDER_NA_VOZ
    assert asyncio.run(engine._escalar_se_precisa(msg, "a1_vendedor", "voz", [], CTX_VOZ)) is False


def test_voz_venda_so_na_voz_e_nao_na_barbara_nem_com_registo_no_turno(chamadas):
    assert asyncio.run(engine._escalar_se_precisa("Quero vender", "a4_angariador", "voz", [], CTX_VOZ)) is False
    assert asyncio.run(engine._escalar_se_precisa("Quero vender", "a1_vendedor", "voz", ["escalar_para_humano"], CTX_VOZ)) is False
    assert not chamadas
    from app.agents.broker import guards
    assert guards.precisa_de_pessoa("Quero vender", "whatsapp") is None  # no WhatsApp a passagem trata disto
    assert asyncio.run(engine._escalar_se_precisa("Quero vender", "a2_geral", "voz", [], CTX_VOZ)) is True


def test_voz_instrucao_manda_recolher_o_minimo_e_nao_falar_de_valores():
    t = engine._INSTRUCAO_VOZ
    assert "quer vender ou avaliar" in t and "tambem_procura_comprar" in t and "Nunca indiques valores" in t
    assert "a venda vem primeiro" in t and "no máximo uma pergunta" in t
