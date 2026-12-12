"""12/12: uma tarefa de escalada FECHADA já foi tratada; não pode engolir uma escalada nova com o mesmo motivo."""

import asyncio
from types import SimpleNamespace

from app.agents.broker import guards, tools


def _fake(monkeypatch, modulo, linhas):
    filtros = []

    class _Q:
        def select(self, *a): return self
        def eq(self, col, val):
            filtros.append((col, val))
            return self
        def limit(self, *a): return self
        def execute(self): return SimpleNamespace(data=linhas)

    monkeypatch.setattr(modulo, "get_supabase", lambda: SimpleNamespace(table=lambda n: _Q()))
    return filtros


def test_o_dedup_da_tarefa_so_conta_as_pendentes(monkeypatch):
    filtros = _fake(monkeypatch, tools, [{"id": "t1"}])
    assert tools._tarefa_ja_registada("c1", "escalar", "motivo", "visita de avaliação") is True
    assert ("estado", "pendente") in filtros and ("tipo", "escalar") in filtros


def test_a_nota_de_estado_so_conta_as_pendentes(monkeypatch):
    filtros = _fake(monkeypatch, guards, [{"motivo": "venda"}])
    assert asyncio.run(guards.motivos_escalados("c1")) == ["venda"]
    assert ("estado", "pendente") in filtros
