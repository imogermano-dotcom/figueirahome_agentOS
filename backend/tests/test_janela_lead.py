"""12/12: a janela das leads abertas é de 60 dias (a lead em pausa pediu contacto daí a 60 dias)."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.agents.broker import guards


def test_a_janela_e_de_60_dias_e_chega_a_lead_em_pausa(monkeypatch):
    vistos = []

    class _Q:
        def select(self, *a): return self
        def in_(self, *a): return self
        def gte(self, col, val):
            vistos.append((col, val))
            return self
        def limit(self, *a): return self
        def execute(self): return SimpleNamespace(data=[{"id": "l1", "tipo": "compra"}])

    monkeypatch.setattr(guards, "get_supabase", lambda: SimpleNamespace(table=lambda n: _Q()))
    assert guards._JANELA_LEAD_DIAS == 60
    assert asyncio.run(guards.lead_aberta("912345678")) == {"id": "l1", "tipo": "compra"}
    col, limite = vistos[0]
    dias = (datetime.now(timezone.utc) - datetime.fromisoformat(limite)) / timedelta(days=1)
    assert col == "criado_em" and 59.9 < dias < 60.1
