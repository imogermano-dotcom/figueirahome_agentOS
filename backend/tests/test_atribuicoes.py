"""Histórico de responsáveis (#26): plano puro e ordem das escritas (fecha antes de abrir)."""

from app.integrations import ego_atribuicoes as at


def _o(ref, cid, data="2026-08-18T16:34:51"):
    return {"name": ref, "assignToSecurityUserId": cid, "assignToSecurityUserAlterDate": data}


def _aberta(i, cid, desde="2026-08-18T15:34:51+00:00"):
    return {"id": i, "consultor_id": cid, "desde": desde}


def test_primeira_carga_abre_tudo_com_a_data_da_api_e_fonte_carga():
    p = at.planear([_o("VEN_1", 7), _o("VEN_2", 8)], {}, {7: "Ana"})
    assert [n["oportunidade_ref"] for n in p["abrir"]] == ["VEN_1", "VEN_2"] and not p["fechar"]
    assert {n["fonte"] for n in p["abrir"]} == {"carga"}
    assert p["abrir"][0]["consultor_nome"] == "Ana" and p["abrir"][1]["consultor_nome"] is None  # sem nome no mapa não falha
    assert p["abrir"][0]["desde"] == "2026-08-18T15:34:51+00:00"  # 16:34 de Lisboa (verão) em UTC


def test_mesmo_consultor_nao_escreve_nada():
    p = at.planear([_o("VEN_1", 7)], {"VEN_1": _aberta(1, 7)}, {})
    assert p == {"abrir": [], "fechar": [], "iguais": 1, "sem_consultor": 0}


def test_troca_fecha_a_antiga_com_a_data_nova_e_abre_outra():
    p = at.planear([_o("VEN_1", 8, "2026-11-30T16:53:27")], {"VEN_1": _aberta(5, 7)}, {})
    assert not p["abrir"] and len(p["fechar"]) == 1
    f = p["fechar"][0]
    assert f["id"] == 5 and f["ate"] == f["nova"]["desde"] == "2026-11-30T16:53:27+00:00" and f["nova"]["fonte"] == "api"


def test_ate_nunca_antes_do_desde_da_linha_que_fecha():
    p = at.planear([_o("VEN_1", 8, "2026-01-01T10:00:00")], {"VEN_1": _aberta(5, 7, "2026-06-01T10:00:00+00:00")}, {})
    assert p["fechar"][0]["ate"] == "2026-06-01T10:00:00+00:00"


def test_sem_consultor_ou_data_invalida_conta_e_ignora():
    p = at.planear([_o("VEN_1", None), _o("VEN_2", 7, None), _o("VEN_3", 7, "lixo")], {}, {})
    assert p["sem_consultor"] == 3 and not p["abrir"]


class _Q:
    def __init__(self, sb, tabela):
        self.sb, self.op, self.dados = sb, None, None

    def select(self, *a):
        self.op = "select"
        return self

    def update(self, d):
        self.op, self.dados = "update", d
        return self

    def insert(self, d):
        self.sb.eventos.append(("insert", d))
        return self

    def is_(self, *a):
        return self

    def eq(self, *a):
        self.id = a[1]
        return self

    def range(self, *a):
        return self

    def execute(self):
        if self.op == "update":
            self.sb.eventos.append(("update", self.id, self.dados))
        return type("R", (), {"data": self.sb.abertas if self.op == "select" else []})()


class _SB:
    def __init__(self, abertas):
        self.abertas, self.eventos = abertas, []

    def table(self, nome):
        assert nome == "atribuicoes"
        return _Q(self, nome)


def _corre(monkeypatch, abertas, ativas, gravar):
    sb = _SB(abertas)
    monkeypatch.setattr(at, "get_supabase", lambda: sb)
    monkeypatch.setattr(at.ego_api, "utilizadores", lambda: {})
    return at.sincronizar(ativas, gravar), sb.eventos


def test_dry_nao_escreve(monkeypatch):
    r, ev = _corre(monkeypatch, [], [_o("VEN_1", 7)], gravar=False)
    assert r["abrir"] == 1 and ev == []


def test_grava_fecha_antes_de_abrir(monkeypatch):
    abertas = [{"id": 5, "oportunidade_ref": "VEN_1", "consultor_id": 7, "desde": "2026-08-18T15:34:51+00:00"}]
    r, ev = _corre(monkeypatch, abertas, [_o("VEN_1", 8, "2026-11-30T16:53:27"), _o("VEN_2", 7)], gravar=True)
    assert [e[0] for e in ev] == ["update", "insert", "insert"]  # o fecho da VEN_1 vem antes da abertura dela
    assert (r["fechadas"], r["abertas"], r["erros"]) == (1, 2, 0)
