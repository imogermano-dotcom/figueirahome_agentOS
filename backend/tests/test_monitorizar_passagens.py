import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from monitorizar_encaminhamento import resumir_passagens, sem_passagem  # noqa: E402

A1, A3, A4 = "a1_vendedor", "a3_recrutamento", "a4_angariador"


def test_resume_passagens_por_rota_origem_e_retorno():
    interacoes = [
        {"conversa_id": "c1", "agente": A1, "tools_detalhe": [{"nome": "passar_para", "destino": "vender_ou_avaliar"}]},
        {"conversa_id": "c2", "agente": A1, "tools_detalhe": [{"nome": "passar_para", "origem": "codigo", "destino": "trabalhar"}]},
        {"conversa_id": "c1", "agente": A4, "tools_detalhe": [{"nome": "passar_para", "destino": "comprar_arrendar"}]},
        {"conversa_id": "c3", "agente": A1, "tools_detalhe": [{"nome": "pesquisar_imoveis"}]},
        {"conversa_id": "c4", "agente": A1, "tools_detalhe": None},
    ]
    r = resumir_passagens(interacoes)
    assert r["total"] == 3 and r["retornos"] == ["c1"]
    assert r["rotas"][(A1, "trabalhar", "codigo")] == 1 and r["rotas"][(A1, "vender_ou_avaliar", "modelo")] == 1


def test_sem_passagem_aponta_a_rota_que_a_rede_passaria():
    assert sem_passagem(A1, ["Olá", "Tenho um apartamento para vender"]) == "a1>a4"
    assert sem_passagem(A1, ["Quero trabalhar convosco"]) == "a1>a3"
    assert sem_passagem(A3, ["Afinal tenho uma casa para vender"]) == "a3>a4"
    assert sem_passagem(A4, ["Quero comprar um apartamento T2"]) == "a4>a1"
    assert sem_passagem(A4, ["Quero vender e comprar outra"]) is None, "quem vende e compra fica na Bárbara"
    assert sem_passagem(A1, ["O imóvel está à venda?"]) is None
    assert sem_passagem(A3, ["Quero trabalhar convosco"]) is None
