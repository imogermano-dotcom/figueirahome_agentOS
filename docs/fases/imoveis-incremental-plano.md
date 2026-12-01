# Sync incremental dos imóveis, de 10 em 10 minutos (pedido #45, etapa de 19/11)

> **Plano, nada implementado (01/12/2026).** Escrito antes de código, por regra do projeto. Medições só de leitura.
> Concretiza o ponto 2 e 3 da fase 1 de `imoveis-so-api-nova-plano.md`; o resto desse plano (fase 1b e fase 2) não muda.

## Porquê

Hoje uma mudança de estado no eGO só chega à tabela `imoveis` no cron das 06:47 (leitura completa diária). O Miguel pediu (19/11) que chegue em
menos de 15 minutos: `ListRealestateByPage` com `minDateAltered` = última corrida bem-sucedida menos uma margem, a cada 10 minutos, mais uma
passagem completa como rede de segurança e o registo de cada corrida.

## O que medi a 01/12 (só leitura)

| Leitura | Linhas | Tempo |
|---|---|---|
| Completa (`todos_os_imoveis`) | 5 194 | **20,9 s** (11 pedidos de 500) |
| `minDateAltered` há 1 h / 6 h | 0 / 0 | 1,1 / 1,3 s |
| `minDateAltered` há 24 h / 72 h | 2 / 5 | 1,3 s |

Conclusões: o incremental é barato (1 pedido, ~1 s, quase sempre 0 a 5 imóveis); `totalRows` bate com as linhas; a leitura completa também cabia
de 10 em 10 min, mas é ~16× mais pesada para nada. A app `figueirahome-agentos` já acorda de 10 em 10 min por causa do cron
`leads-compra-para-ego`, por isso este cron não acrescenta custo de arranque.

## Desenho

1. **`ego_api.todos_os_imoveis(por_pagina, desde=None)`**: com `desde` acrescenta `minDateAltered` (formato `AAAA-MM-DDTHH:MM:SS`, UTC como o `lastUpdate`).
   Sem `desde` fica igual. Mesma proteção: levanta se vierem menos linhas do que o `totalRows`.
2. **Registos duplicados por referência.** `um_por_referencia` escolhe o ativo (`fieldStatusId` 0) de `lastUpdate` mais recente. Numa leitura parcial só
   vêm os registos alterados, e o certo pode não vir. Por isso, para cada referência devolvida, **relê-se essa referência inteira**
   (`ListRealestateByPage` com `reference`, já usado em `ego_api`) e só depois se escolhe. Custa 1 pedido por imóvel alterado (poucos).
3. **`sync_imoveis_incremental(origem, dry)`** em `imoveis_sync.py`:
   - `desde` = `executado_em` da última corrida **bem-sucedida** de `egorealestate_imoveis_incremental` menos **15 min**. Sem corrida anterior, ou com a última há
     mais de 24 h, faz a completa (chama `sync_imoveis_todos`), que também grava o ponto de partida.
   - Lê só as linhas de `imoveis` dessas referências (`in_`), não as 5 000.
   - **Reutiliza `planear_imoveis_todos`** e as mesmas escritas do sync diário (inserir os novos como não publicados; atualizar `disponibilidade`,
     `disponivel_na_api`, `ego_atualizado_em`, angariador só se vazio; só se a linha não mudou entretanto; `fonte='manual'` intocado; `publicado` nunca se escreve
     porque é GENERATED; nunca apaga). **Morada e GPS não** (corrigido na implementação): a heurística do GPS compara grupos de coordenadas e numa leitura parcial tomaria o centróide por pino; ficam para o sync diário. Se o `desde` falhar ou a última corrida tiver mais de 24 h, lê tudo.
4. **Endpoint** `POST /api/imoveis/sync/egorealestate/incremental` (`?dry=1`), com `require_sync_access`, como o `/todos`.
5. **Registo e aviso:** cada corrida grava `egorealestate_imoveis_incremental` em `agente_sync_log` com `{desde, lidos, atualizados, inseridos, erros, duracao_s}`
   (144 linhas pequenas por dia). Falha de cron: `notificacoes.falha_de_sync`; **a confirmar antes de ligar** que não manda um email por corrida falhada
   (144 por dia): deve agrupar como os outros avisos.
6. **Cron** `sync-imoveis-incremental` em `crons/schedules.json`, `*/10 * * * *`, `--max-time 120`, registado **`enabled: false`** até a prova.
7. **Rede de segurança:** o `/todos` diário das 06:47 mantém-se (já é a passagem completa; ninguém pediu mais do que semanal). **Travão novo nele:** se a leitura vier
   com menos de 90% dos imóveis da corrida anterior, não escreve e avisa.

## Riscos

- **Mais rápido também para o mal.** `publicado` = Disponível + preço + no site. Um imóvel que passe a Reservado ou Por validar no eGO sai do site em minutos, não
  no dia seguinte. O **ritual de publicar e despublicar** no eGO para o sync apanhar faz o imóvel passar por «Por validar» e pode tirá-lo do site durante a janela.
  Antes de ligar: medir nos 49 publicados quantas vezes o estado oscilou no último mês e falar com o Miguel.
- **Estado que o CRM discorda do eGO.** O sync só reflete o que a API nova diz; os `manual` e os da Web API (exceto estado e «no site») não se tocam.
- **Cron que nem arranca** não gera aviso (como os outros). Mitigação: ver `max(executado_em)` na verificação diária (já lista o último registo por `tipo`).
- `imoveis_ego_api` (a tabela do portal do Miguel, que ele vai apagar) foi regravada a 01/12 09:41 UTC, as 5 190 linhas de uma vez; **não foi o nosso código**.
  A prova de 15 minutos do ponto #45 não pode depender dela: passa a ser `imoveis.ego_atualizado_em` e o registo do cron.

## Passos, cada um com OK

1. Código, testes (a planear só o subconjunto; a escolha do registo ativo; o `desde`; o travão dos 90%; falha a meio não avança o ponto de partida) e `dry=1` em produção.
2. Commit, push e deploy.
3. Ligar o cron (`enabled: true`), ver 1 hora de corridas sem erros e `publicado` a 49.
4. Prova com um imóvel combinado com o Miguel: mudar o estado no eGO e ver a `imoveis` em menos de 15 minutos.
5. Registo no `CLAUDE.md` e no registo do Miguel; #45 pede a verificação dele.

Reverter: `enabled: false` no cron e reverter o commit; os estados escritos mantêm-se corretos (são os do eGO).

## Decisões por tomar

1. **Frequência:** 10 minutos (pedido) ou 15 (limite que o Miguel aceitou)? Com 1 pedido de ~1 s, 10 não custa.
2. **Ritual de publicar/despublicar:** ainda se faz? Se sim, o sync rápido pode tirar o imóvel do site enquanto se «reinicia» o estado.
