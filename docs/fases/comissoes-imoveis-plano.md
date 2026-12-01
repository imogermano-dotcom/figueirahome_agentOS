# Comissões por imóvel: scraper do relatório de imóveis do eGO CRM (pedido #41, opção B)

> **Plano, nada implementado (01/12/2026); fase 0 feita no mesmo dia (só leitura).** Escrito antes de código, por regra do projeto.
> Alternativa A (esperar que a API do eGO as exponha) não custa nada e continua válida: este plano é a ponte e desliga-se quando a API as der.

## Porquê

O Miguel pediu (14/10) as % de comissão de cada imóvel na tabela `imoveis` (`comissao_agencia`, `comissao_agencia_valor`, `comissao_angariador`,
`comissao_vendedor`, `comissao_origem`): o portal calcula a comissão de cada negócio com elas (comissão gerada = valor da escritura × % da agência;
angariador e vendedor recebem a sua % sobre essa comissão). Imóveis novos ou alterados no eGO só ficam certos quando alguém lê estas colunas.

### O que medi a 01/12 (só leitura)

- **A API do eGO não as dá.** Na listagem de 5 194 imóveis as 21 chaves de comissão (`commissionSale/Rental…`, `…AgencyPercentage`, `…BrokerPercentage`,
  `…SalesmanPercentage`, valores fixos, processadas) vêm todas vazias; na ficha individual (`GetRealestate`) também, mesmo para um imóvel com comissão manual
  conhecida (FH2483_D, 3% de agência). A Janela Digital disse a 23/10 que ainda não as implementou.
- **Na BD** (5 208 imóveis): `comissao_origem = 'manual'` em 68 (as gravadas à mão a 14/10: 50 Vendidos, 11 Retirados, 4 Reservados, 1 Disponível,
  1 Prospecção, 1 Por validar); 112 com o valor omisso do eGO (111 × 5/20/20 e 1 × 5) e `comissao_origem` vazia; o resto sem comissão.
- **Imóveis com negócio** (os que o portal usa nos cálculos): Vendido 650, Disponível 58, Reservado 52, Arrendado 44 = **804**, abaixo das ~1 000 linhas a partir das
  quais o eGO manda o relatório por email. Os outros 4 400 (Prospecção 3 199, Retirado 848, Por validar 357) não geram comissão.

## O que já existe

- **O relatório gravado `jmarques_imoveis` no módulo Imóveis do CRM** e um script local de julho que o descarrega (`backend/scripts/export_relatorio_imoveis.py`,
  escreve em `teste_imoveis`, nunca em `imoveis`). Já mapeia as colunas de comissão: «Comissão da agência (Venda/Arrendamento)», «Comissões dos angariadores
  (…)», «Comissões dos vendedores (…)» (`_COMISSAO_PARES`, `_format_comissao`: o eGO devolve `5,000000 %`, seis casas). **Falta confirmar** que o relatório
  gravado hoje ainda tem estas colunas e o valor fixo em € (colunas 41 a 46 do export do Miguel).
- **A máquina do scraper** (`figueirahome-scraper`, Playwright, login com escolha de escritório, descarga pela URL do ficheiro no corpo de
  `POST /egocore/report/export`, fatiamento até ~900 linhas): `oportunidades_completo.py` e `tarefas.py`. Cron do scraper no `schedules.json`.
- **Colunas e regra** já definidas pelo Miguel: `comissao_origem = 'manual'` quando o consultor escreveu o valor; vazia quando é a omissão 5/20/20 do eGO, que
  aparece com seis casas decimais.

## Fase 0 (feita a 01/12, só leitura: o relatório descarregado para fora do repo, nada escrito na BD)

- **O relatório `jmarques_imoveis` existe e serve.** Traz os 6 cabeçalhos: «Comissão da agência (Venda/Arrendamento)», «Comissões dos angariadores (…)», «Comissões dos
  vendedores (…)». Não traz uma coluna só de valor fixo: o valor em € vem no mesmo campo («5000,00 €»).
