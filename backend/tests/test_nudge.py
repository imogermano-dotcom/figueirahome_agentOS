import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from app.agents.broker import nudge


def test_e_despedida_reconhece_marcas():
    assert nudge._e_despedida("Cuide-se, Maria. Até quando precisar! 👋")
    assert nudge._e_despedida("Boa continuação, João! 😊")
    assert nudge._e_despedida("De nada, Rogério. Muita força! 🙏")


def test_e_despedida_nao_marca_pergunta_normal():
    assert not nudge._e_despedida("Antes de lhe dar o preço, só duas perguntas rápidas:")
    assert not nudge._e_despedida("")
    assert not nudge._e_despedida(None)


class _FakeTable:
    def __init__(self, nome, estado):
        self.nome, self.estado = nome, estado

    def select(self, *a, **k):
        return self

    def eq(self, campo, valor):
        self._filtros = {**getattr(self, "_filtros", {}), campo: valor}
        return self

    def is_(self, *a, **k):
        return self

    def gte(self, *a, **k):
        return self

    def lte(self, *a, **k):
        return self

    def or_(self, *a, **k):
        return self

    def __getattr__(self, nome):  # `.not_` (propriedade do PostgREST)
        if nome == "not_":
            return self
        raise AttributeError(nome)

    def order(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def in_(self, campo, valores):
        if self.nome == "leads" and campo == "telefone":
            self._telefone_pedido = valores[0]
        if self.nome == "agente_tarefas" and campo == "conversa_id":
            self._ids = valores
        if self.nome == "agente_tarefas" and campo == "tipo":
            self._tipos = valores
        return self

    def update(self, dados):
        self.estado["updates"].append((self.nome, dados))
        return self

    def insert(self, dados):
        self.estado["inserts"].append((self.nome, dados))
        return self

    def execute(self):
        if self.nome == "agente_tarefas":
            if self.estado.get("tarefas_erro"):
                raise RuntimeError("falha simulada")
            tipos = getattr(self, "_tipos", [])
            return SimpleNamespace(data=[
                t for t in self.estado.get("tarefas", [])
                if t["conversa_id"] in getattr(self, "_ids", []) and t["tipo"] in tipos
            ])
        if self.nome == "contactos":
            if self.estado.get("contactos_erro"):
                raise RuntimeError("falha simulada")
            return SimpleNamespace(data=self.estado.get("recusaram", []))
        if self.nome == "leads":
            lead = self.estado["leads_por_participante"].get(getattr(self, "_telefone_pedido", None))
            return SimpleNamespace(data=[lead] if lead else [])
        return SimpleNamespace(data=self.estado.get("conversas", []))


class _FakeSupabase:
    def __init__(self, estado):
        self.estado = estado

    def table(self, nome):
        return _FakeTable(nome, self.estado)


def _montar(monkeypatch, conversas, leads_por_participante, tarefas=None, tarefas_erro=False, recusaram=None, contactos_erro=False):
    estado = {"conversas": conversas, "leads_por_participante": leads_por_participante, "updates": [], "inserts": [],
              "tarefas": tarefas or [], "tarefas_erro": tarefas_erro, "recusaram": recusaram or [], "contactos_erro": contactos_erro}
    monkeypatch.setattr(nudge, "get_supabase", lambda: _FakeSupabase(estado))

    # Decisão testada aqui é a de `_pode_enviar` (fecho/contacto_humano_em),
    # não a normalização de telefone — já coberta nos testes de `guards`.
    monkeypatch.setattr(nudge.guards, "normalizar_telefone", lambda t: t)
    monkeypatch.setattr(nudge.guards, "variantes_telefone", lambda n: [n])

    async def _fake_send(to, texto):
        estado.setdefault("enviados", []).append((to, texto))

    monkeypatch.setattr(nudge.meta_api, "send_text_message", _fake_send)

    async def _fake_save(conversa_id, canal, participante, mensagens, agente=None):
        estado.setdefault("gravados", []).append(conversa_id)
        return conversa_id

    monkeypatch.setattr(nudge, "save_conversation", _fake_save)
    monkeypatch.setattr(nudge, "_agora", lambda: datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc))  # dentro do horário
    return estado


def _conversa(id_, participante, ultimo_texto="Antes de lhe dar o preço, diga-me só:"):
    return {
        "id": id_, "participante": participante,
        "mensagens": [{"role": "user", "timestamp": "t", "content": "oi"},
                      {"role": "assistant", "timestamp": "t", "content": ultimo_texto}],
    }


