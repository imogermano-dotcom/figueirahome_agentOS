"""Passagem da conversa entre assistentes (pedido #63, `docs/fases/encaminhamento-entre-agentes-plano.md`, F1). Sem rede."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.broker import assistants, engine, guards, tools  # noqa: E402
from app.agents.broker.assistants import A1, A2, A3, A4  # noqa: E402
from app.config import settings  # noqa: E402

# ── rede em código (frases) ───────────────────────────────────────────────

@pytest.mark.parametrize("texto,destino", [
    ("Quero vender a minha casa", "vender_ou_avaliar"),
    ("Herdámos uma casa e queremos vender com urgência", "vender_ou_avaliar"),
    ("Tenho um apartamento para vender", "vender_ou_avaliar"),
    ("queria colocar a minha casa à venda", "vender_ou_avaliar"),
    ("Quero vender a minha casa para comprar uma moradia T2", "vender_ou_avaliar"),
    ("Eu tenho uma no Saltadouro mas é muito grande Agora gostava de trocar por mais pequena", "vender_ou_avaliar"),
    ("Quero trabalhar convosco", "trabalhar"),
    ("Têm vagas de emprego?", "trabalhar"),
])
def test_frases_claras_passam(texto, destino):
    assert guards.quer_passar_para(texto) == destino


@pytest.mark.parametrize("texto", [
    "O imóvel está à venda?", "Quanto vale este apartamento", "Quero falar com um consultor imobiliário",
    "Não quero vender, quero comprar", "Procuro um T2 para comprar", "Quero comprar casa", "Tenho uma casa e quero comprar outra",
    "Quero trocar de telefone", "Gostava de trocar a visita para sexta",
])
def test_compradores_nao_passam(texto):
    assert guards.quer_passar_para(texto) is None


# ── a tool ────────────────────────────────────────────────────────────────

def _tool(de, destino):
    ctx = {"agente": de}

    async def _c():
        return await tools._passar_para({"destino": destino, "motivo": "x"}, ctx)

    return asyncio.run(_c()), ctx


@pytest.fixture(autouse=True)
def _config_ativa(monkeypatch):
    async def _ativo(agente):
        return "", True

    monkeypatch.setattr(tools, "load_config", _ativo)


def test_destinos_permitidos_por_assistente():
    assert _tool(A1, "vender_ou_avaliar")[1]["passar_para"] == A4
    assert _tool(A1, "trabalhar")[1]["passar_para"] == A3
    assert _tool(A2, "comprar_arrendar")[1]["passar_para"] == A1
    assert _tool(A3, "vender_ou_avaliar")[1]["passar_para"] == A4  # F2: quem veio recrutar e diz que vende
    assert _tool(A4, "comprar_arrendar")[1]["passar_para"] == A1  # F2: quem veio vender e só quer comprar


@pytest.mark.parametrize("de,destino", [
    (A1, "comprar_arrendar"),      # nunca para si própria
    (A3, "trabalhar"), (A3, "comprar_arrendar"),           # a Inês só passa à Bárbara
    (A4, "vender_ou_avaliar"), (A4, "trabalhar"),          # a Bárbara só passa à Matilde
    (A2, "broker"), (A2, "a2_geral"), (A2, None),         # fora do enum
])
def test_destinos_proibidos(de, destino):
    saida, ctx = _tool(de, destino)
    assert "passar_para" not in ctx and "não permitido" in saida


def test_destino_inativo_fica_no_assistente_atual(monkeypatch):
    async def _inativo(agente):
        return "", False

    monkeypatch.setattr(tools, "load_config", _inativo)
    saida, ctx = _tool(A1, "vender_ou_avaliar")
    assert "passar_para" not in ctx and "não está disponível" in saida


def test_so_uma_passagem_por_turno():
    ctx = {"agente": A2, "passar_para": A4}
    assert "Já passaste" in asyncio.run(tools._passar_para({"destino": "trabalhar"}, ctx)) and ctx["passar_para"] == A4


def test_os_quatro_tem_a_tool_e_nunca_na_voz():
    for a in (A1, A2, A3, A4):
        assert "passar_para" in assistants.ASSISTENTES[a]["tools"]
    assert "passar_para" not in tools._TOOLS_DE_VOZ


@pytest.mark.parametrize("texto", [
    "Quero comprar um apartamento na Figueira", "Gostava de arrendar uma casa", "Procuro uma moradia para comprar",
])
def test_quer_comprar_claro(texto):
    assert guards.quer_comprar(texto)


@pytest.mark.parametrize("texto", [
    "Quero vender a minha casa e comprar outra",   # vende E compra: fica na Bárbara (decisão 4)
    "Não quero comprar nada", "Quanto vale a minha casa?", "Moradia T4 em Buarcos", "Sim",
])
def test_quer_comprar_nao_passa(texto):
    assert not guards.quer_comprar(texto)


# ── um turno no motor ─────────────────────────────────────────────────────

async def _lead(tel=None):
    return {"id": "l1", "imovel_ref": "FH1"}


@pytest.fixture
def motor(monkeypatch):
    visto = {"payloads": [], "gravado": [], "interacoes": [], "respostas": []}

    async def _carregar(canal, participante):
        cid, msgs, ag = visto.get("conversa", (None, [], None))
        return cid, [dict(m) for m in msgs], ag  # cópia: a base devolve sempre linhas novas

    async def _config(agente):
        return "", True

    async def _contexto(telefone, thread_nova, agente=None):
        return "\nPERFIL-DA-LEAD", None, {"id": "l1", "imovel_ref": "FH1"}

    async def _vazio(*a, **k):
        return []

    async def _nada(*a, **k):
        return None

    async def _gravar(conversa_id, canal, participante, mensagens, agente):
        visto["gravado"].append((agente, [m["content"] for m in mensagens]))
        return "c1"

    async def _registar(dados):
        visto["interacoes"].append(dados)

    class _R:
        def __init__(self, corpo):
            self.corpo = corpo

        def raise_for_status(self):
            pass

        def json(self):
            return self.corpo

    class _Cliente:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            visto["payloads"].append(json)
            return _R(visto["respostas"].pop(0))

    monkeypatch.setattr(settings, "encaminhar_entre_agentes", True)
    monkeypatch.setattr(engine, "load_conversation", _carregar)
    monkeypatch.setattr(engine, "load_config", _config)
    monkeypatch.setattr(engine, "_contexto_inicial", _contexto)
    monkeypatch.setattr(engine, "_perfil_cliente", lambda tel: "\nPERFIL-GUARDADO")
    monkeypatch.setattr(engine, "lead_aberta", _lead)
    monkeypatch.setattr(engine, "motivos_escalados", _vazio)
    monkeypatch.setattr(engine, "tools_ja_usadas", _vazio)
    monkeypatch.setattr(engine, "save_conversation", _gravar)
    monkeypatch.setattr(engine, "_registar_interacao", _registar)
    monkeypatch.setattr(engine, "promover_se_qualificada", _nada)
    monkeypatch.setattr(engine, "marcar_lead_respondeu", _nada)
    monkeypatch.setattr(engine, "contacto_meta_aberto", _nada)
    monkeypatch.setattr(engine, "marcar_contacto_respondeu", _nada)
    monkeypatch.setattr(engine, "marcar_interesse_real", lambda *a, **k: None)
    monkeypatch.setattr(engine.httpx, "AsyncClient", _Cliente)
    monkeypatch.setattr(tools, "load_config", _config)
    engine._locks.clear()
    return visto


def _texto(t):
    return {"stop_reason": "end_turn", "usage": {}, "content": [{"type": "text", "text": t}]}


def _usar(nome, **inp):
    return {"stop_reason": "tool_use", "usage": {}, "content": [{"type": "tool_use", "id": "t1", "name": nome, "input": inp}]}


def _turno(msg, agente=A1):
    return asyncio.run(engine.responder("whatsapp", "351912345678", msg, agente=agente))


def test_o_modelo_passa_e_responde_o_novo_assistente(motor):
    motor["respostas"] += [_usar("passar_para", destino="vender_ou_avaliar", motivo="herança"), _texto("Olá, sou a Bárbara. Que tipo de imóvel é?")]
    r = _turno("Herdámos uma casa e queremos vender")
    assert r == "Olá, sou a Bárbara. Que tipo de imóvel é?"
    p1, p2 = motor["payloads"]
    assert "passar_para" in {t["name"] for t in p1["tools"]} and "passar_para" not in {t["name"] for t in p2["tools"]}
    assert "tool_choice" not in p1, "«casa» não força a pesquisa a quem quer vender"
    assert "passou para ti" in p2["system"][0]["text"] and "PERFIL-GUARDADO" in p2["system"][0]["text"]
    assert "PERFIL-DA-LEAD" not in p2["system"][0]["text"], "a lead de compra não descreve a conversa de angariação"
    assert motor["gravado"][-1][0] == A4
    assert [i["agente"] for i in motor["interacoes"]] == [A1, A4]
    assert motor["interacoes"][0]["tools_detalhe"] == [{"nome": "passar_para", "destino": "vender_ou_avaliar"}]


def test_a_rede_passa_se_o_modelo_nao_chamou_a_tool(motor):
    motor["respostas"] += [_texto("Que tipo de imóvel procura?"), _texto("Olá, sou a Bárbara.")]
    assert _turno("Tenho um apartamento para vender") == "Olá, sou a Bárbara."
    assert motor["interacoes"][0]["tools_detalhe"] == [{"nome": "passar_para", "origem": "codigo", "destino": "vender_ou_avaliar"}]
    assert motor["gravado"][-1][0] == A4


def test_comprador_fica_na_matilde(motor):
    motor["respostas"] += [_texto("Claro, sim!")]
    assert _turno("O imóvel está à venda?").endswith("Claro, sim!")
    assert len(motor["payloads"]) == 1 and motor["gravado"][-1][0] == A1


def test_sem_interruptor_tudo_como_antes(motor, monkeypatch):
    monkeypatch.setattr(settings, "encaminhar_entre_agentes", False)
    motor["respostas"] += [_texto("Que tipo de imóvel procura?")]
    assert _turno("Tenho um apartamento para vender").endswith("Que tipo de imóvel procura?")
    p = motor["payloads"][0]
    assert "passar_para" not in {t["name"] for t in p["tools"]} and "PASSAR A CONVERSA" not in p["system"][0]["text"]
    assert len(motor["payloads"]) == 1


def test_a_barbara_passa_quem_so_quer_comprar(motor):
    motor["respostas"] += [_texto("Que tipo de imóvel é?"), _texto("Olá, sou a Matilde.")]
    assert _turno("Afinal quero comprar um apartamento", agente=A4).endswith("Olá, sou a Matilde.")
    assert motor["interacoes"][0]["tools_detalhe"] == [{"nome": "passar_para", "origem": "codigo", "destino": "comprar_arrendar"}]
    assert motor["gravado"][-1][0] == A1
    assert "passar_para" not in {t["name"] for t in motor["payloads"][1]["tools"]}
    assert "regista-o ao escalar" not in motor["payloads"][1]["system"][0]["text"], "a nota do «também compra» é só para a Bárbara"


def test_a_barbara_fica_se_vende_e_compra(motor):
    motor["respostas"] += [_texto("Anotado, a consultora trata das duas coisas.")]
    _turno("Quero vender a minha casa e comprar outra", agente=A4)
    p = motor["payloads"][0]
    assert len(motor["payloads"]) == 1 and motor["gravado"][-1][0] == A4
    assert "tambem_procura_comprar" in p["system"][0]["text"] and "passar_para" in {t["name"] for t in p["tools"]}


def test_a_ines_passa_quem_vende_mas_nao_quem_quer_trabalhar(motor):
    motor["respostas"] += [_texto("Que tipo de imóvel?"), _texto("Olá, sou a Bárbara.")]
    assert _turno("Afinal tenho um apartamento para vender", agente=A3).endswith("Olá, sou a Bárbara.")
    assert motor["gravado"][-1][0] == A4
    motor["payloads"].clear(); motor["gravado"].clear()
    motor["respostas"] += [_texto("Conte-me da sua experiência.")]
    _turno("Quero trabalhar convosco", agente=A3)
    assert len(motor["payloads"]) == 1 and motor["gravado"][-1][0] == A3


def test_o_aviso_tambem_procura_comprar_vai_no_bloco_da_escalada():
    bloco = tools._bloco_imovel_a_angariar({"tipo_imovel": "moradia T4", "tambem_procura_comprar": "T2 na Figueira, até 200 000 €"})
    assert "Também procura comprar:" in bloco and "T2 na Figueira, até 200 000 €" in bloco


def test_conversa_nova_nao_duplica_a_mensagem_da_pessoa(motor):
    # o 1.º turno grava a conversa nova com a mensagem; o 2.º recarrega-a e não a pode ter duas vezes
    motor["conversa"] = ("c1", [{"role": "user", "content": "Quero vender a minha casa"}], A1)
    motor["respostas"] += [_usar("passar_para", destino="vender_ou_avaliar"), _texto("Olá, sou a Bárbara.")]
    _turno("Quero vender a minha casa")
    msgs = motor["payloads"][1]["messages"]
    assert [m["content"] for m in msgs if m["role"] == "user"] == ["Quero vender a minha casa"]


# ── o webhook não devolve a conversa à Matilde ────────────────────────────

def test_webhook_respeita_a_passagem(monkeypatch):
    from app.agents.broker.channels.whatsapp import webhook

    visto = {}

    async def _lead_agente(tel):
        return A1

    async def _carregar(canal, part):
        return "c1", [], visto["atual"]

    async def _responder(**kw):
        visto["agente"] = kw["agente"]
        return ""

    async def _nada(*a, **k):
        return None

    monkeypatch.setattr(settings, "encaminhar_entre_agentes", True)
    monkeypatch.setattr(webhook, "agente_de_lead", _lead_agente)
    monkeypatch.setattr(webhook, "load_conversation", _carregar)
    monkeypatch.setattr(webhook, "responder", _responder)
    monkeypatch.setattr(webhook, "mark_as_read", _nada)
    monkeypatch.setattr(webhook, "send_text_message", _nada)
    monkeypatch.setattr(webhook, "_ja_processada", lambda m: False)
    for atual, esperado in ((A4, None), (A3, None), (A1, A1), (A2, A1), (None, A1)):
        visto["atual"] = atual
        asyncio.run(webhook._handle_message("351912345678", "m1", "olá", "pn"))
        assert visto["agente"] == esperado, atual
    # contacto de vendedor/recrutamento da Meta (`agente_de_lead` = A4/A3) não tira a conversa à Matilde
    for dono in (A4, A3):
        async def _contacto(tel, dono=dono):
            return dono
        monkeypatch.setattr(webhook, "agente_de_lead", _contacto)
        visto["atual"] = A1
        asyncio.run(webhook._handle_message("351912345678", "m3", "olá", "pn"))
        assert visto["agente"] is None, dono
        visto["atual"] = None  # thread nova/expirada: a lead decide como antes
        asyncio.run(webhook._handle_message("351912345678", "m4", "olá", "pn"))
        assert visto["agente"] == dono, dono
    monkeypatch.setattr(webhook, "agente_de_lead", _lead_agente)
    monkeypatch.setattr(settings, "encaminhar_entre_agentes", False)
    visto["atual"] = A4
    asyncio.run(webhook._handle_message("351912345678", "m2", "olá", "pn"))
    assert visto["agente"] == A1, "sem interruptor, como antes"
