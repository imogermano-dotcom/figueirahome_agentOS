# Notas do eGO de 10 em 10 minutos — resumo (pedido #28)

Plano: `notas-cada-10-min-plano.md`. Estado a 18/12/2026: em produção. Só contagens, sem textos nem nomes.

## O que mudou
- As notas do eGO chegam a `public.notas` de 10 em 10 minutos, a qualquer hora e ao fim de semana (cron `sync-notas-rapido`, `POST /api/oportunidades/sync/notas?so_notas=1`). Antes: de hora a hora, das 07:07 às 19:07 UTC, e às 04:17.
- A volta curta só lê as oportunidades ativas e as suas notas e grava; não cria nem atualiza oportunidades nem atribuições (isso fica nas voltas completas e no cron das 04:17).
- A volta completa de hora a hora (`sync-notas`) mantém-se e passa a correr também `ego_notas.conciliar`.
- Grava `notas.nota_ego_id`. Não insere uma nota se o id, ou a chave (oportunidade, dia, 50 caracteres do texto), já existir. Quando uma nota da API coincide pela chave com uma linha do relatório sem id, atualiza só essa coluna (UPDATE não dispara os gatilhos de IA).
- Mantém-se 1 nota por oportunidade e por volta, por causa dos gatilhos `tgr_classify_lead` e `tgr_extract_prefs` (disparam em INSERT).

## Medido
- 40 voltas seguidas com `erros: 0`.
- Atraso entre a criação no eGO e a gravação, em 30 notas: mediana 6,9 min, máximo 24 min. As notas seguintes da mesma oportunidade esperam 1 volta cada; as notas do portal entram sem atraso.
- Adoção de ids: 14 no primeiro ciclo, 0 erros.
- `conciliar` (04:17 de 18/12): `adotadas` 0, `ausentes` 0, `editadas` 0, `adotar_erros` 0.

## Limite conhecido
A API não mostra notas editadas nem apagadas (`alterDate` igual a `createDate` em 1 487 notas, estado sempre ativo). `editadas` e `ausentes` só contam, não escrevem. `editadas` ignora o sufixo do portal, a pontuação e a linha de tipo que o eGO acrescenta (comparação por conteúdo contido); antes davam 99 e 46 falsas. Atuar só com casos reais.

## Ficheiros
`backend/app/integrations/ego_notas.py` (`conciliar`, `_norm`), `backend/app/api/oportunidades_sync.py` (`reconciliar_notas(so_notas)`, `_gravar_notas`), `crons/schedules.json`; testes em `backend/tests/test_notas_uma_por_volta.py`. Commits `b2c7fb8`, `d1a0187`, `bd515ef`.

## Por fazer
Resposta ao Miguel e nota de registo; linha no CLAUDE.md; decidir o que fazer com editadas/apagadas quando existirem casos reais.