def test_candidato_elegivel_e_enviado(monkeypatch):
    conversas = [_conversa("c1", "351900000001")]
    leads = {"351900000001": {"estado": "contactada", "contacto_humano_em": None}}
    estado = _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 1, "enviados": 1, "erros": 0}
    assert estado["enviados"] == [("351900000001", nudge.TEXTO_NUDGE)]
    assert estado["gravados"] == ["c1"]
    assert estado["updates"][0][0] == "agente_conversas"
    assert "nudge_em" in estado["updates"][0][1]


def test_sem_lead_nenhuma_ainda_recebe_nudge(monkeypatch):
    """O caso que motivou a Frente A: quem nunca chegou a ter `leads` (ex.
    fez uma proposta mas nunca deu nome/telefone) não pode ficar de fora só
    por não haver registo — é precisamente quem mais precisa do nudge."""
    conversas = [_conversa("c1", "351900000001")]
    estado = _montar(monkeypatch, conversas, {})  # nenhuma lead para este número

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 1, "enviados": 1, "erros": 0}
    assert estado["enviados"] == [("351900000001", nudge.TEXTO_NUDGE)]


def test_despedida_nao_recebe_nudge(monkeypatch):
    conversas = [_conversa("c1", "351900000001", ultimo_texto="Cuide-se, boa continuação! 👋")]
    leads = {"351900000001": {"estado": "contactada", "contacto_humano_em": None}}
    estado = _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}
    assert "enviados" not in estado


def test_lead_com_contacto_humano_nao_recebe_nudge(monkeypatch):
    conversas = [_conversa("c1", "351900000001")]
    leads = {"351900000001": {"estado": "contactada", "contacto_humano_em": "2026-09-01T00:00:00Z"}}
    _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}


def test_lead_fechada_nao_recebe_nudge(monkeypatch):
    conversas = [_conversa("c1", "351900000001")]
    leads = {"351900000001": {"estado": "engano", "contacto_humano_em": None}}
    _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}


def test_lead_pausada_nao_recebe_nudge(monkeypatch):
    """`pausa` fica fora de `ESTADOS_FECHADOS` (routing tem de a reconhecer
    quando a pessoa voltar), mas o nudge tem de a recusar na mesma — achado
    28/09, Sandra Nascimento pediu para não ser contactada por 60 dias."""
    conversas = [_conversa("c1", "351900000001")]
    leads = {"351900000001": {"estado": "pausa", "contacto_humano_em": None}}
    _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}


def test_a3_a4_sem_guarda_nao_bloqueiam_por_leads(monkeypatch):
    """Inês/Bárbara não têm `_pode_enviar_a1` associada — mesmo com uma
    lead 'fechada' registada nesse número (de um contacto totalmente
    diferente), o candidato passa; só a despedida trava."""
    conversas = [_conversa("c1", "351900000002")]
    leads = {"351900000002": {"estado": "engano", "contacto_humano_em": None}}
    estado = _montar(monkeypatch, conversas, leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A3))

    assert resumo == {"candidatos": 1, "enviados": 1, "erros": 0}
    assert estado["enviados"] == [("351900000002", nudge.TEXTO_NUDGE_A3)]


def test_enviar_todos_nudges_agrega_os_3(monkeypatch):
    conversas = [_conversa("c1", "351900000003")]
    estado = _montar(monkeypatch, conversas, {})

    resumo = asyncio.run(nudge.enviar_todos_nudges())

    assert set(resumo.keys()) == {nudge.A1, nudge.A3, nudge.A4}
    for parcial in resumo.values():
        assert set(parcial.keys()) == {"candidatos", "enviados", "erros"}


def _as(monkeypatch, *quando):
    monkeypatch.setattr(nudge, "_agora", lambda: datetime(*quando, tzinfo=timezone.utc))


def test_de_noite_nao_se_envia_nada(monkeypatch):
    """26–27/10: lembretes às 00:12 e às 04:12. Fora das 9h–20h (Lisboa) nem se consulta a base."""
    estado = _montar(monkeypatch, [_conversa("c1", "351900000003")], {})
    for hora in (0, 4, 8):  # inverno: Lisboa = UTC
        _as(monkeypatch, 2026, 11, 3, hora, 12)
        assert asyncio.run(nudge.enviar_todos_nudges()) == {"fora_do_horario": True}
    _as(monkeypatch, 2026, 11, 3, 20, 12)
    assert asyncio.run(nudge.enviar_todos_nudges()) == {"fora_do_horario": True}
    assert estado.get("enviados") is None


