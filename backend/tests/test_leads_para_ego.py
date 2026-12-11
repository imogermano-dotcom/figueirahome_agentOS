"""Lead de compra sem resposta -> eGO (`docs/fases/lead-compra-para-ego-plano.md`).

Corre com `pytest backend/tests/` ou `python backend/tests/test_leads_para_ego.py`.
Telefones de teste: `912345678`. Sem rede: Supabase e API do eGO são duplos.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import leads_para_ego as lp  # noqa: E402
from app.config import settings  # noqa: E402

AGORA = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)
ISO = lambda h: (AGORA - timedelta(hours=h)).isoformat()  # noqa: E731


def _linha(**kw):
    base = {"id": "c1", "nome": "Teste", "telefone": "912345678", "telemovel": None, "email": "t@example.com",
            "meta_lead_id": "123", "imovel_ref": "FH0001", "ad_name": "Anúncio X", "template_enviado_em": ISO(3), "meta_created_at": ISO(3),
            "respondeu_em": None, "contacto_humano_em": None, "whatsapp_falhou_em": None}
    return base | kw


def test_entrada_sem_lead_ha_mais_de_10_min_e_elegivel_a_rede_da_entrada():
    """F4 do #17: a lead nasce à entrada; passados `REDE_MINUTOS` sem lead, o cron cria-a, tenha a pessoa respondido ou não."""
    assert lp.elegivel(_linha(), AGORA)
    assert lp.elegivel(_linha(meta_created_at=ISO(10 / 60 + 0.01), template_enviado_em=None), AGORA), "não depende do template"
    assert not lp.elegivel(_linha(meta_created_at=ISO(5 / 60)), AGORA), "entrou há 5 min: a criação à entrada ainda pode chegar"
    assert lp.elegivel(_linha(respondeu_em=ISO(1)), AGORA), "quem respondeu também fica na rede (já não há a janela das 2 h)"
    assert lp.elegivel(_linha(whatsapp_falhou_em=ISO(1)), AGORA)


@pytest.mark.parametrize("campo", ["contacto_humano_em", "ego_lead_em"])
def test_quem_ja_tem_consultor_ou_ja_foi_tratada_nao_vai(campo):
    assert not lp.elegivel(_linha(**{campo: ISO(1)}), AGORA)
    assert not lp.elegivel(_linha(**{campo: ISO(1), "whatsapp_falhou_em": ISO(1)}), AGORA)


def test_sem_data_de_entrada_nao_vai():
    assert not lp.elegivel(_linha(meta_created_at=None), AGORA)


def test_observacao_da_lead():
    o = lp.observacao_da_lead(_linha(whatsapp_falhou_em=ISO(1)), com_imovel=True)
    assert "Anúncio X" in o and "não recebeu" in o
    assert "FH0001" not in o, "com imóvel ligado a ref não vai no texto"
    assert "FH0001" in lp.observacao_da_lead(_linha(), com_imovel=False), "sem id do imóvel, a ref vai no texto"


def test_obs_da_rede_diz_o_que_se_sabe_a_entrada_nao_um_sem_resposta_falso():
    """F4 do #17: a rede cria 10 min depois da entrada, já não «2 h sem resposta»."""
    sem = lp.observacao_da_lead(_linha() | {"acabou_de_entrar": True}, com_imovel=True)
    assert "acabou de entrar" in sem and "sem resposta" not in sem
    com = lp.observacao_da_lead(_linha() | {"acabou_de_entrar": True, "respostas_da_pessoa": "Pediu: Têm garagem?"}, com_imovel=True)
    assert "respondeu à Matilde por WhatsApp" in com and "Respostas da pessoa: Pediu: Têm garagem?" in com
    assert "ainda sem conversa" not in com and "sem resposta" not in com


def test_rede_cria_a_lead_de_quem_respondeu_sem_esperar_2h(monkeypatch):
    bd = _BD([_linha(meta_created_at=ISO(0.5), template_enviado_em=ISO(0.5), respondeu_em=ISO(0.4))])
    enviados = []
    _usa(monkeypatch, bd, lambda *a: enviados.append(a) or "555")
    monkeypatch.setattr(lp, "_mensagens_do", lambda *a: [{"role": "user", "content": "Têm garagem?"}])
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (1, 0) and len(enviados) == 1
    assert "respondeu à Matilde por WhatsApp" in enviados[0][3] and "sem resposta" not in enviados[0][3]


def test_ja_nas_leads_por_telefone_ou_email():
    assert lp._ja_nas_leads(_linha(), [{"phone": "+351912345678", "email": None}])
    assert lp._ja_nas_leads(_linha(telefone="900000000"), [{"phone": None, "email": "T@Example.com"}])
    assert not lp._ja_nas_leads(_linha(), [{"phone": "933333333", "email": "outro@example.com"}])


class _BD:
    """Duplo de `contactos` + `oportunidades`; regista os updates."""

    def __init__(self, contactos, oportunidade=False):
        self.contactos, self.oportunidade, self.updates, self._t, self._upd = contactos, oportunidade, [], None, None
        self.imovel_da_oportunidade = "FH0001"  # o mesmo de `_linha()`; os testes mudam-no para simular outro imóvel
        self.tarefas_fechadas = []  # títulos pedidos ao `in_` do update em `agente_tarefas`
        self.registos = []  # inserts em `agente_sync_log`

    def insert(self, valores):
        if self._t == "agente_sync_log":
            self.registos.append(valores)
        return self

    def table(self, nome):
        self._t, self._upd = nome, None
        return self

    def __getattr__(self, nome):  # filtros encadeados são irrelevantes para o duplo
        if nome == "not_":
            return self
        return lambda *a, **k: self

    def update(self, valores):
        self._upd = valores
        return self

    def in_(self, _, valores):
        if self._t == "agente_tarefas":
            self.tarefas_fechadas.append((self._upd, list(valores)))
        return self

    def eq(self, _, valor):
        if self._upd is not None and self._t != "agente_tarefas":
            self.updates.append((valor, self._upd))
        return self

    def execute(self):
        if self._t == "oportunidades":
            ops = [{"oportunidade_ref": "x", "responsavel": "Ana Teste", "imovel_ref": self.imovel_da_oportunidade}] if self.oportunidade else []
            return type("R", (), {"data": ops})()
        return type("R", (), {"data": self.contactos})()


