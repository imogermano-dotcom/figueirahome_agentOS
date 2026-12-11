"""F2 de `docs/fases/lead-outro-numero-plano.md`: as notas e o email «respondeu depois» acham a conversa de quem escreveu de OUTRO
número pela mensagem pré-preenchida com o email da lead. Dados fictícios."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import leads_para_ego as lp  # noqa: E402

ENTRADA = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
FORMULARIO = ("Olá! Preenchi o teu formulário e gostaria de saber mais sobre o teu negócio.\n\nFull name: Ana Teste\n"
              "Phone number: +351912345678\nEmail: {email}")


def _conv(email, quando="2026-12-10T11:00:00+00:00", resposta="Tem garagem?"):
    return {"atualizado_em": quando, "mensagens": [{"role": "user", "content": FORMULARIO.format(email=email)},
                                                   {"role": "assistant", "content": "Olá Ana!"}, {"role": "user", "content": resposta}]}


class _BD:
    def __init__(self, por_telefone, recentes):
        self.por_telefone, self.recentes, self._tel = por_telefone, recentes, False

    def table(self, nome):
        self._tel = False
        return self

    def in_(self, *a):
        self._tel = True
        return self

    def __getattr__(self, nome):
        return lambda *a, **k: self

    def execute(self):
        return type("R", (), {"data": self.por_telefone if self._tel else self.recentes})()


def _usa(monkeypatch, por_telefone=(), recentes=()):
    monkeypatch.setattr(lp, "get_supabase", lambda: _BD(list(por_telefone), list(recentes)))


def test_pelo_telefone_como_antes(monkeypatch):
    c = _conv("ana@example.com")
    _usa(monkeypatch, por_telefone=[c], recentes=[_conv("ana@example.com", resposta="outra")])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is c


def test_outro_numero_pelo_email_do_formulario(monkeypatch):
    certa = _conv("Ana@Example.com ")
    _usa(monkeypatch, recentes=[_conv("outra@example.com"), certa])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is certa
    assert lp._mensagens_do("912345678", ENTRADA, "ana@example.com")[-1]["content"] == "Tem garagem?"


def test_conversa_do_telefone_anterior_a_entrada_cai_na_procura_por_email(monkeypatch):
    certa = _conv("ana@example.com")
    _usa(monkeypatch, por_telefone=[_conv("ana@example.com", quando="2026-11-01T10:00:00+00:00")], recentes=[certa])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is certa


def test_sem_email_ou_sem_correspondencia_nao_acha(monkeypatch):
    _usa(monkeypatch, recentes=[_conv("outra@example.com")])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is None
    assert lp._linha_da_conversa("912345678", ENTRADA, None) is None
    assert lp._conversa_do("912345678", ENTRADA, "ana@example.com") == (None, [])


def test_conversa_depois_usa_a_do_outro_numero(monkeypatch):
    c = _conv("ana@example.com")
    for i, m in enumerate(c["mensagens"]):
        m["timestamp"] = f"2026-12-10T11:0{i}:00+00:00"
    _usa(monkeypatch, recentes=[c])
    ultima, depois = lp._conversa_depois("912345678", ENTRADA, ENTRADA, "ana@example.com")
    assert ultima and [m["content"] for m in depois] == ["Olá Ana!", "Tem garagem?"]  # sem a pré-preenchida


def test_no_numero_do_formulario_so_o_template_procura_a_do_outro_numero(monkeypatch):
    so_template = {"atualizado_em": "2026-12-10T10:01:00+00:00", "mensagens": [{"role": "assistant", "content": "Olá, sou a Matilde"}]}
    certa = _conv("ana@example.com")
    _usa(monkeypatch, por_telefone=[so_template], recentes=[certa])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is certa
    _usa(monkeypatch, por_telefone=[so_template], recentes=[])
    assert lp._linha_da_conversa("912345678", ENTRADA, "ana@example.com") is so_template  # sem outra: a de sempre