def test_de_dia_envia_e_o_verao_conta_a_hora_de_lisboa(monkeypatch):
    estado = _montar(monkeypatch, [_conversa("c1", "351900000003")], {})
    _as(monkeypatch, 2026, 7, 7, 7, 59)  # 08:59 em Lisboa, ainda fechado
    assert asyncio.run(nudge.enviar_todos_nudges()) == {"fora_do_horario": True}
    _as(monkeypatch, 2026, 7, 7, 8, 12)  # 09:12
    assert nudge.A1 in asyncio.run(nudge.enviar_todos_nudges())
    assert estado.get("enviados")


def test_conversa_escalada_nao_recebe_nudge_mesmo_sem_marca_de_despedida(monkeypatch):
    """Caso real 05/10: a Inês escalou a candidatura e despediu-se com "Boa
    semana! 🌟" (nenhuma marca de `_MARCAS_FECHO`) — o nudge perguntou-lhe,
    3h depois, se ainda queria avançar."""
    conversas = [_conversa("c1", "351900000004", ultimo_texto="Tudo registado! Boa semana, Ana! 🌟")]
    estado = _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "c1", "tipo": "escalar"}])

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A3))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}
    assert "enviados" not in estado


def test_a3_sem_escalada_continua_a_receber_nudge(monkeypatch):
    conversas = [_conversa("c1", "351900000004")]
    _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "outra", "tipo": "escalar"}])

    assert asyncio.run(nudge.enviar_nudges(nudge.A3))["enviados"] == 1


def test_a4_e_a1_escalados_tambem_nao_recebem(monkeypatch):
    for agente in (nudge.A1, nudge.A4):
        conversas = [_conversa("c1", "351900000005")]
        _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "c1", "tipo": "escalar"}])
        assert asyncio.run(nudge.enviar_nudges(agente))["enviados"] == 0


def test_so_a_conversa_escalada_e_poupada(monkeypatch):
    conversas = [_conversa("c1", "351900000006"), _conversa("c2", "351900000007")]
    estado = _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "c1", "tipo": "escalar"}])

    asyncio.run(nudge.enviar_nudges(nudge.A3))

    assert [p for p, _ in estado["enviados"]] == ["351900000007"]


def test_tarefa_de_outro_tipo_nao_trava_o_nudge(monkeypatch):
    conversas = [_conversa("c1", "351900000008")]
    _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "c1", "tipo": "lead_ego"}])

    assert asyncio.run(nudge.enviar_nudges(nudge.A3))["enviados"] == 1


def test_pedido_de_visita_nao_recebe_nudge(monkeypatch):
    """10/11: a pessoa pediu visita e duas horas depois ouviu «Ainda está interessado?»."""
    for agente in (nudge.A1, nudge.A3, nudge.A4):
        conversas = [_conversa("c1", "351900000010")]
        estado = _montar(monkeypatch, conversas, {}, tarefas=[{"conversa_id": "c1", "tipo": "visita"}])
        assert asyncio.run(nudge.enviar_nudges(agente))["enviados"] == 0 and "enviados" not in estado


def test_falha_a_consultar_escaladas_nao_envia_nada(monkeypatch):
    conversas = [_conversa("c1", "351900000009")]
    estado = _montar(monkeypatch, conversas, {}, tarefas_erro=True)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A3))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}
    assert "enviados" not in estado


def test_e_agradecimento_so_mensagens_curtas_de_fecho():
    for ok in ("Obrigado.", "Obrigada!", "Ok, obrigada!", "Muito obrigado 😊", "obrigado pela ajuda"):
        assert nudge._e_agradecimento(ok), ok
    for nao in ("Obrigado, mas e o preço?", "Obrigado. Pode enviar-me as fotos do imóvel para ver melhor?", "Quanto custa?", "", None):
        assert not nudge._e_agradecimento(nao), nao


def test_para_ja_e_tudo_fecha_a_conversa():
    # 07/12 (C1): «Para já é tudo, grata…» + «…se precisar de mais alguma coisa. 😊» e o nudge ainda perguntou «Ainda está interessado?»
    assert nudge._e_agradecimento("Para já é tudo, grata pelas informações")
    assert nudge._e_agradecimento("É tudo, obrigado.")
    assert not nudge._e_agradecimento("É tudo, mas e o preço?")
    assert nudge._e_despedida("De nada, Ana! Fico à disposição se precisar de mais alguma coisa. 😊")


