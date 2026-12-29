"""Pedido #20 (21/11): a escalada avisa as consultoras das oportunidades ativas do telefone (`docs/fases/escalar-aviso-imediato-plano.md`).

Telefones de teste: `912345678`. Sem rede: Supabase e `notificar` são duplos.
"""

import asyncio
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.agents.broker.tools as tools  # noqa: E402
from app import notificacoes  # noqa: E402

OPS = [{"oportunidade_ref": "CAP_1", "imovel_ref": "APA_1", "responsavel": "Ana Teste"},
       {"oportunidade_ref": "CAP_2", "imovel_ref": "APA_2", "responsavel": "Bia Teste"},
       {"oportunidade_ref": "CAP_3", "imovel_ref": "APA_3", "responsavel": "Ana Teste"}]
PERFIS = [{"ego_responsavel": "Ana Teste", "email": "ana@example.com"}, {"ego_responsavel": "Bia Teste", "email": "bia@example.com"}]
CONTEXTO = {"canal": "whatsapp", "telefone": "912345678", "agente": "a1_vendedor", "conversa_id": "conv-1"}


class _BD:
    """`oportunidades` e `profiles` devolvem as linhas dadas; guarda os filtros pedidos."""

    def __init__(self, ops=(), perfis=(), rebenta=False):
        self.ops, self.perfis, self.rebenta, self.filtros, self._t = list(ops), list(perfis), rebenta, [], None

    def table(self, nome):
        self._t = nome
        return self

    def __getattr__(self, nome):
        def _filtro(*a, **k):
            self.filtros.append((nome, a))
            return self
        return self if nome == "not_" else _filtro

    def execute(self):
        if self.rebenta:
            raise RuntimeError("bd em baixo")
        return type("R", (), {"data": self.ops if self._t == "oportunidades" else self.perfis})()


def _bd(monkeypatch, **kw):
    bd = _BD(**kw)
    monkeypatch.setattr("app.db.supabase_client.get_supabase", lambda: bd)
    return bd


def test_telefone_liga_as_oportunidades_ativas_e_as_consultoras(monkeypatch):
    bd = _bd(monkeypatch, ops=OPS, perfis=PERFIS)
    r = notificacoes.consultoras_do_telefone("+351912345678")
    assert [o["oportunidade_ref"] for o in r["ops"]] == ["CAP_1", "CAP_2", "CAP_3"]
    assert r["nomes"] == ["Ana Teste", "Bia Teste"] and r["emails"] == ["ana@example.com", "bia@example.com"]
    assert ("eq", ("oportunidade_estado", "Ativa")) in bd.filtros and ("eq", ("apagada_no_ego", False)) in bd.filtros
    assert ("ilike", ("cliente_telefone", "%912345678%")) in bd.filtros, "só os 9 últimos dígitos: o eGO guarda de várias formas"


@pytest.mark.parametrize("telefone", [None, "", "1234"])
def test_telefone_sem_digitos_suficientes_nao_consulta(monkeypatch, telefone):
    monkeypatch.setattr("app.db.supabase_client.get_supabase", lambda: pytest.fail("não devia consultar"))
    assert notificacoes.consultoras_do_telefone(telefone) == {"ops": [], "nomes": [], "emails": [], "cliente_nome": None}


def test_responsavel_sem_perfil_fica_sem_email_e_a_bd_em_baixo_nao_levanta(monkeypatch):
    _bd(monkeypatch, ops=OPS[:1], perfis=[])
    r = notificacoes.consultoras_do_telefone("912345678")
    assert r["nomes"] == ["Ana Teste"] and r["emails"] == []
    _bd(monkeypatch, rebenta=True)
    assert notificacoes.consultoras_do_telefone("912345678") == {"ops": [], "nomes": [], "emails": [], "cliente_nome": None}


def test_texto_das_consultoras():
    assert notificacoes.texto_das_consultoras({"ops": []}) is None
    t = notificacoes.texto_das_consultoras({"ops": OPS[:2]})
    assert "CAP_1 (imóvel APA_1) — Ana Teste" in t and "CAP_2 (imóvel APA_2) — Bia Teste" in t