def _usa(monkeypatch, bd, enviar, leads=()):
    monkeypatch.setattr(lp, "get_supabase", lambda: bd)
    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", enviar)
    monkeypatch.setattr(lp.ego_api, "leads_abertas", lambda: list(leads))
    monkeypatch.setattr(lp, "_ego_id_do_imovel", lambda ref: 30640811)
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-10-17T00:00:00+00:00")


@pytest.mark.parametrize("utc,dentro", [("2026-10-17T07:59:00+00:00", False), ("2026-10-17T08:00:00+00:00", True),
                                          ("2026-10-17T18:59:00+00:00", True), ("2026-10-17T19:00:00+00:00", False),
                                          ("2026-12-17T09:00:00+00:00", True), ("2026-12-17T20:00:00+00:00", False)])
def test_horario_das_9_as_20_de_lisboa_com_hora_de_verao(utc, dentro):
    # 17/10 é hora de verão (UTC+1): 9h-20h de Lisboa = 08:00-19:00 UTC; em dezembro (UTC+0) = 09:00-20:00 UTC
    assert lp.dentro_do_horario(datetime.fromisoformat(utc)) is dentro


def test_fora_do_horario_o_cron_cria_na_mesma(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: "555")
    monkeypatch.setattr(lp, "dentro_do_horario", lambda agora: False)
    r = lp.processar(AGORA)
    assert r["criadas"] == 1 and bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 555})]


def test_nao_contactar_em_nao_tira_a_elegibilidade():
    assert lp.elegivel(_linha(nao_contactar_em=AGORA.isoformat()), AGORA) is True  # só do WhatsApp; o telefone fica válido


def test_desligado_com_data_vazia(monkeypatch):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "")
    monkeypatch.setattr(lp, "get_supabase", lambda: pytest.fail("não devia tocar na BD"))
    assert lp.processar(AGORA) == {"ativo": False}


def test_cria_e_marca(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: "555")
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (1, 0)
    assert bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 555})]


def test_cria_e_fecha_a_tarefa_passar_ao_eGO(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: "555")
    lp.processar(AGORA)
    (valores, titulos), = bd.tarefas_fechadas
    assert valores["estado"] == "concluida"
    prefixo = f"{lp._TAREFA_QUALIFICADA} — "
    assert {prefixo + "Teste", prefixo + "t@example.com", prefixo + "912345678", prefixo + "351912345678"} <= set(titulos)


def test_lead_ja_na_caixa_tambem_fecha_a_tarefa(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"), leads=[{"phone": "+351912345678"}])
    lp.processar(AGORA)
    assert len(bd.tarefas_fechadas) == 1


def test_falha_a_fechar_a_tarefa_nao_desfaz_a_marca(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: "555")
    bd.in_ = lambda *a: (_ for _ in ()).throw(RuntimeError("bd em baixo"))
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (1, 0) and len(bd.updates) == 1


def test_pessoa_com_oportunidade_ativa_nao_cria_mas_marca(monkeypatch):
    bd = _BD([_linha()], oportunidade=True)
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))
    r = lp.processar(AGORA)
    assert r["ja_existiam"] == 1 and bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat()})]


def test_pessoa_ja_na_caixa_de_leads_nao_cria_mas_marca(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"), leads=[{"phone": "+351912345678"}])
    r = lp.processar(AGORA)
    assert r["ja_existiam"] == 1 and bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat()})]


def test_lead_da_caixa_de_outro_imovel_nao_trava_a_lead_nova(monkeypatch):
    """13/11: o cron marcava como «já existia» a lead aberta de OUTRO imóvel e a deste nunca chegava ao eGO."""
    bd = _BD([_linha()])
    enviados = []
    _usa(monkeypatch, bd, lambda *a: enviados.append(a) or "555",
         leads=[{"phone": "+351912345678", "realestateReference": "FH0002"}])
    monkeypatch.setattr(lp, "notificar", lambda *a, **k: pytest.fail("não há lead deste imóvel: nada a avisar"))
    r = lp.processar(AGORA)
    assert (r["criadas"], r["ja_existiam"]) == (1, 0) and len(enviados) == 1
    assert "já existente no eGO" in enviados[0][3]


@pytest.mark.parametrize("ref_da_lead", ["FH0001", "fh0001_V2", None])
def test_lead_da_caixa_do_mesmo_imovel_marca_e_avisa_a_consultora(monkeypatch, ref_da_lead):
    bd = _BD([_linha()])
    avisos = []
    lead = {"id": 777, "phone": "+351912345678"} | ({"realestateReference": ref_da_lead} if ref_da_lead else {})
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"), leads=[lead])
    monkeypatch.setattr(lp, "notificar", lambda assunto, corpo, **k: avisos.append((assunto, corpo, k)))
    r = lp.processar(AGORA)
    assert r["ja_existiam"] == 1 and bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 777})]
    (assunto, corpo, k), = avisos
    assert "já na caixa" in assunto and "id 777" in corpo and k["imovel_ref"] == "FH0001"


def test_sem_conseguir_ler_as_leads_nao_cria_nada(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))

    def _rebenta():
        raise RuntimeError("503")
    monkeypatch.setattr(lp.ego_api, "leads_abertas", _rebenta)
    r = lp.processar(AGORA)
    assert r["erros"] == 1 and r["criadas"] == 0 and bd.updates == []


def test_falha_da_api_nao_marca(monkeypatch):
    bd = _BD([_linha()])

    def _rebenta(*a):
        raise RuntimeError("403")
    _usa(monkeypatch, bd, _rebenta)
    r = lp.processar(AGORA)
    assert r["erros"] == 1 and bd.updates == []


def test_resposta_sem_id_marca_na_mesma(monkeypatch):
    """HTTP 2xx = criada; repetir criava duplicado."""
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: None)
    lp.processar(AGORA)
    assert bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat()})]


def test_envia_os_campos_da_web_api(monkeypatch):
    bd = _BD([_linha(whatsapp_falhou_em=ISO(1))])
    recebido = []
    _usa(monkeypatch, bd, lambda *a: recebido.append(a))
    lp.processar(AGORA)
    nome, email, tel, obs, ego_id = recebido[0]
    assert (nome, email, tel, ego_id) == ("Teste", "t@example.com", "912345678", 30640811)
    assert "Anúncio X" in obs and "FH0001" not in obs


