"""Lead da Meta que escreve de outro número (`docs/fases/lead-outro-numero-plano.md`). Sem rede: a BD é um duplo."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.broker import guards  # noqa: E402
from app.agents.broker.guards import dados_do_formulario  # noqa: E402

TEU = (
    "Olá! Preenchi o teu formulário e gostaria de saber mais sobre o teu negócio.\n\n"
    "Full name: Ana  Exemplo\nPhone number: +351912345678\n"
    "Aceitas receber informações pelo WhatsApp?: Sim, aceito\nEmail: Ana@Exemplo.test"
)
SEU = "Olá! Preenchi seu formulário e gostaria de saber mais sobre sua empresa.\n\nEmail: ana@exemplo.test\nFull name: Ana Exemplo\nPhone number: +351912345678"


@pytest.mark.parametrize("texto", [TEU, SEU])
def test_le_a_mensagem_pre_preenchida_nas_duas_variantes_e_em_qualquer_ordem(texto):
    assert dados_do_formulario(texto) == {"email": "ana@exemplo.test", "nome": "ana exemplo", "telefone": "912345678"}


@pytest.mark.parametrize("texto", [None, "", "Olá, quero saber mais", "Olá! Preenchi o teu formulário\n\nFull name: Ana", "Email: ana@exemplo.test"])
def test_outro_texto_ou_sem_email_nao_e_formulario(texto):
    assert dados_do_formulario(texto) is None


class _Q:
    def __init__(self, dados):
        self.dados = dados

    def __getattr__(self, _):
        return lambda *a, **k: self if _ != "execute" else type("R", (), {"data": self.dados})()

    @property
    def not_(self):
        return self


class _SB:
    def __init__(self, leads=(), contactos=()):
        self.t = {"leads": list(leads), "contactos": list(contactos)}

    def table(self, nome):
        return _Q(self.t[nome])


def _telefone(monkeypatch, texto, primeira=None, **tabelas):
    monkeypatch.setattr(guards, "get_supabase", lambda: _SB(**tabelas))
    return asyncio.run(guards.telefone_da_lead_pelo_formulario(texto, primeira))


def test_acha_a_lead_pelo_email_e_devolve_o_telefone_dela(monkeypatch):
    assert _telefone(monkeypatch, TEU, leads=[{"telefone": "351900000001", "nome": "Ana Exemplo"}]) == "900000001"


def test_nos_turnos_seguintes_usa_a_1a_mensagem_da_conversa(monkeypatch):
    assert _telefone(monkeypatch, "Quero um T2", TEU, leads=[{"telefone": "900000001", "nome": "Ana Exemplo"}]) == "900000001"
    assert _telefone(monkeypatch, "Quero um T2", None, leads=[{"telefone": "900000001", "nome": "Ana Exemplo"}]) is None


def test_nome_que_contradiz_ou_ambiguidade_ou_sem_lead_nao_faz_nada(monkeypatch):
    assert _telefone(monkeypatch, TEU, leads=[{"telefone": "900000001", "nome": "Outra Pessoa"}]) is None
    assert _telefone(monkeypatch, TEU, leads=[{"telefone": "900000001", "nome": "Ana Exemplo"}, {"telefone": "900000002", "nome": "Ana Exemplo"}]) is None
    assert _telefone(monkeypatch, TEU) is None


def test_recrutamento_e_angariacao_so_vivem_em_contactos(monkeypatch):
    assert _telefone(monkeypatch, TEU, contactos=[{"telefone": None, "telemovel": "900000003", "nome": "Ana Exemplo"}]) == "900000003"


def test_falha_da_bd_nao_levanta(monkeypatch):
    def _rebenta():
        raise RuntimeError("bd em baixo")

    monkeypatch.setattr(guards, "get_supabase", _rebenta)
    assert asyncio.run(guards.telefone_da_lead_pelo_formulario(TEU)) is None


def test_dados_do_formulario_em_ingles():
    texto = "Hello! I filled out your form and would like to know more.\n\nFull name: Ana Exemplo\nEmail: ana@exemplo.test"
    assert dados_do_formulario(texto)["email"] == "ana@exemplo.test"