@pytest.fixture
def escalar(monkeypatch):
    registo = {"avisos": [], "tarefas": []}
    monkeypatch.setattr(tools, "_inserir_tarefa", registo["tarefas"].append)
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: False)
    monkeypatch.setattr(tools, "_angariador_do_imovel", lambda ref: "Carla Teste" if ref == "FH0001" else None)
    registo["cc"] = []
    monkeypatch.setattr(tools, "notificar", lambda assunto, corpo, imovel_ref=None, para_extra=None, cc_diretor=False:
                        registo["cc"].append(cc_diretor) or registo["avisos"].append((assunto, corpo, imovel_ref, para_extra)))

    async def _sem_cliente(**kw):
        return None

    monkeypatch.setattr(tools, "find_or_create_cliente", _sem_cliente)

    def chamar(ligacao, **extra):
        monkeypatch.setattr(tools, "consultoras_do_telefone", lambda tel: ligacao)
        inputs = {"telefone": "912345678", "motivo": "mensagem para a equipa",
                  "resumo": "Amanhã pelas 18:30 poderá visitar o apartamento", **extra}
        return asyncio.run(tools._escalar_para_humano(inputs, CONTEXTO))

    return chamar, registo


LIGACAO = {"ops": OPS, "nomes": ["Ana Teste", "Bia Teste"], "emails": ["ana@example.com", "bia@example.com"]}
SEM = {"ops": [], "nomes": [], "emails": []}


def test_escalada_sem_imovel_avisa_as_consultoras_das_oportunidades_do_telefone(escalar):
    chamar, registo = escalar
    chamar(LIGACAO)
    (assunto, corpo, imovel, para_extra), = registo["avisos"]
    assert para_extra == [] and imovel is None and registo["cc"] == [False], "duas consultoras e sem imóvel: só o diretor"
    assert "só ao diretor" in corpo
    assert "Amanhã pelas 18:30" in corpo and "912345678" in corpo, "a mensagem tal e qual e o telefone"
    assert "CAP_1 (imóvel APA_1) — Ana Teste" in corpo and "CAP_2" in corpo
    assert "Conversa: conv-1" in corpo and "Matilde" in corpo
    (tarefa,) = registo["tarefas"]
    assert tarefa["responsavel"] == "Ana Teste", "sem imóvel, a 1.ª consultora das oportunidades"


def test_com_imovel_o_responsavel_da_tarefa_continua_a_ser_o_do_imovel(escalar):
    chamar, registo = escalar
    chamar(LIGACAO, imovel_ref="FH0001")
    assert registo["tarefas"][0]["responsavel"] == "Carla Teste"
    assert registo["avisos"][0][2] == "FH0001" and registo["avisos"][0][3] == [] and registo["cc"] == [True], "com imóvel: só a consultora dele, diretor em cópia"


def test_sem_oportunidades_o_aviso_vai_so_ao_diretor_como_antes(escalar):
    chamar, registo = escalar
    chamar(SEM)
    (_, corpo, _, para_extra), = registo["avisos"]
    assert para_extra == [] and "Oportunidades ativas" not in corpo
    assert registo["tarefas"][0].get("responsavel") is None


def test_atualizacao_da_escalada_tambem_avisa_as_consultoras(escalar, monkeypatch):
    chamar, registo = escalar
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda *a: True)
    chamar(LIGACAO, resumo="Afinal pode ser às 19:00")
    (assunto, corpo, _, para_extra), = registo["avisos"]
    assert "Atualização da escalada" in assunto and "19:00" in corpo and "CAP_1" in corpo
    assert para_extra == [] and registo["tarefas"] == []


def test_toda_a_escalada_sai_urgente_na_tarefa_e_no_email(escalar, monkeypatch):
    """Pedido #20 (25/11): urgência alta, critério «sempre»; o modelo já não decide."""
    chamar, registo = escalar
    chamar(LIGACAO)
    assert registo["tarefas"][0]["titulo"].startswith("URGENTE — ESCALAR")
    assert registo["avisos"][0][0].startswith("URGENTE — Escalado pelo assistente")

    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda *a: True)
    chamar(LIGACAO, resumo="Afinal pode ser às 19:00")
    assert registo["avisos"][1][0].startswith("URGENTE — Atualização da escalada")


def test_o_esquema_da_tool_ja_nao_tem_urgente():
    esquema = next(t for t in tools.TOOL_DEFINITIONS if t["name"] == "escalar_para_humano")["input_schema"]
    assert "urgente" not in esquema["properties"]


def test_angariacao_leva_o_bloco_do_imovel_no_email_e_na_tarefa(escalar):
    """Pedido #20 (25/11): tipo, zona e outra agência saem em linhas fixas; só as que têm valor."""
    chamar, registo = escalar
    chamar(SEM, motivo="visita de avaliação", tipo_imovel="apartamento T2", zona_imovel="Buarcos", outra_agencia="  ")
    (_, corpo, _, _), = registo["avisos"]
    assert "Imóvel a angariar:\n  Tipo:           apartamento T2\n  Zona/morada:    Buarcos" in corpo
    assert "Outra agência" not in corpo
    assert "Imóvel a angariar:" in registo["tarefas"][0]["descricao"]


