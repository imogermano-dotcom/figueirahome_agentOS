import gzip

import httpx

from app.integrations import ego_api


def test_medir_conta_e_grava_ao_fim_do_intervalo(monkeypatch):
    gravados = []

    class _T:
        def insert(self, linha):
            gravados.append(linha)
            return self

        def execute(self):
            return None

    class _Sb:
        def table(self, _):
            return _T()

    monkeypatch.setattr("app.db.supabase_client.get_supabase", lambda: _Sb())
    corpo = gzip.compress(b'{"data": ' + b"1" * 1000 + b"}")
    cli = httpx.Client(transport=httpx.MockTransport(
        lambda rq: httpx.Response(200, content=corpo, headers={"content-encoding": "gzip"})))
    ego_api._consumo.clear()
    monkeypatch.setattr(ego_api, "_FLUSH_S", 300)
    monkeypatch.setattr(ego_api, "_consumo_desde", ego_api.time.time())
    r = cli.post("http://x/a/B", content=b"abc")
    ego_api._medir(r)
    assert ego_api._consumo["/a/B"][0] == 1 and not gravados
    assert ego_api._consumo["/a/B"][2] > 0  # (a rede só conta com transporte real)
    monkeypatch.setattr(ego_api, "_consumo_desde", 0)
    ego_api._medir(r)
    assert gravados[0]["tipo"] == "ego_api_consumo" and gravados[0]["resumo"]["pedidos"] == 2
    assert gravados[0]["resumo"]["enviados"] == 6 and not ego_api._consumo