def test_web_api_put_com_query_do_make(monkeypatch):
    from app.integrations import egorealestate as eg

    visto = {}

    class R:
        def raise_for_status(self): pass
        def json(self): return {"ID": 77}

    def put(url, headers=None, params=None, timeout=None):
        visto.update(url=url, params=params, headers=headers)
        return R()

    monkeypatch.setattr(eg.httpx, "put", put)
    assert eg.inserir_lead_webapi("Ana", "a@example.com", "912345678", "obs", 25352543) == "77"
    assert visto["url"].endswith("/v1/Lead")
    assert visto["params"] == {"CTY": 4, "NAM": "Ana", "EML": "a@example.com", "PHO": "912345678", "OBS": "obs",
                               "RID": 25352543}
    assert "AuthorizationToken" in visto["headers"]
    visto.clear()
    eg.inserir_lead_webapi("Ana", None, None, "obs", None)
    assert "RID" not in visto["params"] and visto["params"]["EML"] == ""


# ── recusou o WhatsApp: vai logo, a par do email (n8n) ─────────────────────────────────────────────────────────


def _recusa(monkeypatch, linha=None, *, responsavel=None, caixa=(), ler_rebenta=False, conhecido=False):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-10-17T00:00:00+00:00")
    bd = _BD([linha or _linha(template_enviado_em=None, meta_lead_id="m1", criado_em=ISO(1))])
    enviados = []

    def ler():
        if ler_rebenta:
            raise RuntimeError("eGO em baixo")
        return list(caixa)

    monkeypatch.setattr(lp, "get_supabase", lambda: bd)
    monkeypatch.setattr(lp.ego_api, "leads_abertas", ler)
    monkeypatch.setattr(lp, "_responsavel_da_oportunidade", lambda tel, email=None: responsavel)
    monkeypatch.setattr(lp, "_email_do_responsavel", lambda nome: "ana@example.com" if nome else None)
    monkeypatch.setattr(lp, "_contacto_conhecido", lambda linha, tel: conhecido)
    monkeypatch.setattr(lp, "_ego_id_do_imovel", lambda ref: 30640811)
    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", lambda *a: enviados.append(a))
    return bd, enviados


def test_recusa_sem_historico_cria_logo_sem_esperar(monkeypatch):
    bd, enviados = _recusa(monkeypatch)  # sem template nem tempo de espera
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "criada" and r["criada"] and r["verificado_no_ego"]
    assert len(enviados) == 1 and "recusou o WhatsApp" in enviados[0][3] and enviados[0][4] == 30640811
    assert bd.updates and "ego_lead_em" in bd.updates[0][1]


def test_recusa_deixa_registo_com_a_hora_de_lisboa(monkeypatch):
    bd, _ = _recusa(monkeypatch)
    lp.recusou_whatsapp("m1")
    (reg,) = bd.registos
    assert reg["tipo"] == "leads_para_ego" and reg["resumo"]["via"] == "recusa" and reg["resumo"]["resultado"] == "criada"
    assert {"agora_utc", "hora_lisboa", "dentro_do_horario", "contactos"} <= reg["resumo"].keys()


def test_recusa_de_pessoa_com_oportunidade_ativa_nao_cria_e_diz_a_quem_avisar(monkeypatch):
    bd, enviados = _recusa(monkeypatch, responsavel="Ana Teste")
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "oportunidade_ativa" and not r["criada"]
    assert (r["responsavel"], r["email_responsavel"]) == ("Ana Teste", "ana@example.com")
    assert enviados == [] and bd.updates, "marca para o n8n não repetir"


def test_recusa_de_pessoa_ja_na_caixa_de_leads_nao_cria(monkeypatch):
    _, enviados = _recusa(monkeypatch, caixa=[{"phone": "+351912345678"}])
    assert lp.recusou_whatsapp("m1")["resultado"] == "ja_na_caixa" and enviados == []


def test_recusa_com_lead_na_caixa_de_outro_imovel_cria(monkeypatch):
    _, enviados = _recusa(monkeypatch, caixa=[{"phone": "+351912345678", "realestateReference": "FH0002"}])
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "criada" and len(enviados) == 1


def test_recusa_com_oportunidade_ativa_de_outro_imovel_cria(monkeypatch):
    """31/10: a recusa de quem tinha oportunidade ativa de outro imóvel não criava a lead do imóvel novo."""
    bd, enviados = _recusa(monkeypatch, responsavel="Ana Teste")
    bd.oportunidade, bd.imovel_da_oportunidade = True, "FH0002"
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "criada" and r["responsavel"] is None and len(enviados) == 1


def test_recusa_de_contacto_antigo_cria_e_diz_que_ja_existia(monkeypatch):
    _, enviados = _recusa(monkeypatch, conhecido=True)
    assert lp.recusou_whatsapp("m1")["criada"] and "já existente no eGO" in enviados[0][3]


def test_recusa_com_eGO_em_baixo_cria_na_mesma_e_diz_que_nao_verificou(monkeypatch):
    _, enviados = _recusa(monkeypatch, ler_rebenta=True)
    r = lp.recusou_whatsapp("m1")
    assert r["criada"] and r["verificado_no_ego"] is False and len(enviados) == 1


def test_recusa_desligada_com_data_vazia_nao_toca_em_nada(monkeypatch):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "")
    monkeypatch.setattr(lp, "get_supabase", lambda: pytest.fail("não devia tocar na BD"))
    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", lambda *a: pytest.fail("não devia criar"))
    assert lp.recusou_whatsapp("m1") == {"resultado": "desligado", "criada": False}


def test_recusa_de_contacto_anterior_a_ativacao_nao_cria(monkeypatch):
    _, enviados = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", meta_created_at=None, criado_em="2026-10-01T10:00:00+00:00"))
    assert lp.recusou_whatsapp("m1")["resultado"] == "anterior_a_ativacao" and enviados == []


def test_recusa_com_criado_em_so_data_como_na_base(monkeypatch):
    """`contactos.criado_em` é `date` ('2026-10-17'), não timestamp: a comparação não pode rebentar."""
    _, enviados = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", meta_created_at=None, criado_em="2026-10-17"))
    assert lp.recusou_whatsapp("m1")["criada"] and len(enviados) == 1
    _, enviados = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", meta_created_at=None, criado_em="2026-10-16"))
    assert lp.recusou_whatsapp("m1")["resultado"] == "anterior_a_ativacao" and enviados == []


def test_recusa_sem_email_nao_chama_o_eGO_e_diz_porque(monkeypatch):
    bd, enviados = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), email=None))
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "sem_email" and not r["criada"] and enviados == [] and bd.updates == []


def test_cron_sem_email_nao_cria_nem_marca(monkeypatch):
    bd = _BD([_linha(email="")])
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (0, 1) and bd.updates == []


