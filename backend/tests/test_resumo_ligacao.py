"""Resumo do cliente ligado à criação da lead e aos emails (pedidos #9/#30, F5): desligado não faz nada, em seco só regista, e nunca
estraga a criação da lead nem o aviso à consultora. Sem rede."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import leads_para_ego as lpe  # noqa: E402
from app import resumo_do_cliente as rc  # noqa: E402
from app.config import settings  # noqa: E402

LINHA = {"id": "m1", "nome": "Pessoa Teste", "telefone": "912345678", "email": "p@exemplo.pt", "imovel_ref": "FH1", "ad_name": "FH1_V1"}
PROTEGIDO = {"ligado_por": "telefone+email", "oportunidades": 1, "ativas": 1, "partilhado": False, "protegido_por": ["ana silva"], "motivo": "x"}
PARTILHADO = {"ligado_por": "telefone+email", "oportunidades": 1, "ativas": 1, "partilhado": True, "protegido_por": [], "motivo": "y",
              "detalhes": {"oportunidades": [{"ref": "VEN_1", "estado": "Ativa", "imovel": "FH1", "consultor": "Ana Silva"}],
                           "ultima_interacao": {"consultor": "Ana Silva", "quando": "2026-08-01"}, "notas": 3, "tarefas_pendentes": 0}}


class _Log:
    def __init__(self):
        self.linhas = []

    def table(self, nome):
        self.nome = nome
        return self

    def insert(self, linha):
        self.linhas.append((self.nome, linha))
        return self

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def limit(self, _):
        return self

    def execute(self):
        return type("R", (), {"data": [{"angariador": "Ana Silva"}]})()


@pytest.fixture
def bd(monkeypatch):
    b = _Log()
    monkeypatch.setattr(lpe, "get_supabase", lambda: b)
    monkeypatch.setattr(lpe.ego_api, "utilizadores", lambda: {7: "Ana Silva"})
    return b


def _resumo(monkeypatch, valor):
    visto = {}

    def falso(**kw):
        visto.update(kw)
        if isinstance(valor, Exception):
            raise valor
        return valor
    monkeypatch.setattr(rc, "resumo_do_cliente", falso)
    return visto


def test_desligado_nao_faz_nada_nem_consulta(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "")
    monkeypatch.setattr(rc, "resumo_do_cliente", lambda **kw: pytest.fail("não devia consultar"))
    monkeypatch.setattr(lpe.ego_api, "utilizadores", lambda: pytest.fail("não devia ir ao eGO"))
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == "" and lpe._linhas_do_resumo(LINHA, "Ana Silva") == [] and lpe._angariador("FH1") is None


def test_ligado_o_obs_leva_o_resumo_e_o_consultor_b_e_o_nome_da_consultora_da_lead(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    visto = _resumo(monkeypatch, PARTILHADO)
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == "Cliente já conhecido: 1 oportunidade (1 ativa), última interação 01/08/2026 com Ana Silva."
    assert visto["consultor_b"] == "Ana Silva" and visto["ignorar_contacto"] == "m1" and visto["telefone"] == "912345678"


def test_ligado_protegido_so_o_aviso(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    _resumo(monkeypatch, PROTEGIDO)
    assert lpe._obs_do_resumo(LINHA, "912345678", 7).startswith("Cliente já acompanhado por outro consultor")


def test_pessoa_nova_nao_leva_resumo_e_fica_o_aviso_generico_de_sempre(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    _resumo(monkeypatch, None)
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == ""
    assert "Contacto já existente no eGO." in lpe.observacao_da_lead(LINHA, True, ja_conhecido=True)


def test_seco_so_regista_e_nao_devolve_nada(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "seco")
    _resumo(monkeypatch, PARTILHADO)
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == "" and lpe._linhas_do_resumo(LINHA, "Ana Silva") == []
    tabela, linha = bd.linhas[0]
    assert tabela == "agente_sync_log" and linha["tipo"] == "resumo_cliente_seco"
    assert linha["resumo"]["partilhado"] is True and linha["resumo"]["obs"].startswith("Cliente já conhecido") and linha["resumo"]["contacto"] == "m1"


def test_falha_do_resumo_nunca_levanta(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    _resumo(monkeypatch, RuntimeError("eGO em baixo"))
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == "" and lpe._linhas_do_resumo(LINHA, "Ana Silva") == []


def test_falha_a_ler_a_consultora_nunca_levanta(monkeypatch, bd):
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    monkeypatch.setattr(lpe.ego_api, "utilizadores", lambda: (_ for _ in ()).throw(RuntimeError("API em baixo")))
    assert lpe._obs_do_resumo(LINHA, "912345678", 7) == ""


def test_o_resumo_substitui_o_aviso_generico_no_obs():
    obs = lpe.observacao_da_lead(LINHA, True, ja_conhecido=True, resumo="Cliente já conhecido: 2 oportunidades (1 ativa), sem interação de consultor registada.")
    assert "Cliente já conhecido: 2 oportunidades" in obs and "Contacto já existente no eGO." not in obs


def test_sem_resumo_o_obs_e_o_de_sempre():
    assert lpe.observacao_da_lead(LINHA, True) == lpe.observacao_da_lead(LINHA, True, resumo="")


# ── a lead cria-se com o resumo no OBS; sem ele, na mesma ───────────────────────────────────────────────────────────

def _criar(monkeypatch, bd, resumo_val):
    corpos = []
    monkeypatch.setattr(settings, "ego_criar_lead_por", "api")
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    monkeypatch.setattr(lpe.ego_api, "imovel", lambda ref: {"id": 55, "assignToSecurityUserId": 7})
    monkeypatch.setattr(lpe.ego_api, "inserir_lead", lambda corpo: corpos.append(corpo) or 999)
    _resumo(monkeypatch, resumo_val)
    assert lpe._criar_lead(dict(LINHA), "912345678", ja_conhecido=True) == 999
    return corpos[0]["observation"] if "observation" in corpos[0] else str(corpos[0])


def test_criar_lead_escreve_o_resumo_no_obs(monkeypatch, bd):
    assert "Cliente já acompanhado por outro consultor" in _criar(monkeypatch, bd, PROTEGIDO)


def test_criar_lead_com_o_resumo_a_falhar_cria_na_mesma_com_o_aviso_generico(monkeypatch, bd):
    assert "Contacto já existente no eGO." in _criar(monkeypatch, bd, RuntimeError("falhou"))


# ── os emails à consultora: o resumo entra, e o aviso sai sempre ───────────────────────────────────────────────────────

def _email(monkeypatch, bd, resumo_val, funcao):
    enviados = []
    monkeypatch.setattr(lpe, "notificar", lambda assunto, corpo, **kw: enviados.append((assunto, corpo)))
    monkeypatch.setattr(lpe, "_email_do_responsavel", lambda nome: None)
    monkeypatch.setattr(settings, "resumo_cliente_ego", "1")
    _resumo(monkeypatch, resumo_val)
    funcao()
    assert len(enviados) == 1, "o aviso à consultora nunca se perde"
    return enviados[0][1]


def test_email_oportunidade_ativa_leva_as_linhas_do_resumo(monkeypatch, bd):
    corpo = _email(monkeypatch, bd, PARTILHADO, lambda: lpe._avisar_oportunidade_ativa(
        LINHA, [{"oportunidade_ref": "VEN_1", "imovel_ref": "FH1", "responsavel": "Ana Silva"}]))
    assert "Resumo do cliente:" in corpo and "- VEN_1 (Ativa), imóvel FH1, consultor Ana Silva" in corpo


def test_email_lead_na_caixa_leva_o_aviso_se_outro_consultor_acompanha(monkeypatch, bd):
    corpo = _email(monkeypatch, bd, PROTEGIDO, lambda: lpe._avisar_lead_na_caixa(LINHA, {"id": 5, "realestateReference": "FH1"}))
    assert "Cliente já acompanhado por outro consultor" in corpo and "Resumo do cliente" not in corpo


def test_email_sai_na_mesma_se_o_resumo_falhar(monkeypatch, bd):
    corpo = _email(monkeypatch, bd, RuntimeError("falhou"), lambda: lpe._avisar_lead_na_caixa(LINHA, {"id": 5, "realestateReference": "FH1"}))
    assert "Já há uma lead aberta no eGO" in corpo and "Resumo do cliente" not in corpo


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