- **O sinal da origem existe.** A omissão do eGO vem com **6 casas** («5,000000 %»); um valor escrito à mão com **2** («5,00 %», «3,00 %») ou em € («5000,00 €»).
  Contra a BD, nos 751 imóveis lidos:

  | No relatório | Na BD | Imóveis |
  |---|---|---|
  | Manual (2 casas ou €) | `comissao_origem` = manual (as de 14/10) | 51 |
  | Manual | origem vazia (alterados no eGO depois de 14/10) | 2 |
  | Omissão (6 casas) | origem vazia | 662 |
  | Sem comissão no eGO | origem vazia | 36 |

  No campo da agência (venda): 617 imóveis com a BD vazia e valor no eGO (a preencher), 73 já iguais, 1 que difere (o eGO manda).
- **Linhas repetidas, valores não:** o relatório devolve 1 linha por imóvel e por nota (1 534 linhas para 751 referências); nenhuma referência tem linhas com comissões diferentes.
  Funde-se por referência.
- **Volume:** Disponível 57 referências, Arrendado 44, Vendido 650 = **751**, cada estado numa descarga direta (Vendido, a maior, 903 linhas, abaixo do limite do email).
- **Problema 1: não há filtro «Reservado».** A barra lateral só tem Disponível, Vendido, Arrendado, Em Prospecção, Retirado e Por validar (83 filtros, nenhum de reserva). Os 52 Reservados da BD
  ficam de fora. A comissão só se calcula com o negócio ganho e nessa altura o imóvel já é Vendido ou Arrendado e entra na lista: proposta, aceitar.
- **Problema 2: arrendamento.** Nos Arrendados a comissão que conta é a de arrendamento (agência «100,000000 %», angariador e vendedor 20%) e a de venda traz a omissão 5/20/20.
  A `imoveis` só tem 1 coluna por pessoa: a regra antiga («venda, e se vazio arrendamento») gravaria 5% num imóvel arrendado em vez de 100%.

## Desenho

1. **`scraper/imoveis_comissoes.py`** (novo, ao jeito de `tarefas.py`): login → módulo Imóveis → filtro de estado (Disponível, Reservado, Vendido,
   Arrendado, uma passagem por estado ou um só filtro múltiplo) → relatório `jmarques_imoveis` → URL do ficheiro → `openpyxl` → mapear. Uma passagem por estado
   mantém cada fatia bem abaixo de 900 linhas (Vendido 650); se algum estado a passar, fatia por data de criação como o `tarefas.fatiar`.
2. **Mapeamento por referência** (nunca por id): `imovel_ref` ← «Referência». Percentagem: `5,000000 %` → 5.0; valor fixo em €: `comissao_agencia_valor`.
   Venda e arrendamento: a `imoveis` só tem 1 coluna de cada (decisão antiga: preferir Venda, cair em Arrendamento se vazio); mantém-se.
3. **`comissao_origem` (regra confirmada na fase 0):** pelas casas decimais do campo. 6 casas = omissão do eGO (`comissao_origem` vazia); 2 casas ou valor em € = escrito à mão
   (`'manual'`). Se o relatório trouxer um formato desconhecido, não se grava nada nesse imóvel e fica no relatório de erros do dry-run.
   **Venda ou arrendamento pelo estado do imóvel** (proposta, a confirmar com o Miguel): Arrendado grava as colunas de arrendamento; Disponível e Vendido gravam as de venda.
   Alternativa: colunas novas de arrendamento em `imoveis` (migration, corrida por ti) e gravar as duas.
4. **Escrita só em `imoveis`, só nestas colunas, só em linhas que existem** (UPDATE por `imovel_ref`; nunca INSERT, nunca apaga, nunca toca noutro campo): não
   escreve `null` por cima de valor existente; as 68 manuais não se alteram sem o valor do eGO ser diferente (nesse caso o eGO manda, e fica no relatório do dry-run).
   `fonte='manual'` (4 000 linhas, cargas antigas) **também** recebe comissões: o pedido diz «para TODOS os imóveis» e só escrevemos estas colunas.
