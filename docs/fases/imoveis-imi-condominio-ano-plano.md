# IMI, condomínio e ano do prédio nos imóveis (pedido #52)

> **Plano, nada implementado (01/12/2026).** Escrito antes de código, por regra do projeto. Medições só de leitura. A etapa 2 do pedido (GPS e morada) já está feita, na fase 1b de `imoveis-so-api-nova-plano.md`.

## Porquê

O Miguel pediu (29/10) que a tabela `imoveis` passe a ter o IMI, o valor do condomínio (com a periodicidade) e o ano do prédio, e que se atualizem a partir da API nova. Hoje nenhum código os escreve: o que existe (ano 237, condomínio 158, periodicidade 3, IMI 176 em 5 208) vem de cargas antigas, de `fonte='manual'` e da Web API.

## O que medi a 01/12 (só leitura)

Os 3 campos estão na API nova. Confirmado com a ficha de um imóvel (FH2585: IMI 250 €, condomínio 25 € mensal, ano 1997), que bate com a BD e com a API.

| Campo | Onde na API nova | Imóveis com valor | Novos face à BD | Diferem da BD |
|---|---|---|---|---|
| IMI | `imi` | 178 | 2 | 0 |
| Condomínio (valor) | `condominiumPrice` | 160 | 2 | 0 |
| Periodicidade | `condominiumPeriodicity` | 5 (código 1 em 4, código 3 em 1) | por medir | — |
| Ano de construção | `features[]` com `featureId` 335, valor em data (`1997-11-07 12:00:00`) | 172 | 11 | 0 |

- **O ano vem como data.** Lê-se só o ano (4 primeiros dígitos). A feature 334 também é uma data (início de construção) e não serve. Chegou a parecer que a API não tinha o ano porque o valor não é o ano sozinho.
- **Periodicidade:** código 1 = mensal (confirmado com a ficha). **O código 3 não está decifrado** (1 imóvel). A BD tem 155 imóveis com condomínio e sem periodicidade, e a API só a dá a 5: para os outros não há dado.
- **O que não vem na API e fica como está:** 76 imóveis têm ano na BD sem a feature 335 (cargas antigas); 204 dos 237 anos da BD são `fonte='manual'`.
- **Relatório do CRM** (`jmarques_imoveis`): tem «Ano de construção» em 75 dos 751 imóveis, 71 já iguais, 4 novos. Não traz IMI nem condomínio. Não acrescenta nada à API.
- **A Web API antiga** tem `Year` mas só dos publicados (~49), por isso também não acrescenta.

**Expectativa:** os números sobem pouco (ano +11, IMI +2, condomínio +2). A causa é o eGO ter poucos preenchidos, não a leitura. A passagem serve sobretudo para os valores que a equipa passar a preencher chegarem sozinhos.

## Desenho

1. **Colunas:** `ano_construcao`, `condominio_valor`, `condominio_periodicidade`, `imi_valor`. Já existem; **sem migration**. Periodicidade: a coluna guarda o código do eGO (hoje 1 nos 3 que existem); só se grava o 1 (mensal) até o Miguel decifrar o 3.
2. **Código** em `imoveis_sync.py`, ao jeito da passagem da morada e do GPS (`_CAMPOS_MORADA`): lista `coluna ↔ extrator`, plano puro e testável, **só preenche campos vazios** (nunca apaga nem substitui um valor existente; o valor da BD ganha), UPDATE linha a linha só nas colunas do plano. Extratores: `imi` e `condominiumPrice` como número, só se > 0; ano: `featureId` 335, ano entre 1800 e o ano atual; periodicidade: só o código 1.
3. **Quando corre:** na leitura completa diária (06:47, já lê os 5 194) e no incremental (10 em 10 min), que lê as fichas alteradas e preenche estes 4 campos nelas; assim um valor preenchido hoje chega em minutos. Registo em `agente_sync_log`: contagem de campos preenchidos por coluna.
4. **Primeira passagem para os imóveis existentes:** `POST /api/imoveis/sync/ficha-extra` (`dry=1` por omissão, escrever = `?dry=0`), como a da morada e GPS; faz-se uma vez, com OK, e o diário passa a manter.
5. **`fonte='manual'`:** o pedido diz para não escrever nestes imóveis, mas na morada e GPS (decisão de 21/11) escrevemos nos campos **vazios** também deles, e aqui 204 dos 237 anos são `manual`. **Proposta:** escrever só campos vazios também nos `manual` (nunca alterar um valor já gravado). Decisão do Miguel.

## Testes (antes de código)

Extrator do ano (data em texto, data inválida, fora do intervalo, sem feature 335), de IMI e condomínio (0 e `None` não contam), periodicidade (1 sim, 3 e outros não), plano que não substitui valor existente, que preenche vazio e que não escreve nada quando já está igual, e que o `manual` só recebe campos vazios.

## Riscos

- **Dado errado no eGO** (ex. IMI com um zero a mais) passa à BD. Como só preenche vazios e o valor da BD ganha, um valor mau corrige-se uma vez, à mão, e não volta a ser escrito.
- **Periodicidade em falta:** condomínio com valor e sem periodicidade continua a existir (155). Quem lê o valor tem de saber isto.
- **O código 3 da periodicidade** pode ser outro período. Por isso não se grava até haver resposta.

## Passos, cada um com OK

1. **Perguntas ao Miguel** (nota em `registo-do-miguel-atualizacoes-2026-11-28.md`): o que é o código 3 da periodicidade; se se escreve nos `manual` só nos campos vazios; se a equipa passa a preencher IMI, condomínio e ano no eGO.
2. Código e testes, `dry=1` em produção (contagens por coluna).
3. Commit, push e deploy.
4. Primeira passagem real (`?dry=0`) com OK; o diário e o incremental passam a manter.
5. Registo no `CLAUDE.md` e no registo do Miguel; #52 pede a verificação dele.

Reverter: não escreve em colunas novas nem apaga nada; retirar o passo do diário e do incremental e reverter o commit. Os valores gravados são os do eGO.