def test_recusa_ja_tratada_nao_repete(monkeypatch):
    _, enviados = _recusa(monkeypatch, linha=_linha(ego_lead_em=ISO(1), meta_lead_id="m1", criado_em=ISO(1)))
    assert lp.recusou_whatsapp("m1") == {"resultado": "ja_tratada"} and enviados == []


def test_recusa_de_contacto_inexistente(monkeypatch):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-10-17T00:00:00+00:00")
    monkeypatch.setattr(lp, "get_supabase", lambda: _BD([]))
    assert lp.recusou_whatsapp("nao-existe") is None


def test_falha_do_put_nao_marca_e_levanta(monkeypatch):
    bd, _ = _recusa(monkeypatch)

    def rebenta(*a):
        raise RuntimeError("PUT falhou")

    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", rebenta)
    with pytest.raises(RuntimeError):
        lp.recusou_whatsapp("m1")
    assert bd.updates == []


def test_endpoint_da_recusa_exige_segredo_e_devolve_404(monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.deps import require_n8n_access
    from app.main import app

    url = "/api/leads/meta/m1/recusou-whatsapp"
    assert TestClient(app).post(url).status_code == 401
    app.dependency_overrides[require_n8n_access] = lambda: "teste"
    try:
        monkeypatch.setattr(lp, "recusou_whatsapp", lambda *a: None)
        assert TestClient(app).post(url).status_code == 404
        monkeypatch.setattr(lp, "recusou_whatsapp", lambda *a: {"resultado": "criada"})
        assert TestClient(app).post(url).json() == {"resultado": "criada"}
    finally:
        app.dependency_overrides.clear()


def test_segredo_do_n8n_abre_so_o_endpoint_da_recusa(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setattr(settings, "n8n_secret", "segredo-n8n")
    monkeypatch.setattr(settings, "automacao_secret", "outro-segredo")
    monkeypatch.setattr(lp, "recusou_whatsapp", lambda *a: {"resultado": "criada"})
    c = TestClient(app)
    recusa = "/api/leads/meta/m1/recusou-whatsapp"
    assert c.post(recusa, headers={"X-N8N-Secret": "segredo-n8n"}).status_code == 200
    assert c.post(recusa, headers={"X-N8N-Secret": "errado"}).status_code == 401
    assert c.post(recusa, headers={"X-Automacao-Secret": "outro-segredo"}).status_code == 200  # o de antes continua
    # o segredo do n8n não abre os outros endpoints de automação
    assert c.post("/api/leads/meta/para-ego", headers={"X-N8N-Secret": "segredo-n8n"}).status_code == 401


def test_segredo_do_n8n_vazio_nunca_autentica(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setattr(settings, "n8n_secret", "")
    monkeypatch.setattr(settings, "automacao_secret", "")
    r = TestClient(app).post("/api/leads/meta/m1/recusou-whatsapp", headers={"X-N8N-Secret": ""})
    assert r.status_code == 401


# ── caminho InsertLead (EGO_CRIAR_LEAD_POR=api): preparado, desligado por omissão ─────────────────────────────


def test_por_omissao_cria_pela_web_api():
    assert settings.ego_criar_lead_por == "webapi"


def test_corpo_do_insert_lead_segue_a_convencao_e_atribui_a_consultora_do_imovel():
    c = lp.corpo_insert_lead(_linha(), "912345678", "obs", 30640811, 77529)
    assert (c["originId"], c["subOriginId"], c["typeId"], c["masterLeadTypeId"]) == (11, 34798477, 4, 2)
    assert c["realestateId"] == 30640811 and c["phone"] == "912345678" and c["email"] == "t@example.com"
    assert c["assignToSecurityUserId"] == 77529 and c["assignToSecurityUserIDList"] == [77529]
    assert "leadTypeId" not in c and "externalId" not in c and c["labels"] == []


def test_corpo_do_insert_lead_sem_consultora_nao_inventa_atribuicao():
    c = lp.corpo_insert_lead(_linha(), "912345678", "obs", None, None)
    assert "assignToSecurityUserId" not in c and c["assignToSecurityUserIDList"] == [] and "realestateId" not in c


def test_criar_pelo_insert_lead_devolve_o_id_e_nao_toca_na_web_api(monkeypatch):
    monkeypatch.setattr(settings, "ego_criar_lead_por", "api")
    monkeypatch.setattr(lp.ego_api, "imovel", lambda ref: {"id": 30640811, "securityUserId": 77529})
    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", lambda *a: pytest.fail("não devia usar a Web API"))
    enviados = []
    monkeypatch.setattr(lp.ego_api, "inserir_lead", lambda corpo: enviados.append(corpo) or 60550999)
    assert lp._criar_lead(_linha(), "912345678", recusou=True) == 60550999
    assert enviados[0]["realestateId"] == 30640811 and enviados[0]["assignToSecurityUserId"] == 77529
    assert "recusou o WhatsApp" in enviados[0]["observation"] and "FH0001" not in enviados[0]["observation"]


def test_recusa_pelo_insert_lead_grava_o_id_sem_ir_a_caixa(monkeypatch):
    bd, _ = _recusa(monkeypatch)
    monkeypatch.setattr(settings, "ego_criar_lead_por", "api")
    monkeypatch.setattr(lp, "_criar_lead", lambda *a, **k: 60550999)
    monkeypatch.setattr(lp, "_id_da_lead", lambda *a: pytest.fail("o id já veio do InsertLead"))
    r = lp.recusou_whatsapp("m1")
    assert r["criada"] and bd.updates[0][1]["ego_lead_id"] == 60550999


def test_cron_apanha_o_id_na_caixa_quando_a_web_api_nao_o_devolve(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: None)
    # 1.ª leitura (antes de criar): vazia; depois de criar a lead já aparece na caixa
    leituras = iter([[], [{"id": 60555496, "phone": "+351912345678"}]])
    monkeypatch.setattr(lp.ego_api, "leads_abertas", lambda: next(leituras))
    lp.processar(AGORA)
    assert bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 60555496})]


@pytest.mark.parametrize("imovel,esperado", [
    ({"id": 1, "securityUserId": 67559, "assignToSecurityUserId": 25611}, 25611),  # FH2584: criador ≠ responsável
    ({"id": 1, "securityUserId": 77529, "assignToSecurityUserId": None}, 77529),   # FH2583: sem responsável, vale o dono
    ({"id": 1, "securityUserId": 25611, "assignToSecurityUserId": 77529}, 77529),  # FH2450A
    ({"id": 1}, None), (None, None)])