5. **Endpoint do scraper** `POST /run/imoveis-comissoes` (`X-Scraper-Secret`, `?dry=1` por omissão), como os outros; **dry-run** devolve o que escreveria
   (a atualizar, novas, valores que diferem das 68 manuais) sem tocar na BD.
6. **Cron** `sync-comissoes` em `crons/schedules.json`, diário de madrugada (depois do sync das tarefas, p. ex. 05:37 UTC), `enabled: false` até à prova.
   As comissões mudam raramente: diário chega. Aviso de falha como os outros syncs (`notificacoes.falha_de_sync`, `egorealestate_comissoes`); registo em
   `agente_sync_log` (`egorealestate_comissoes`: lidos por estado, atualizados, diferem, erros).
7. **Quando a API as der** (`commissionSaleAgencyPercentage` etc. preenchidas): o `ImoveisSync` passa a lê-las e este scraper desliga-se (`enabled:false`,
   e o código fica até ao fim).

## Riscos

- **O relatório mudou** (colunas renomeadas ou removidas desde julho): o scraper compara os cabeçalhos com os esperados e **falha em vez de gravar** (como o `tarefas.py`).
- **Memória do scraper** (VM pequena, Playwright): uma passagem por estado, não o relatório inteiro, e o scraper pára-se sozinho depois (já é assim).
- **Origem por palpite:** se a regra de seis casas não tiver sinal, não se grava `comissao_origem` novo (fica o que existe) até o Miguel decidir.
- **A API muda a meio:** se as chaves passarem a vir preenchidas, a fonte nova ganha; comparar as duas antes de desligar o scraper.

## Passos, cada um com OK

1. **Fase 0: feita a 01/12** (ver acima).
2. **Perguntas ao Miguel** (a levar já): escopo sem os Reservados; arrendamento pelo estado ou colunas novas; a regra das casas decimais (ver «Decisões por tomar»).
3. Código, testes (mapeamento de `5,000000 %` e valor fixo, venda sobre arrendamento, cabeçalhos em falta falham, nunca escreve null por cima, nunca INSERT) e dry-run no scraper.
4. Commit, push e deploy do scraper. Primeira passagem real com OK, comparar com as 68 manuais.
5. Ligar o cron; registo no `CLAUDE.md` e no registo do Miguel; #41 pede a verificação dele (o «Como verificar» dele: mudar a % de um imóvel de teste no eGO e ver no sync seguinte).

Reverter: `enabled:false` no cron e reverter o commit; as colunas escritas mantêm-se (são as do eGO), e as 68 manuais têm cópia na migração de 14/10.

## Decisões (01/12, resposta do utilizador às 3 perguntas)

1. **Escopo:** Disponível, Vendido e Arrendado (751). Os 52 Reservados ficam de fora por agora (o CRM não os filtra); entram quando passam a Vendido ou Arrendado.
2. **Arrendamento:** pelo estado do imóvel, sem migration (Arrendado grava as colunas de arrendamento; os outros as de venda).
3. **Origem:** confirmado: 6 casas = omissão do eGO (`comissao_origem` vazia); 2 casas ou € = escrito à mão (`'manual'`).

## Estado (01/12)

Feito e em produção: módulo `scraper/comissoes.py` (`d73489b`), endpoint do scraper `/run/imoveis-comissoes`, endpoint do backend `/api/imoveis/sync/comissoes` (`3246960`, dry por omissão), cron `sync-comissoes`
**desligado** (05:47 UTC). `dry` em produção pelo backend: 751 referências, 639 a atualizar, 2 manuais novos, 1 que difere, 0 erros, ~91 s. **Falta:** a primeira passagem real (`?dry=0`, com OK), ligar o cron e a verificação do Miguel.
