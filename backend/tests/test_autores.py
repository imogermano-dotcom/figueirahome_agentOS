"""Autor da nota como identidade (pedido #26/#30): iniciais e nome completo dão a mesma pessoa. Nomes inventados."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.autores import MapaDeAutores, autor_normalizado, chave, e_interacao_de_consultor, mapa_de_autores  # noqa: E402

UTILIZADORES = {1: "Ana Silva", 2: "Bruno Costa Santos", 3: "Carla Dias", 4: "Rui Pires", 5: "Ricardo Pinto", 6: "João Álvaro"}
MAPA = mapa_de_autores(UTILIZADORES)


def test_chave_sem_acentos_nem_maiusculas_nem_espacos_a_mais():
    assert chave("  João   ÁLVARO ") == "joao alvaro" and chave(None) == ""


@pytest.mark.parametrize("texto", ["Ana Silva", "ana  silva", "ANA SILVA", "AS", "as", "A.S.", "A S"])
def test_nome_completo_e_iniciais_dao_a_mesma_pessoa(texto):
    assert autor_normalizado(texto, MAPA) == "ana silva"


def test_nome_de_tres_palavras_aceita_as_tres_iniciais_ou_primeira_e_ultima():
    assert autor_normalizado("BCS", MAPA) == "bruno costa santos" and autor_normalizado("BS", MAPA) == "bruno costa santos"


def test_acentos_nao_atrapalham():
    assert autor_normalizado("Joao Alvaro", MAPA) == "joao alvaro" and autor_normalizado("JA", MAPA) == "joao alvaro"


def test_iniciais_de_duas_pessoas_ficam_por_resolver_nunca_se_adivinha():
    assert autor_normalizado("RP", MAPA) == "?rp"  # Rui Pires e Ricardo Pinto


def test_quem_saiu_do_eGO_fica_com_o_nome_que_traz_a_nota():
    assert autor_normalizado("Maria Antiga", MAPA) == "maria antiga"
    assert autor_normalizado("MX", MAPA) == "mx", "iniciais sem candidato: o próprio texto, para listar à mão"


def test_primeiro_nome_curto_de_quem_saiu_nao_vira_outra_pessoa():
    assert autor_normalizado("Rui", MAPA) == "rui" and autor_normalizado("Eva", MAPA) == "eva"


@pytest.mark.parametrize("texto", [None, "", "   "])
def test_sem_autor(texto):
    assert autor_normalizado(texto, MAPA) is None


def test_nome_para_texto_usa_o_do_eGO_com_acentos_e_quem_saiu_em_maiusculas_iniciais():
    from app.autores import nome_para_texto
    assert nome_para_texto("joao alvaro", MAPA) == "João Álvaro"
    assert nome_para_texto("maria antiga", MAPA) == "Maria Antiga"
    assert nome_para_texto("?rp", MAPA) == "?rp" and nome_para_texto(None, MAPA) == ""


def test_mapa_vazio_nao_levanta():
    assert autor_normalizado("AS", MapaDeAutores()) == "as" and mapa_de_autores({}).nomes == set()


def test_utilizador_sem_nome_nao_entra_no_mapa():
    assert mapa_de_autores({1: "", 2: "  "}).nomes == set()


# ── o que não é interação de consultor ───────────────────────────────────────────────────────────────────────────────

def test_interacao_de_um_consultor():
    assert e_interacao_de_consultor("Ana Silva", "Falei com o proprietário.", "Utilizador Api") is True


def test_sem_autor_nao_conta():
    assert e_interacao_de_consultor(None, "texto", "Utilizador Api") is False and e_interacao_de_consultor("", "x", None) is False


def test_nota_da_matilde_nao_conta():
    assert e_interacao_de_consultor("Utilizador Api", "[Matilde 28/11 15:00] A pessoa respondeu.", "Utilizador Api") is False
    assert e_interacao_de_consultor("Ana Silva", "  [Matilde 28/11 15:00] x", None) is False


def test_o_que_o_utilizador_da_api_escreve_nao_conta():
    assert e_interacao_de_consultor("utilizador  API", "Outra coisa", "Utilizador Api") is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
