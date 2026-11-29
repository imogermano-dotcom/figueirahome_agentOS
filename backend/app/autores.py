"""Quem escreveu a nota: o autor de `notas.nota_autor` como identidade comparável (pedido #26/#30, regra dos 90 dias).

O relatório do eGO escreve iniciais («AS») e a API o nome completo; as duas têm de dar a mesma pessoa. O mapa vem da
`ego_api.utilizadores()` (`ListEmployees`) em cada uso, nunca se guarda: os nomes dos consultores não entram no repositório
nem em tabelas novas. Não se reescreve `nota_autor`, normaliza-se na leitura. Sem I/O."""

import re
import unicodedata
from dataclasses import dataclass, field

_PREFIXO_MATILDE = "[Matilde "


def chave(texto: str | None) -> str:
    """Sem acentos, minúsculas e espaços colapsados."""
    t = "".join(c for c in unicodedata.normalize("NFD", texto or "") if unicodedata.category(c) != "Mn")
    return " ".join(t.lower().split())


@dataclass
class MapaDeAutores:
    nomes: set[str] = field(default_factory=set)
    iniciais: dict[str, set[str]] = field(default_factory=dict)  # «as» → {nomes que começam por A e S}
    exibicao: dict[str, str] = field(default_factory=dict)  # «joao alvaro» → «João Álvaro», para os textos


def mapa_de_autores(utilizadores: dict[int, str]) -> MapaDeAutores:
    """`utilizadores` = `{id: nome}` de `ego_api.utilizadores()`. Para um nome de 3 ou mais palavras também vale
    primeira + última («Bruno Costa Santos» → «bcs» e «bs»)."""
    m = MapaDeAutores()
    for nome in utilizadores.values():
        k = chave(nome)
        if not k:
            continue
        m.nomes.add(k)
        m.exibicao[k] = " ".join(nome.split())
        palavras = k.split()
        for ini in {"".join(p[0] for p in palavras), palavras[0][0] + palavras[-1][0]}:
            m.iniciais.setdefault(ini, set()).add(k)
    return m


def autor_normalizado(texto: str | None, mapa: MapaDeAutores) -> str | None:
    """Identidade do autor: o nome normalizado de um utilizador do eGO, ou o próprio texto normalizado se não for de nenhum
    (quem já saiu do eGO deixa de vir na lista). Iniciais: resolvem para o nome se só um utilizador as tem; se vários as têm,
    devolve «?as» (por resolver, nunca se adivinha). Sem autor: `None`."""
    k = chave(texto)
    if not k:
        return None
    if k in mapa.nomes:
        return k
    letras = k.replace(".", "").replace(" ", "")
    if re.fullmatch(r"[a-z]{1,4}", letras):
        candidatos = mapa.iniciais.get(letras, set())
        if len(candidatos) == 1:
            return next(iter(candidatos))
        if len(candidatos) > 1:
            return "?" + letras
    return k


def nome_para_texto(identidade: str | None, mapa: MapaDeAutores) -> str:
    """Nome de um consultor para um texto: o do eGO (com acentos e maiúsculas); quem já saiu fica com o nome da nota em
    maiúsculas iniciais; `?as` (iniciais por resolver) fica «?as»."""
    if not identidade:
        return ""
    return mapa.exibicao.get(identidade) or (identidade if identidade.startswith("?") else identidade.title())


def e_interacao_de_consultor(autor: str | None, texto: str | None, nome_da_api: str | None) -> bool:
    """Falso para o que não é um consultor a falar com o cliente: nota sem autor, nota da Matilde (`[Matilde dd/mm …]`) e o
    que o utilizador da API escreve (`nome_da_api` = `ego_api.utilizadores()[security_user_id]`): conversas do agente não contam."""
    if not chave(autor) or (texto or "").lstrip().startswith(_PREFIXO_MATILDE):
        return False
    return not (nome_da_api and chave(autor) == chave(nome_da_api))
