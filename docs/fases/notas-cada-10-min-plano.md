# Notas do eGO em minutos, não em horas (pedido #28, etapa de 15/12)

**Implementado e em produção (16–18/12); resultado e desvios no fim. Resumo: `notas-cada-10-min-resumo.md`.** Só contagens, sem textos nem nomes.

**Passo 1 feito (16/12, sem commit):** `reconciliar_notas(so_notas)`, `ego_notas.conciliar` (adota ids, conta `editadas`/`ausentes`) e testes; 1409 passam. Desvio: a conciliação corre em cada volta completa (hora a hora), não só às 04:17 (custa ~4 s). Passos 1 a 3 feitos a 16/12.
Continua `notas-dedup-e-cadencia-plano.md` (hora a hora, entregue a 26–30/11).

## Pedido
Uma nota escrita no eGO deve estar em `public.notas` poucos minutos depois, a qualquer hora e ao fim de semana, para o portal desligar a leitura própria (`ego-notas-ler` + `ego_notas_api`). 6 perguntas do Miguel (respostas no fim).

## Medido (16/12, só leitura)
- **Volta atual** (cron `sync-notas`, 07:07–19:07 UTC, 13 por dia, mais a das 04:17): lê as 2 810 ativas (2,8 s) e as notas OP a OP (4 s). Com 1 nota por OP e por volta, o pico de 14/12 (31 por gravar) levou 2 voltas (17 + 14) — hora e meia de atraso na 2.ª nota.
- **Leitura global** (`ListNotesByPage` sem `objectIds`, `minDate`): 7 dias = 453 notas, 30 dias = 1 487, em 0,1–1,2 s. **Devolve só notas de oportunidades ativas** (453 de 453 em 7 dias): o mesmo universo da leitura OP a OP. Ganho de velocidade pequeno (4 s → 1 s); não é preciso mudar a leitura.
- **Falta gravar** (7 dias, ativas): 10 notas, todas adiadas pela regra «1 por OP e por volta». Nada perdido.
- **Editadas / apagadas:** em 1 487 notas, `alterDate` = `createDate` em todas e `fieldStatusId` = 0 em todas: **a lista não denuncia edições nem apagadas** (ou não houve nenhuma). As 8 notas da BD com id e ausentes da API (7 dias) são todas do primeiro dia da janela (efeito de `minDate`), não apagadas. `GetNote` responde 405 com o meu pedido (método/forma por descobrir).
- Os gatilhos de IA (`tgr_classify_lead`, `tgr_extract_prefs`) continuam o limite: 1 nota por OP e por volta. Com volta de 10 min, 3 notas da mesma OP entram em 30 min (hoje 3 h).

## Desenho (o mais pequeno que serve)
1. **Cron `sync-notas` de 10 em 10 min, 24 h/dia, 7 dias/semana** (`*/10 * * * *`), a chamar `POST /oportunidades/sync/notas?so_notas=1`. Com `so_notas=1`, `reconciliar_notas` salta criar/atualizar oportunidades e atribuições (já correm no passo das 04:17 e na volta de hora a hora) e faz só: ativas → notas OP a OP → `uma_por_oportunidade` → `gravar`. Cabe com folga nos 240 s.
2. **Manter** a volta completa de hora a hora das 07:07 às 19:07 (cria OPs novas, atualiza, atribuições) como cron à parte (`sync-notas-completo`), para as notas de oportunidades criadas hoje (`sem_oportunidade`) acharem a OP na volta seguinte.
3. **Adotar o id da nota do eGO** nas linhas do relatório: se uma nota da API bate pela chave `(ref, dia, texto)` com uma linha sem `nota_ego_id`, `UPDATE` só dessa coluna (UPDATE não dispara os gatilhos de IA). Assim a chave passa a ser o id, e a deteção de edição abaixo cobre também o histórico.
4. **Editadas e apagadas, em dois tempos:**
   - **Só contar**: na volta das 04:17, reler os últimos 7 dias da API e comparar com as linhas da BD que têm `nota_ego_id`: `editadas` (texto diferente) e `ausentes` (id na BD, dentro da janela, ausente da API, excluindo o dia-limite). Vai para o resumo e `agente_sync_log`; **não escreve**.
   - Decidir depois de ver casos reais (não se pode provocar um caso sem escrever no eGO): editada → `UPDATE` do texto; apagada → marcar (coluna nova por migration, corrida pelo utilizador) ou ignorar.
5. **Latência com a IA**: o atraso residual é a regra de 1 nota por OP e por volta (10 min). Aceite; o `force` do `extract-preferences` continua fora (URL/auth não estão no repo).

## O que não muda
Só INSERT/UPDATE em `notas` (nunca apaga); sem `InsertNote`/`UpdateNote`/`DeleteNote` no eGO; dedup por `nota_ego_id` e chave; arquivadas fora; o relatório e o scraper continuam.