def test_sem_dados_do_imovel_nao_ha_bloco(escalar):
    chamar, registo = escalar
    chamar(SEM)
    assert "Imóvel a angariar" not in registo["avisos"][0][1] and "Imóvel a angariar" not in registo["tarefas"][0]["descricao"]


def test_atualizacao_da_escalada_nao_repete_o_bloco(escalar, monkeypatch):
    chamar, registo = escalar
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda *a: True)
    chamar(SEM, tipo_imovel="moradia", resumo="Afinal prefere sábado")
    assert "Imóvel a angariar" not in registo["avisos"][0][1]


def test_atualizacao_leva_o_aviso_tambem_procura_comprar(escalar, monkeypatch):
    """F2 do #63: a pessoa já tinha escalado a venda e agora diz que também compra: o aviso vai na atualização."""
    chamar, registo = escalar
    vistos = {}
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda conversa, motivo, resumo, imovel_ref=None: vistos.update(resumo=resumo) or True)
    chamar(SEM, resumo="Quer também comprar", tambem_procura_comprar="T3 até 250 000 €")
    assert vistos["resumo"] == "Quer também comprar\nTambém procura comprar: T3 até 250 000 €"
    assert "Também procura comprar: T3 até 250 000 €" in registo["avisos"][0][1]


def test_voz_segunda_escalada_com_outro_motivo_atualiza_a_tarefa_em_vez_de_criar_outra(escalar, monkeypatch):
    """Chamada de 04/12: «contacto solicitado» (modelo) + «pedido de contacto da consultora» (rede) + «procura de moradia» = 3 tarefas."""
    chamar, registo = escalar
    vistos = {}
    monkeypatch.setattr(tools, "_motivo_da_escalada_pendente", lambda conversa: "contacto solicitado")
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda conversa, tipo, col, valor, imovel_ref=None: vistos.update(valor=valor) or True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda conversa, motivo, resumo, imovel_ref=None: vistos.update(motivo=motivo, resumo=resumo) or True)
    monkeypatch.setattr(tools, "consultoras_do_telefone", lambda tel: SEM)
    inputs = {"telefone": "912345678", "motivo": "procura de moradia", "resumo": "T4 até 250 mil"}
    asyncio.run(tools._escalar_para_humano(inputs, {**CONTEXTO, "canal": "voz"}))
    assert vistos == {"valor": "contacto solicitado", "motivo": "contacto solicitado", "resumo": "(procura de moradia) T4 até 250 mil"}
    assert registo["tarefas"] == [] and "Atualização da escalada" in registo["avisos"][0][0]


def test_whatsapp_continua_a_deduplicar_so_pelo_mesmo_motivo(escalar, monkeypatch):
    chamar, registo = escalar
    monkeypatch.setattr(tools, "_motivo_da_escalada_pendente", lambda conversa: pytest.fail("só na voz"))
    chamar(SEM, motivo="proposta de compra")
    assert len(registo["tarefas"]) == 1


def test_os_campos_do_imovel_existem_e_nao_sao_obrigatorios():
    esquema = next(t for t in tools.TOOL_DEFINITIONS if t["name"] == "escalar_para_humano")["input_schema"]
    assert {"tipo_imovel", "zona_imovel", "outra_agencia"} <= set(esquema["properties"])
    assert not {"tipo_imovel", "zona_imovel", "outra_agencia"} & set(esquema["required"])


def test_responsavel_principal_prefere_a_op_citada_e_depois_a_maioria():
    from app.notificacoes import responsavel_principal

    ligacao = {"ops": [{"oportunidade_ref": "CAP_1", "imovel_ref": "APA_1", "responsavel": "Ana"},
                       {"oportunidade_ref": "CAP_2", "imovel_ref": "APA_2", "responsavel": "Rita"},
                       {"oportunidade_ref": "CAP_3", "imovel_ref": "APA_3", "responsavel": "Rita"}]}
    assert responsavel_principal(ligacao, "Sobre a visita à CAP_1 amanhã") == "Ana"  # a OP que a mensagem cita ganha
    assert responsavel_principal(ligacao, "Sobre o imóvel apa_1") == "Ana"
    assert responsavel_principal(ligacao, "Amanhã às 18h30 posso visitar?") == "Rita"  # senão, quem tem mais oportunidades
    assert responsavel_principal({"ops": [{"oportunidade_ref": "CAP_1", "responsavel": "Ana"}, {"oportunidade_ref": "CAP_2", "responsavel": "Rita"}]}) == "Ana"  # empate: a primeira
    assert responsavel_principal({"ops": []}) is None and responsavel_principal({"ops": [{"oportunidade_ref": "CAP_1", "responsavel": None}]}) is None