def test_agradecimento_da_pessoa_nao_recebe_nudge(monkeypatch):
    conversa = _conversa("c1", "351900000001", ultimo_texto="De nada! Se precisar, estarei por aqui.")
    conversa["mensagens"].insert(1, {"role": "assistant", "timestamp": "t", "content": "Posso ajudar?"})
    conversa["mensagens"].insert(2, {"role": "user", "timestamp": "t", "content": "Obrigado."})
    conversa["mensagens"] = conversa["mensagens"][:3] + conversa["mensagens"][-1:]
    leads = {"351900000001": {"estado": "contactada", "contacto_humano_em": None}}
    estado = _montar(monkeypatch, [conversa], leads)

    resumo = asyncio.run(nudge.enviar_nudges(nudge.A1))

    assert resumo == {"candidatos": 0, "enviados": 0, "erros": 0}
    assert "enviados" not in estado


def test_bom_resto_de_dia_e_despedida():
    assert nudge._e_despedida("De nada, Carla! Bom resto de dia! 😊")


# ── recusa gravada em `contactos` (pedido #49) ────────────────────────────

def test_contacto_que_recusou_nao_recebe_nudge_em_nenhum_assistente(monkeypatch):
    """A Bárbara (24/10): o `encerrar_lead` não deixava nada para contactos sem linha em `leads`, e o nudge escreveu."""
    for agente in (nudge.A1, nudge.A3, nudge.A4):
        conversas = [_conversa("c1", "351900000001"), _conversa("c2", "351900000002")]
        leads = {"351900000001": {"estado": "contactada", "contacto_humano_em": None},
                 "351900000002": {"estado": "contactada", "contacto_humano_em": None}}
        estado = _montar(monkeypatch, conversas, leads, recusaram=[{"telefone": "351900000001", "telemovel": None}])
        resumo = asyncio.run(nudge.enviar_nudges(agente))
        assert resumo["enviados"] == 1 and estado["enviados"][0][0] == "351900000002", agente


def test_telemovel_tambem_conta_para_a_recusa(monkeypatch):
    conversas = [_conversa("c1", "351900000001")]
    estado = _montar(monkeypatch, conversas, {}, recusaram=[{"telefone": None, "telemovel": "351900000001"}])
    assert asyncio.run(nudge.enviar_nudges(nudge.A4))["enviados"] == 0 and "enviados" not in estado


def test_falha_a_consultar_a_recusa_nao_envia_nada(monkeypatch):
    estado = _montar(monkeypatch, [_conversa("c1", "351900000001")], {}, contactos_erro=True)
    assert asyncio.run(nudge.enviar_nudges(nudge.A3))["enviados"] == 0 and "enviados" not in estado


# ── Nudge em inglês (10/12): casos reais, anonimizados ─────────────────────────────────────────

PRE_EN = "Hello! I filled in your form and would like to know more about your business.\n\nFull name: Ana Exemplo\nEmail: ana@exemplo.test"


def test_escreve_em_ingles_casos_reais():
    assert nudge.guards.escreve_em_ingles(["Can you send me a link of a proprty?"])
    assert nudge.guards.escreve_em_ingles(["Ok I will come your office maybe 2/3 pm ok", "Hello hi send me location"])
    # só a pré-preenchida em inglês (língua do telemóvel) ou um «Hi» solto: na dúvida, português
    assert not nudge.guards.escreve_em_ingles([PRE_EN])
    assert not nudge.guards.escreve_em_ingles([PRE_EN, "Hi"])
    assert not nudge.guards.escreve_em_ingles(["Estou interessado no imóvel do Porto aceita 330?"])
    assert not nudge.guards.escreve_em_ingles(["Olá, quero saber o preço", "ok"])
    assert nudge.guards.e_mensagem_pre_preenchida(PRE_EN)
    assert nudge.guards.e_mensagem_pre_preenchida("Hello! I filled out your form")


def test_nudge_em_ingles_so_na_matilde(monkeypatch):
    conversa = _conversa("c1", "351900000001")
    conversa["mensagens"][0]["content"] = "Can you send me a link of the house please?"
    estado = _montar(monkeypatch, [conversa], {})
    asyncio.run(nudge.enviar_nudges(nudge.A1))
    assert estado["enviados"] == [("351900000001", nudge.TEXTO_NUDGE_EN)]

    estado = _montar(monkeypatch, [conversa], {})
    asyncio.run(nudge.enviar_nudges(nudge.A3))
    assert estado["enviados"] == [("351900000001", nudge.TEXTO_NUDGE_A3)]