## Riscos
- **Carga:** 144 voltas por dia, cada uma 2 leituras ao eGO (≈7 s) e 1–2 ao Supabase; a app tem auto-stop e 512 MB. Medir 1 hora antes de deixar ligado; se pesar, passar a 15 min.
- **Voltas sobrepostas** (a anterior ainda a correr): o cron deve falhar fechado se a anterior não acabou (`agente_sync_log` ou lock simples); ver antes de ligar.
- **Pico de notas de uma OP** (31 de uma vez): a fila esvazia a 1 por OP e por volta; com 10 min são 5 h para 30 notas da mesma OP, caso raro e já assim hoje.

## Prova
- Testes: `so_notas=1` não chama criar/atualizar/atribuições; adoção do id só preenche coluna vazia e só com chave igual; contagem `editadas`/`ausentes` com o dia-limite excluído; sem rede (`MockTransport`/fakes como em `test_notas_uma_por_volta.py`).
- Em produção: 6 voltas por hora, `erros: 0`, tempo por volta, `gravadas` e `adiadas`; 1 nota nova escrita por uma consultora aparece na BD em ≤10 min.

## Passos (cada um com OK próprio)
1. Código e testes, sem commit.
2. Commit, push, deploy do agentos.
3. Cron: `sync-notas-rapido` (10 min, `so_notas=1`) + `sync-notas` (hora a hora, o atual, nome mantido); deploy dos crons. **Feito.**
4. Observar uma hora; ligar o resto; responder ao Miguel.
5. Ver as contagens `editadas`/`ausentes` e decidir o passo 4 (escrever).

## Respostas para o Miguel (sem nomes, sem «>»)
1. API, não o relatório, ao lado do relatório das 03:37 (que ainda traz notas até o scraper sair). Hoje de hora a hora das 07:07 às 19:07 UTC e às 04:17; passa a de 10 em 10 min, a qualquer hora.
2. Sim, a de 10 em 10 min, noite e fim de semana incluídos.
3. OP a OP (as ativas; 4 s por volta). A leitura global devolve o mesmo universo, só de ativas, por isso não foi preciso mudar. Grava 1 nota por oportunidade e por volta, por causa dos gatilhos de IA; com 10 min, 3 notas da mesma OP entram em 30 min.
4. Sim, grava `nota_ego_id`, não insere se o id ou a chave (oportunidade, dia, texto) já existem; passa a preencher o id nas linhas do relatório que a API reconhece.
5. A lista da API não mostra edição nem apagada (`alterDate` igual à criação em 1 487 notas, estado sempre ativo). Plano: releitura diária de 7 dias a comparar por id, primeiro só a contar; atuamos quando houver casos reais.
6. Oportunidades, contactos, visitas e preferências: relatório e scraper às 03:37 UTC, mais as voltas da API de hora a hora (07:07–19:07) para oportunidades novas, atualizadas e responsáveis; propostas e apagadas às 04:17; tarefas às 05:07; imóveis de 10 em 10 min. Só as notas passam a 10 min.

## Resultado em produção (18/12)
- **Feito:** commits `b2c7fb8`, `d1a0187`, `bd515ef`; agentos v325; cron `sync-notas-rapido` (`2-52/10 * * * *`, `so_notas=1`, 24 h/dia). O cron completo manteve o nome `sync-notas` (`7 7-19 * * *`).
- **Desvios do desenho:** (a) `conciliar` corre em cada volta completa (hora a hora) e não só às 04:17 com releitura de 7 dias (custa ~4 s); (b) o cron novo chama-se `sync-notas-rapido`, não `sync-notas`; (c) `editadas` compara por texto normalizado e **contenção** (o eGO acrescenta uma linha de tipo e o portal um sufixo: não são edições), depois de duas correções (`d1a0187`, `bd515ef`); antes davam 99 e 46 falsas.
- **Medido:** 40 voltas seguidas com `erros: 0`; 43 notas inseridas. Atraso entre a criação no eGO e a gravação, em 30 notas: mediana 6,9 min, máximo 24 min (as notas seguintes da mesma OP esperam 1 volta cada, pela regra de 1 por OP e por volta); notas do portal (`InsertNote`) sem atraso. Adoção de `nota_ego_id`: 14 no 1.º ciclo, 0 erros. `conciliar` na volta das 04:17 de 18/12: `adotadas` 0, `ausentes` 0, `editadas` 0, `adotar_erros` 0.
- **Por decidir:** a lista da API não mostra edições nem apagadas (`alterDate` = `createDate`, estado sempre ativo), por isso `editadas`/`ausentes` só contam e não escrevem; atuar quando houver casos reais (passo 5).
- **Por fazer:** enviar a resposta ao Miguel, nota de registo e linha no CLAUDE.md.