def test_prompt_da_matilde_nao_promete_avisar_quando_surgir_imovel():
    """C3 (25/11): «assim que surgir um T2, a equipa entra em contacto» — nada o dispara."""
    from app.agents.broker.assistants import _PROMPT_A1

    assert "NUNCA ofereças «registar o\n   seu interesse»" in _PROMPT_A1
    assert "nada na plataforma dispara isso" in _PROMPT_A1


# ── Angariação sem visita: avaliação à distância (pedido #61, 04/12) ──────────

_AD = dict(motivo="avaliação à distância", tipo_imovel="apartamento", zona_imovel="Buarcos", detalhes_imovel="2.º andar, T3, garagem, bom estado",
           canal_valor="email", email_valor="cliente@example.com", resumo="Não quer visita; quer só um valor indicativo.")


def test_avaliacao_a_distancia_leva_detalhes_canal_e_marca_no_email_e_na_tarefa(escalar):
    chamar, registo = escalar
    chamar(SEM, **_AD)
    (_, corpo, _, _), = registo["avisos"]
    for texto in ("Detalhes:       2.º andar, T3, garagem, bom estado",
                  "Avaliação à distância: sem visita — devolver valor indicativo, com intervalo largo, por email (cliente@example.com)"):
        assert texto in corpo and texto in registo["tarefas"][0]["descricao"]
    assert "O consultor entra em contacto" not in corpo and "só um valor indicativo" in corpo


def test_avaliacao_a_distancia_diz_ao_modelo_para_nao_prometer_chamada_nem_valor(escalar):
    chamar, _ = escalar
    r = chamar(SEM, **_AD)
    assert "valor indicativo" in r and "não digas nenhum valor" in r and "ligar" in r and "entram em contacto" not in r


def test_whatsapp_sem_email_e_canal_em_falta_nao_inventam_nada(escalar):
    chamar, registo = escalar
    chamar(SEM, **{**_AD, "canal_valor": "whatsapp", "email_valor": ""})
    assert "por whatsapp" in registo["avisos"][0][1]
    chamar(SEM, **{**_AD, "canal_valor": None, "motivo": "Avaliação à distância "})
    assert "por canal por confirmar" in registo["avisos"][1][1]


def test_visita_de_avaliacao_continua_igual(escalar):
    chamar, registo = escalar
    r = chamar(SEM, motivo="visita de avaliação", tipo_imovel="moradia")
    assert "Avaliação à distância" not in registo["avisos"][0][1] and "O consultor entra em contacto" in registo["avisos"][0][1]
    assert "entram em contacto" in r


def test_os_campos_novos_existem_e_nao_sao_obrigatorios():
    esquema = next(t for t in tools.TOOL_DEFINITIONS if t["name"] == "escalar_para_humano")["input_schema"]
    novos = {"detalhes_imovel", "canal_valor", "email_valor"}
    assert novos <= set(esquema["properties"]) and not novos & set(esquema["required"])
    assert esquema["properties"]["canal_valor"]["enum"] == ["email", "whatsapp"]


def test_barbara_nao_encerra_por_recusar_a_visita_e_so_ela_conhece_a_avaliacao_a_distancia():
    from app.agents.broker.assistants import _PROMPT_A1, _PROMPT_A4

    assert "SÓ UMA IDEIA DO VALOR" in _PROMPT_A4 and 'motivo="avaliação à distância"' in _PROMPT_A4
    assert "NÃO é desinteresse" in _PROMPT_A4 and "não quer vender" in _PROMPT_A4
    assert "nem sequer um intervalo" in _PROMPT_A4 and "Não peças fotografias" in _PROMPT_A4
    assert "avaliação à distância" not in _PROMPT_A1
    descricao = next(t for t in tools.TOOL_DEFINITIONS if t["name"] == "encerrar_lead")["description"]
    assert "NÃO é 'sem_interesse'" in descricao