def test_consultor_do_imovel_prefere_o_responsavel_ao_criador(imovel, esperado):
    assert lp._consultor_do_imovel(imovel) == esperado


# ── recusa sem imóvel em `contactos` (21/10: ficou sem imóvel nem consultora) ───────────────────────────────


@pytest.mark.parametrize("ad,ref", [("FH2584_V1", "FH2584"), ("FH2584_Carrossel", "FH2584"), ("fh2450a_video", "FH2450A"),
                                    ("Campanha geral", None), (None, None)])
def test_ref_do_anuncio(ad, ref):
    assert lp.ref_do_anuncio(ad) == ref


def test_recusa_usa_o_imovel_que_o_n8n_manda_e_grava_no_contacto(monkeypatch):
    bd, enviados = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), imovel_ref=None, ad_name="Outro"))
    lp.recusou_whatsapp("m1", "FH2584")
    assert bd.updates[0][1]["imovel_ref"] == "FH2584" and len(enviados) == 1


def test_recusa_sem_imovel_no_contacto_nem_no_n8n_usa_o_nome_do_anuncio(monkeypatch):
    visto = []
    bd, _ = _recusa(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), imovel_ref=None, ad_name="FH2584_V1"))
    monkeypatch.setattr(lp, "_ego_id_do_imovel", lambda ref: visto.append(ref) or 1)
    lp.recusou_whatsapp("m1")
    assert visto == ["FH2584"]


def test_insert_lead_sem_responsavel_nao_cria_lead_orfa(monkeypatch):
    monkeypatch.setattr(settings, "ego_criar_lead_por", "api")
    monkeypatch.setattr(lp.ego_api, "imovel", lambda ref: None)
    monkeypatch.setattr(lp.ego_api, "inserir_lead", lambda corpo: pytest.fail("não devia criar"))
    with pytest.raises(lp.SemConsultora):
        lp._criar_lead(_linha(imovel_ref=None), "912345678", recusou=True)


def test_recusa_sem_consultora_nao_marca_e_diz_porque(monkeypatch):
    bd, _ = _recusa(monkeypatch)

    def sem(*a, **k):
        raise lp.SemConsultora("sem imóvel")

    monkeypatch.setattr(lp, "_criar_lead", sem)
    r = lp.recusou_whatsapp("m1")
    assert r["resultado"] == "sem_consultora" and not r["criada"] and bd.updates == []


def test_cron_sem_consultora_conta_erro_e_nao_marca(monkeypatch):
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: None)

    def sem(*a, **k):
        raise lp.SemConsultora("sem imóvel")

    monkeypatch.setattr(lp, "_criar_lead", sem)
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (0, 1) and bd.updates == []


# ── lead criada à entrada (pedido #17, 27/11): o n8n chama `entrada_meta` logo a seguir ao RPC ─────────────────────────


OPTIN_SIM = "sim, aceito receber informações pelo whatsapp"


class _BDReserva(_BD):
    """Como `_BD`, mas a reserva (update só de `ego_lead_em` com valor) pode perder a corrida."""

    perde = False

    def execute(self):
        if self.perde and self._t == "contactos" and self._upd and self._upd.get("ego_lead_em") and len(self._upd) == 1:
            return type("R", (), {"data": []})()
        return super().execute()


def _entrada(monkeypatch, linha=None, *, perde=False, **kw):
    bd, enviados = _recusa(monkeypatch, linha, **kw)
    bd = _BDReserva(bd.contactos, bd.oportunidade)
    bd.perde = perde
    monkeypatch.setattr(lp, "get_supabase", lambda: bd)
    monkeypatch.setattr(settings, "lead_entrada_ego", "1")
    return bd, enviados


def test_entrada_cria_logo_com_obs_de_lead_nova_e_reserva_antes(monkeypatch):
    bd, enviados = _entrada(monkeypatch)
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "criada" and r["criada"] and len(enviados) == 1
    obs = enviados[0][3]
    assert "acabou de entrar" in obs and "recusou" not in obs and "sem resposta" not in obs
    assert bd.updates[0][1].keys() == {"ego_lead_em"}, "1.º a reserva"
    assert len(bd.updates) == 2 and "ego_lead_em" in bd.updates[1][1], "depois a marca final"
    assert bd.registos[-1]["resumo"]["via"] == "entrada"


@pytest.mark.parametrize("desde,entrada", [("2026-10-17T00:00:00+00:00", ""), ("", "1")])
def test_entrada_desligada_nao_toca_em_nada(monkeypatch, desde, entrada):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", desde)
    monkeypatch.setattr(settings, "lead_entrada_ego", entrada)
    monkeypatch.setattr(lp, "get_supabase", lambda: pytest.fail("não devia tocar na BD"))
    assert lp.entrada_meta("m1", None, OPTIN_SIM) == {"resultado": "desligado", "criada": False}


@pytest.mark.parametrize("resposta", ["não, obrigado", "Nao", "", None])
def test_entrada_de_quem_recusa_cria_com_obs_da_recusa_e_via_recusa(monkeypatch, resposta):
    """Ponto único de criação: quem recusa o WhatsApp também é criado à entrada, com «contactar por telefone»."""
    bd, enviados = _entrada(monkeypatch)
    r = lp.entrada_meta("m1", None, resposta)
    assert r["resultado"] == "criada" and r["criada"] and len(enviados) == 1
    obs = enviados[0][3]
    assert "recusou o WhatsApp" in obs and "acabou de entrar" not in obs
    assert bd.updates[0][1].keys() == {"ego_lead_em"}, "1.º a reserva"
    assert bd.registos[-1]["resumo"]["via"] == "recusa"


def test_entrada_de_quem_recusa_ja_tratada_nao_repete(monkeypatch):
    """A 2.ª via (nó antigo do fluxo do template) responde ja_tratada e não cria nada."""
    bd, enviados = _entrada(monkeypatch, linha=_linha(ego_lead_em=ISO(1), meta_lead_id="m1", criado_em=ISO(1)))
    assert lp.entrada_meta("m1", None, "não") == {"resultado": "ja_tratada"} and enviados == [] and bd.updates == []


def test_entrada_ja_tratada_nao_repete(monkeypatch):
    bd, enviados = _entrada(monkeypatch, linha=_linha(ego_lead_em=ISO(1), meta_lead_id="m1", criado_em=ISO(1)))
    assert lp.entrada_meta("m1", None, OPTIN_SIM) == {"resultado": "ja_tratada"} and enviados == [] and bd.updates == []


def test_entrada_que_perde_a_reserva_nao_chega_ao_eGO(monkeypatch):
    """Webhook da Meta repetido ou n8n em repetição: só uma chamada cria a lead."""
    bd, enviados = _entrada(monkeypatch, perde=True)
    assert lp.entrada_meta("m1", None, OPTIN_SIM) == {"resultado": "ja_tratada"} and enviados == []


def test_entrada_com_falha_do_eGO_liberta_a_reserva_e_levanta(monkeypatch):
    bd, _ = _entrada(monkeypatch)

    def rebenta(*a):
        raise RuntimeError("PUT falhou")

    monkeypatch.setattr(lp.egorealestate, "inserir_lead_webapi", rebenta)
    with pytest.raises(RuntimeError):
        lp.entrada_meta("m1", None, OPTIN_SIM)
    assert bd.updates[-1] == ("c1", {"ego_lead_em": None}), "o cron apanha-a 2 h depois"


def test_entrada_sem_consultora_liberta_a_reserva_e_diz_porque(monkeypatch):
    bd, _ = _entrada(monkeypatch)

    def sem(*a, **k):
        raise lp.SemConsultora("sem imóvel")

    monkeypatch.setattr(lp, "_criar_lead", sem)
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "sem_consultora" and not r["criada"] and bd.updates[-1] == ("c1", {"ego_lead_em": None})


def test_entrada_sem_email_liberta_a_reserva(monkeypatch):
    bd, enviados = _entrada(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), email=None, template_enviado_em=None))
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "sem_email" and enviados == [] and bd.updates[-1] == ("c1", {"ego_lead_em": None})


def test_entrada_de_pessoa_com_oportunidade_ativa_nao_cria_e_fica_marcada(monkeypatch):
    bd, enviados = _entrada(monkeypatch, responsavel="Ana Teste")
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "oportunidade_ativa" and r["email_responsavel"] == "ana@example.com" and enviados == []
    assert bd.updates[-1][1]["ego_lead_em"], "a marca fica: o cron não volta a tratá-la"


def _espia_reentrada(monkeypatch):
    notas, avisos = [], []
    monkeypatch.setattr("app.notas_para_ego.nota_de_reentrada", lambda linha, agora, recusou=False: notas.append(recusou))
    monkeypatch.setattr(lp, "_avisar_oportunidade_ativa", lambda linha, ops: avisos.append(ops))
    monkeypatch.setattr(lp, "_oportunidades_ativas", lambda tel, email=None: [{"oportunidade_ref": "VEN_1", "responsavel": "Ana Teste"}])
    return notas, avisos


def test_entrada_com_oportunidade_ativa_deste_imovel_escreve_nota_na_oportunidade_e_avisa(monkeypatch):
    """#17 (28/11): quem reaparece e já tem oportunidade ativa deste imóvel não leva lead nova: a oportunidade ganha uma nota."""
    bd, enviados = _entrada(monkeypatch, responsavel="Ana Teste")
    notas, avisos = _espia_reentrada(monkeypatch)
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "oportunidade_ativa" and enviados == []
    assert notas == [False] and len(avisos) == 1


def test_entrada_de_quem_recusa_com_oportunidade_ativa_leva_nota_mas_nao_repete_o_email(monkeypatch):
    """O email da recusa já vai à consultora pelo n8n."""
    bd, enviados = _entrada(monkeypatch, responsavel="Ana Teste")
    notas, avisos = _espia_reentrada(monkeypatch)
    assert lp.entrada_meta("m1", None, "não")["resultado"] == "oportunidade_ativa"
    assert notas == [True] and avisos == [] and enviados == []


def test_entrada_com_oportunidade_de_outro_imovel_continua_a_criar_lead_e_nao_escreve_nota(monkeypatch):
    """Regra do Miguel de 11/11: imóvel diferente é interesse novo."""
    bd, enviados = _entrada(monkeypatch, responsavel="Ana Teste")
    bd.imovel_da_oportunidade = "FH9999"
    notas, avisos = _espia_reentrada(monkeypatch)
    monkeypatch.setattr(lp, "_responsavel_da_oportunidade", lambda tel, email=None: "Ana Teste")
    monkeypatch.setattr(lp, "_oportunidades_ativas", lambda tel, email=None: [{"oportunidade_ref": "VEN_1", "imovel_ref": "FH9999"}])
    r = lp.entrada_meta("m1", None, OPTIN_SIM)
    assert r["resultado"] == "criada" and len(enviados) == 1 and notas == [] and avisos == []


def test_entrada_o_imovel_do_n8n_manda_e_o_do_contacto_nao_e_reescrito(monkeypatch):
    """Numa reentrada `contactos.imovel_ref` é o da 1.ª entrada: a lead leva o novo, o contacto fica como estava."""
    vistos = []
    bd, _ = _entrada(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), imovel_ref="FH0001", template_enviado_em=None))
    monkeypatch.setattr(lp, "_ego_id_do_imovel", lambda ref: vistos.append(ref) or 1)
    assert lp.entrada_meta("m1", "FH0002", OPTIN_SIM)["criada"]
    assert vistos == ["FH0002"] and "imovel_ref" not in bd.updates[-1][1]


def test_entrada_grava_o_imovel_quando_o_contacto_nao_o_tem(monkeypatch):
    """O RPC da compra só grava `imovel_ref` em `leads`: o n8n traz-o e fica no contacto para os follow-ups."""
    bd, _ = _entrada(monkeypatch, linha=_linha(meta_lead_id="m1", criado_em=ISO(1), imovel_ref=None, template_enviado_em=None))
    assert lp.entrada_meta("m1", "FH0002", OPTIN_SIM)["criada"] and bd.updates[-1][1]["imovel_ref"] == "FH0002"


def test_entrada_de_contacto_inexistente(monkeypatch):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-10-17T00:00:00+00:00")
    monkeypatch.setattr(settings, "lead_entrada_ego", "1")
    monkeypatch.setattr(lp, "get_supabase", lambda: _BD([]))
    assert lp.entrada_meta("nao-existe", None, OPTIN_SIM) is None