def test_voz_atualizacao_depois_da_rede_leva_o_bloco_do_imovel(escalar, monkeypatch):
    """C3 de 19/12: a rede escala ao «quero vender» sem dados; a escalada do modelo, já com tipo e zona, atualiza a tarefa com o bloco."""
    chamar, registo = escalar
    vistos = {}
    monkeypatch.setattr(tools, "_motivo_da_escalada_pendente", lambda conversa: "angariação — quer vender ou avaliar")
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda *a: True)
    monkeypatch.setattr(tools, "_atualizar_escalada", lambda conversa, motivo, resumo, imovel_ref=None: vistos.update(resumo=resumo) or True)
    monkeypatch.setattr(tools, "consultoras_do_telefone", lambda tel: SEM)
    inputs = {"telefone": "912345678", "motivo": "angariação — quer vender ou avaliar", "resumo": "Ana, quer vender", "tipo_imovel": "apartamento T2", "zona_imovel": "Buarcos"}
    asyncio.run(tools._escalar_para_humano(inputs, {**CONTEXTO, "canal": "voz"}))
    assert "Tipo:           apartamento T2" in vistos["resumo"] and "Buarcos" in vistos["resumo"] and vistos["resumo"].endswith("Ana, quer vender")


# ── Imóvel e destinatários da escalada (pedido #20, etapa de 14/12) ───────────

def test_imovel_citado_so_vale_se_existir_em_imoveis(monkeypatch):
    class _Q:
        def __init__(self, refs): self.refs = refs
        def select(self, *a): return self
        def in_(self, col, lista): self.pedidas = lista; return self
        def execute(self): return SimpleNamespace(data=[{"imovel_ref": r} for r in self.refs if r in self.pedidas])

    monkeypatch.setattr("app.db.supabase_client.get_supabase", lambda: SimpleNamespace(table=lambda n: _Q(["FH2586", "FH2483_A"])))
    assert notificacoes.imovel_citado("Quero que a consultora me ligue sobre o fh2586") == "FH2586"
    assert notificacoes.imovel_citado("e o FH 2586?") == "FH2586"
    assert notificacoes.imovel_citado("o FH2483_A está livre?") == "FH2483_A"
    assert notificacoes.imovel_citado("FH9999 e depois FH2586") == "FH2586", "a inventada salta-se"
    assert notificacoes.imovel_citado("FH9999") is None and notificacoes.imovel_citado("sem referência", None) is None


def test_destinos_da_escalada():
    uma = {"nomes": ["Ana"], "emails": ["ana@example.com"]}
    assert notificacoes.destinos_da_escalada("FH0001", LIGACAO) == ([], True, None), "com imóvel, as OPs não contam"
    assert notificacoes.destinos_da_escalada(None, uma) == (["ana@example.com"], False, None)
    extra, cc, nota = notificacoes.destinos_da_escalada(None, LIGACAO)
    assert extra == [] and cc is False and "só ao diretor" in nota
    assert notificacoes.destinos_da_escalada(None, SEM) == ([], False, None)


def test_notificar_com_cc_manda_a_consultora_e_o_diretor_em_copia(monkeypatch):
    enviado = {}
    monkeypatch.setattr(notificacoes, "configurado", lambda: True)
    monkeypatch.setattr(notificacoes, "destinatarios", lambda: ["dir@example.com"])
    monkeypatch.setattr(notificacoes, "_consultor_do_imovel", lambda ref: ("ana@example.com", "Ana Teste"))
    monkeypatch.setattr(notificacoes.httpx, "post", lambda url, **kw: enviado.update(kw["json"]) or SimpleNamespace(raise_for_status=lambda: None))
    notificacoes.notificar("x", "corpo", "FH0001", cc_diretor=True)
    assert enviado["to"] == ["ana@example.com"] and enviado["cc"] == ["dir@example.com"]
    enviado.clear()
    notificacoes.notificar("x", "corpo", "FH0001")  # sem cc_diretor: como antes, todos em «to»
    assert enviado["to"] == ["dir@example.com", "ana@example.com"] and "cc" not in enviado
    enviado.clear()
    monkeypatch.setattr(notificacoes, "_consultor_do_imovel", lambda ref: (None, "sem angariador"))
    notificacoes.notificar("x", "corpo", "FH0001", cc_diretor=True)  # sem consultora com email: vai ao diretor
    assert enviado["to"] == ["dir@example.com"] and "cc" not in enviado


def test_escalada_deduz_o_imovel_do_texto_e_dedup_por_imovel(escalar, monkeypatch):
    chamar, registo = escalar
    pedidos = []
    monkeypatch.setattr(tools, "imovel_citado", lambda *t: "FH0001")
    monkeypatch.setattr(tools, "_tarefa_ja_registada", lambda conversa, tipo, col, valor, imovel_ref=None: pedidos.append(imovel_ref) or False)
    chamar(LIGACAO, resumo="Quero que a consultora me ligue sobre o FH0001")
    assert pedidos == ["FH0001"] and registo["tarefas"][0]["imovel_ref"] == "FH0001"
    assert registo["avisos"][0][2] == "FH0001" and registo["cc"] == [True]