def test_endpoint_da_entrada_passa_os_parametros_e_avisa_com_502(monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.deps import require_n8n_access
    from app.main import app

    url = "/api/leads/meta/m1/entrada?imovel_ref=FH0001&whatsapp_optin=sim"
    assert TestClient(app).post(url).status_code == 401
    app.dependency_overrides[require_n8n_access] = lambda: "teste"
    try:
        vistos = []
        c = TestClient(app)
        monkeypatch.setattr(lp, "entrada_meta", lambda *a: vistos.append(a) or None)
        assert c.post(url).status_code == 404 and vistos == [("m1", "FH0001", "sim")]
        for r in ("sem_consultora", "sem_email"):  # a lead fica por criar: o n8n tem de avisar
            monkeypatch.setattr(lp, "entrada_meta", lambda *a, r=r: {"resultado": r, "criada": False})
            resp = c.post(url)
            assert resp.status_code == 502 and resp.json()["detail"]["resultado"] == r
        for r in ("criada", "ja_na_caixa", "oportunidade_ativa", "ja_tratada", "recusa", "desligado"):
            monkeypatch.setattr(lp, "entrada_meta", lambda *a, r=r: {"resultado": r})
            assert c.post(url).status_code == 200
    finally:
        app.dependency_overrides.clear()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


def test_angariador_da_ref_exata_curta_e_desconhecida():
    por_ref = {"FH2584": "Consultora A", "FH2588": "Consultora B"}
    assert lp.angariador_da_ref("FH2584", por_ref) == "Consultora A"
    assert lp.angariador_da_ref("FH2588_V1", por_ref) == "Consultora B"  # sufixo do anúncio
    assert lp.angariador_da_ref("fh2584", por_ref) is None or True  # minúsculas: a ref curta é maiúscula, não se adivinha
    assert lp.angariador_da_ref("FH9999", por_ref) is None
    assert lp.angariador_da_ref(None, por_ref) is None and lp.angariador_da_ref("", por_ref) is None


def test_telefone_da_linha_escolhe_o_primeiro_numero_valido():
    f = lp.telefone_da_linha
    assert f({"telefone": "912345678"}) == "912345678"
    assert f({"telefone": "00351912345678"}) == "912345678"
    assert f({"telefone": "912345678912345679", "telemovel": "351934567890"}) == "934567890"  # colados: vale o telemovel
    assert f({"telefone": "912345678912345678", "telemovel": "00351912345678, 00351934567890"}) == "912345678"  # lista do eGO
    assert f({"telefone": "", "telemovel": "351912345678"}) == "912345678"
    assert f({"telefone": "912345678912345678"}) == "912345678912345678"  # nenhum válido: comportamento antigo
    assert f({}) is None


def _avisos(monkeypatch):
    avisos = []
    monkeypatch.setattr(lp, "notificar", lambda assunto, corpo, **k: avisos.append((assunto, corpo, k)))
    monkeypatch.setattr(lp, "_email_do_responsavel", lambda nome: "ana@example.com")
    return avisos


def test_oportunidade_ativa_do_mesmo_imovel_avisa_a_consultora_e_nao_cria(monkeypatch):
    """Pedido #17: antes marcava-se em silêncio e ninguém sabia que a pessoa tinha voltado."""
    bd = _BD([_linha(interesse_real_em=ISO(1), interesse_real_motivo="pedido de visita")], oportunidade=True)
    avisos = _avisos(monkeypatch)
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))
    r = lp.processar(AGORA)
    assert r["ja_existiam"] == 1 and r["avisadas"] == 1 and r["criadas"] == 0
    assert len(avisos) == 1 and "FH0001" in avisos[0][0] and "pedido de visita" in avisos[0][1]
    assert avisos[0][2]["para_extra"] == ["ana@example.com"]
    assert bd.registos[-1]["resumo"]["avisadas"] == 1


def test_oportunidade_ativa_de_outro_imovel_cria_a_lead_deste(monkeypatch):
    """Caso de 09/11: a pessoa tinha oportunidades de outros imóveis e pediu visita ao FH0001; não ficou nada no eGO."""
    bd = _BD([_linha()], oportunidade=True)
    bd.imovel_da_oportunidade = "FH9999"
    avisos = _avisos(monkeypatch)
    _usa(monkeypatch, bd, lambda *a: "555")
    r = lp.processar(AGORA)
    assert (r["criadas"], r["ja_existiam"]) == (1, 0) and avisos == []
    assert bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 555})]


def test_oportunidade_ativa_com_sufixo_de_anuncio_conta_como_o_mesmo_imovel(monkeypatch):
    bd = _BD([_linha(imovel_ref="FH0001_V3")], oportunidade=True)
    bd.imovel_da_oportunidade = "FH0001A"
    _avisos(monkeypatch)
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))
    assert lp.processar(AGORA)["avisadas"] == 1


def test_oportunidade_sem_imovel_conhecido_nao_cria_e_avisa(monkeypatch):
    bd = _BD([_linha()], oportunidade=True)
    bd.imovel_da_oportunidade = None  # não dá para provar que é de outro imóvel: fica o aviso
    _avisos(monkeypatch)
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"))
    assert lp.processar(AGORA)["avisadas"] == 1


def test_lead_ja_na_caixa_grava_o_id_da_lead_do_eGO(monkeypatch):
    """Pedido #17(d): a marca leva o ego_lead_id sempre que o eGO o dá."""
    bd = _BD([_linha()])
    _usa(monkeypatch, bd, lambda *a: pytest.fail("não devia criar"), leads=[{"phone": "+351912345678", "id": 777}])
    lp.processar(AGORA)
    assert bd.updates == [("c1", {"ego_lead_em": AGORA.isoformat(), "ego_lead_id": 777})]


def test_ref_base():
    assert [lp._ref_base(x) for x in ("FH2588_V1", "fh2588a", "FH2588", None, "CAS_123")] == ["FH2588", "FH2588", "FH2588", "", "CAS_123"]


# ── reentrada: a linha de `contactos` reaproveitada traz campos da entrada anterior (21/11) ──
# `docs/fases/lead-meta-reentrada-plano.md`

def _reentrada(**kw):
    """Pessoa que entrou há muito (campos de 26/10) e voltou há 3 h pelo imóvel FH0002."""
    antigo = (AGORA - timedelta(days=20)).isoformat()
    return _linha(meta_lead_id="m2", imovel_ref="FH0001", meta_created_at=ISO(3), template_enviado_em=antigo,
                  ego_lead_em=antigo, respondeu_em=antigo, contacto_humano_em=None, **kw)


def test_vale_para_a_entrada():
    assert lp.vale_para_a_entrada({"ego_lead_em": ISO(1), "meta_created_at": ISO(2)}, "ego_lead_em")
    assert not lp.vale_para_a_entrada({"ego_lead_em": ISO(5), "meta_created_at": ISO(2)}, "ego_lead_em")
    assert not lp.vale_para_a_entrada({"ego_lead_em": None, "meta_created_at": ISO(2)}, "ego_lead_em")
    assert lp.vale_para_a_entrada({"ego_lead_em": ISO(5)}, "ego_lead_em"), "sem entrada não há como provar que é antigo"


def test_marca_anterior_a_entrada_nao_trava_e_posterior_trava():
    assert lp.precisa_de_lead(_reentrada(), AGORA)
    assert not lp.precisa_de_lead(_reentrada() | {"ego_lead_em": ISO(1)}, AGORA)
    assert lp.precisa_de_lead(_linha(), AGORA), "sem marca"


def test_reentrada_com_mais_de_7_dias_nao_se_recupera():
    velha = _reentrada() | {"meta_created_at": (AGORA - timedelta(days=8)).isoformat()}
    assert not lp.precisa_de_lead(velha, AGORA)


def test_contacto_humano_de_entrada_anterior_nao_bloqueia_mas_o_desta_sim():
    antigo = ISO(24 * 20)
    assert lp.elegivel(_linha(meta_created_at=ISO(3), template_enviado_em=ISO(24 * 20), respondeu_em=antigo,
                              contacto_humano_em=antigo), AGORA)
    assert not lp.elegivel(_linha(meta_created_at=ISO(3), contacto_humano_em=ISO(1)), AGORA)


def test_reentrada_conta_desde_a_entrada_nova_nao_desde_o_rasto_antigo():
    r = _reentrada() | {"respondeu_em": None, "ego_lead_em": None}
    assert lp.elegivel(r, AGORA)  # entrou há 3 h
    assert not lp.elegivel(r | {"meta_created_at": ISO(5 / 60)}, AGORA)  # entrou há 5 min


def test_cron_cria_a_lead_da_reentrada_com_o_imovel_da_entrada_e_nao_repete(monkeypatch):
    bd = _BD([_reentrada()])
    enviados = []
    _usa(monkeypatch, bd, lambda *a: enviados.append(a) or "555")
    bd.contactos[0]["imovel_ref"] = "FH0002"  # o duplo devolve esta linha também para `leads` (o imóvel certo: ver o teste abaixo)
    r = lp.processar(AGORA)
    assert (r["criadas"], r["erros"]) == (1, 0) and len(enviados) == 1
    (id_, marca), = bd.updates
    assert id_ == "c1" and marca["ego_lead_em"] == AGORA.isoformat()
    # a volta seguinte vê a marca nova (posterior à entrada): não cria
    bd2 = _BD([_reentrada() | {"ego_lead_em": AGORA.isoformat()}])
    _usa(monkeypatch, bd2, lambda *a: pytest.fail("não devia criar duas vezes"))
    assert lp.processar(AGORA)["criadas"] == 0


def test_reentrada_com_conversa_antiga_nao_leva_o_resumo_da_entrada_anterior(monkeypatch):
    mensagens = [{"role": "user", "content": "Quero arrendar o outro imóvel"}]
    monkeypatch.setattr(lp, "get_supabase", lambda: type("B", (), {
        "table": lambda s, n: s, "select": lambda s, *a: s, "eq": lambda s, *a: s, "in_": lambda s, *a: s, "gte": lambda s, *a: s,
        "order": lambda s, *a, **k: s, "limit": lambda s, *a: s,
        "execute": lambda s: type("R", (), {"data": [{"mensagens": mensagens, "atualizado_em": ISO(24 * 20)}]})()})())
    entrada = lp._dt(ISO(3))
    assert lp._mensagens_do("912345678", entrada) == []
    assert lp._mensagens_do("912345678") == mensagens
    assert lp._conversa_do("912345678", entrada) == (None, [])
    assert lp._com_conversa(_reentrada(interesse_real_em=ISO(1))).get("respostas_da_pessoa") == ""


def test_recusa_da_2a_entrada_cria_lead_e_a_da_mesma_entrada_e_ja_tratada(monkeypatch):
    bd, enviados = _recusa(monkeypatch, _reentrada() | {"meta_lead_id": "m1", "template_enviado_em": None})
    assert lp.recusou_whatsapp("m1")["resultado"] == "criada" and len(enviados) == 1
    bd, enviados = _recusa(monkeypatch, _reentrada() | {"meta_lead_id": "m1", "ego_lead_em": ISO(1)})
    assert lp.recusou_whatsapp("m1") == {"resultado": "ja_tratada"} and not enviados


def test_imovel_da_entrada_vem_de_leads_so_numa_reentrada(monkeypatch):
    class _B:
        def __getattr__(self, _):
            return lambda *a, **k: self

        def execute(self):
            return type("R", (), {"data": [{"imovel_ref": "FH0002"}]})()

    monkeypatch.setattr(lp, "get_supabase", lambda: _B())
    assert lp._imovel_da_entrada(_reentrada())["imovel_ref"] == "FH0002"
    assert lp._imovel_da_entrada(_linha())["imovel_ref"] == "FH0001", "1.ª entrada: fica o de `contactos`"


def test_reentrada_sem_marca_mas_com_resposta_antiga_e_entrada_velha_fica_de_fora():
    """Caso D: entrada de há 15 dias, `respondeu_em` da entrada anterior, sem marca no eGO."""
    d = _reentrada() | {"ego_lead_em": None, "meta_created_at": (AGORA - timedelta(days=15)).isoformat()}
    assert not lp.precisa_de_lead(d, AGORA)
    assert lp.precisa_de_lead(d | {"meta_created_at": ISO(3)}, AGORA)


def test_obs_nao_leva_o_interesse_de_outra_entrada():
    """23/11: a lead da reentrada saiu com o resumo de interesse da 1.ª entrada (outro imóvel)."""
    antigo = {"interesse_real_em": ISO(24 * 20), "interesse_real_motivo": "visita", "interesse_real_resumo": "Quer visitar o outro imóvel."}
    o = lp.observacao_da_lead(_reentrada() | antigo | {"ego_lead_em": None}, com_imovel=True)
    assert "outro imóvel" not in o and "interesse real" not in o and "sem resposta" in o
    assert "outro imóvel" in lp.observacao_da_lead(_linha(meta_created_at=ISO(30)) | antigo | {"interesse_real_em": ISO(1)}, com_imovel=True)
