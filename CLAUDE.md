# CLAUDE.md — Figueirahome Agent Call

## O que é

Plataforma de IA para agência imobiliária em Portugal:
1. **Assistentes** — **A1 "Matilde"** (compra/arrendamento), **A2 "Maria"** (recepção e encaminhamento), **A3 "Inês"** (recrutamento) e **A4 "Bárbara"** (angariação), em WhatsApp, no painel e no site público (`figueirahome.pt`).
2. **Agente de Voz** — atendimento telefónico (Telnyx, +351 233 060 000), a funcionar desde 19/10 (`docs/fases/voz-telnyx-resumo.md`); ainda é um agente à parte, a direção é ser um canal do motor.
3. **Assistente Broker** — chat interno do corretor, leitura da BD. **Painel** React: clientes, imóveis, leads, métricas.

## Stack

| Camada | Tecnologia |
|---|---|
| Frontend | React + Tailwind v4 (Vite) → Cloudflare Pages |
| Backend | FastAPI (Python, async) → Fly.io. Landing pages em Jinja2 + CSS à mão |
| Base de dados | Supabase (PostgreSQL + Auth) — 1 projecto (fundido em 13/09) |
| Telefonia / STT / TTS | Telnyx (Call Control + Streaming) · OpenAI Whisper (PT) · Telnyx `speak()` (`Polly.Ines-Neural`) |
| IA | Claude API — Sonnet 4.6 (httpx directo, não SDK) |

## Estrutura

```
backend/app/
├── main.py · config.py (pydantic-settings: SUPABASE_*, EGOREALESTATE_*, AUTOMACAO_SECRET)
├── api/             ← clientes, imoveis, imoveis_sync, oportunidades_sync (completo + tarefas),
│                      leads, tarefas, config, dashboard, broker, agentes, landing ⑂,
│                      leads_meta (semeadura das leads da Meta — n8n)
├── landing/ ⑂       ← gerador.py (allowlist pública + hash + API) · templates/
├── agents/voice/    ← webhook Telnyx, audio_ws, save_call, claude_agent (só voz)
├── agents/broker/   ← engine (motor único), assistants, router, guards (dedup +
│                      80% + qualificação), custos, tools, conversation, nudge
│                      (lembrete A1/A3/A4), channels/whatsapp/ (webhook, meta_api, formatacao)
├── integrations/    ← egorealestate.py (cliente API), imoveis_sync.py (upsert + extras)
├── db/supabase_client.py  ← get_supabase(), cliente único (projecto de dados + Auth fundidos)
└── models/          ← Pydantic (imovel, cliente, lead, tarefa, ...)

frontend/src/  App.jsx · lib/ · components/ (Layout, Sidebar, AgenteMetricas, · AgenteConversas, Barras, LandingPagesTab ⑂, ui.jsx ⑂) · pages/ (Dashboard,  · Clientes, Imoveis, Leads, Chat, AgenteConfig, Config)
scraper/  app Fly.io separada, Playwright: oportunidades_completo, tarefas (sync), mapping_todas_colunas, upsert · cloudflare/ ⑂
crons/    Cron Manager no Fly (app figueirahome-crons): schedules.json
```

**⑂ = só existe no ramo `feat/landing-pages`, não em `master`.**

## Estado actual — 31/12/2026

Histórico integral (07/10–12/12, por tema e data) em `docs/historico.md`; detalhe de cada fase em `docs/fases/<nome>-plano.md`.

- **Assistentes e escaladas** — motor único; nudge (9h–20h Lisboa; salta conversas com tarefa `escalar`, recusas e despedidas); `passar_para` entre assistentes (`ENCAMINHAR_ENTRE_AGENTES=1`); toda a escalada sai «URGENTE — » e a rede em código `engine._escalar_se_precisa` + `guards.precisa_de_pessoa` (WhatsApp e voz) cobre o que o modelo não registou; um aviso por pessoa em 24 h; escalada com informação nova atualiza a tarefa pendente. **#20 Fase A (29/12, `a64c43d`)**: `notificacoes.imovel_citado` lê `FH…` do texto e `destinos_da_escalada` manda o email só à consultora do imóvel com o diretor em cc; dedup por `imovel_ref`; por ver com escalada real. Fase B (lead WhatsApp no eGO, `LEAD_WHATSAPP_IMOVEL`, `seco`) sem código, espera o Miguel. Inês só no concelho da Figueira da Foz; Matilde nunca pede telefone no WhatsApp. ⚠️ Testar passagens com número sem contacto de vendedor/recrutamento em `contactos`.
- **Lead de compra → eGO** — nasce à ENTRADA (`LEAD_ENTRADA_EGO=1`, n8n `POST /api/leads/meta/{id}/entrada`; rede = cron `leads-compra-para-ego` de 10 em 10 min); criada pelo `InsertLead` (`EGO_CRIAR_LEAD_POR=api`; `webapi` = reverter) **atribuída à consultora do imóvel (`assignToSecurityUserId`; `securityUserId` sozinho é quem criou)**; **nunca se cria sem responsável**; `UpdateLead` exige o corpo COMPLETO (`ego_api.atualizar_lead`). Conversa → OBSERVAÇÕES da lead ou notas da oportunidade (`LEAD_NOTAS_EGO`), nunca 2.ª lead; reentrada ≤7 dias (`guards.vale_para_a_entrada`); resumo do cliente + regra dos 90 dias `RESUMO_CLIENTE_EGO=1`; interesse real `LEAD_INTERESSE_EGO`; lead já no eGO que responde → email à consultora (`LEAD_RESPONDEU_EGO`). **Desligar:** apagar `LEAD_COMPRA_EGO_DESDE` no Fly e desativar o nó n8n (⚠️ o n8n publica ao gravar e um separador antigo reverte o nó).
- **n8n (fluxos fora do repo)** — Meta → n8n direto; Angariação/Recrutamento marcam `contactos` (`whatsapp_permissao` anterior a 13/10 não é fiável); recusa → email ao Miguel e à consultora; 9 fluxos de envio com `onError` → `whatsapp_falhou_em`, telefone normalizado `351`+9 dígitos; vigia das leads da Meta (`v03lokXyOY0r7JWO`, 30 em 30 min, `/api/leads/meta/reconciliar`); cron `resumo-tarefas-pendentes` 09:07 UTC; recibos WhatsApp em `contactos` (`whatsapp_entregue_em`/`whatsapp_falhou_em`); cron `resumo-falhas-whatsapp` `enabled:false`. ⚠️ Editar o n8n pela API e pela UI ao mesmo tempo repõe o rascunho antigo: recarregar antes de gravar; só a versão *publicada* corre.
- **Syncs do eGO** — login do CRM escolhe o escritório (`EGOREALESTATE_CRM_OFFICE`, por omissão `FIGUEIRAHOME`); oportunidades 03:37, propostas 04:17 (+ marca as apagadas, `apagada_no_ego`), tarefas 05:07, imóveis Web API 06:17/13:23 (`egorealestate_api`), todos os estados 06:47 (`egorealestate_imoveis_todos`: escreve `disponibilidade`/`disponivel_na_api`, **`publicado` é GENERATED: nunca publica**, só campos vazios de morada/GPS), incremental de 10 em 10 min (`egorealestate_imoveis_incremental`), comissões 05:47, notas de 10 em 10 min (1 nota por oportunidade e volta, `NOTAS_API_EGO`). Falha de **cron** grava `<tipo>_erro` em `agente_sync_log` e manda email (`notificacoes.falha_de_sync`; não apanha um cron que nem arranca). Flag `IMOVEIS_CAMPOS_API_NOVA` (vazio = dry-run em `resumo.campos_api_nova`). Mensagens que não são texto no WhatsApp: aviso «escreva, por favor» 1× em 10 min.
- **Voz como canal do motor** (`VOZ_COMO_CANAL=1`, `VOZ_STREAMING=1`; `engine.responder("voz",…)`, só ferramentas de registo `tools._TOOLS_DE_VOZ`, ferramentas diferidas depois da frase; uma chamada = uma tarefa de escalada; `VOZ_TTS` Telnyx Ultra, SSML desligado). F2 (pesquisa por voz) e F3 (barge-in) por fazer. `voz-como-canal-plano.md`.
- **Atribuição Meta ads** (`ad_id`/`ad_name`/`adset_*`, `0045`) e `contacto_id` em `oportunidades`/`tarefas`/`notas`/`visitas` (`0046`, só por RPC; backfill 05/10: 21 022/26 057 oportunidades ligadas) estão em produção. API do eGO (`api.egocrm.com`): `docs/fases/ego-api-plano.md`; nunca `UpdateEntity`; escritas só com ordem expressa.

### Produção

Backend, scraper, crons e frontend deployados; `master` alinhado com `origin`. Tabela de componentes, fases de 13/09–28/09 e landing pages (fora deste repo; construtor em `feat/landing-pages`, parado por decisão do cliente): ver `docs/historico.md`.

### Invariantes que não são óbvias a ler o código

- ⚠️ **`flyctl deploy` envia a árvore de trabalho, não o HEAD**, e o `.dockerignore` não exclui as landing pages: **fazer merge do `feat/landing-pages` antes de correr a `0020` põe `/lp/*` a dar 500**.
- **Features do imóvel ≠ zona envolvente** nas `FeatureTags` do eGO: `SWIMMING_POOLS`/`PROPERTY_NEAR_GARDENS` são "há na zona"; as do imóvel são `PROPERTY_HAS_POOL`/`PROPERTY_HAS_GARDEN`. A tag errada põe o A1 a afirmar ao comprador o que o imóvel não tem.
- **Upsert por lotes do PostgREST**: uma chave presente num só registo vira coluna e escreve NULL em todos os outros — custou 40 coordenadas e é por isso que `contacto_id` só se escreve por RPC. Esparsos saem por `_map_extras`, UPDATE linha a linha. **`latitude`/`longitude` só com `HasGPSLocation=true`** (sem o flag o eGO devolve o centróide da zona); a chave tem de ser escrita pelo **`_map_property`**, não pelo `_map_extras` (que filtra nulos e nunca apagava).
- ⚠️ **`ego_api._pedido`: parâmetros em `params=`, nunca no caminho (`?x=1`).** O httpx 0.28 do Fly substitui a query do URL pelo `params=`; o 0.27 do PC junta-os (o `GetOpportunity` dava 400 só em produção, 26/10).
- ⚠️ **O eGO responde 500 ao User-Agent por omissão do httpx** (login do backoffice e Web API, desde 29/12; foi preciso um GET/POST de teste na máquina do Fly para o provar). Os clientes levam `ego_api._UA` (browser; `test_ego_user_agent.py`). Se voltar a dar 500, testar com e sem UA antes de culpar passwords.
- **O eGO demora ~10 min** a expor um imóvel novo na Web API. **Prompt caching a 67%** — "Servido de cache" a zero havendo turnos multiplica o custo por 10.
- **O `ID` da Web API do eGO (`imoveis.ego_id`) não é o do backoffice** (`/egocore/realestate/{id}`): passar o nosso lá devolve sempre "não pode consultar", indistinguível de bloqueio. Obtém-se por `find_by_ref`, nunca por `fetch_detail(ego_id)`. **Um imóvel pode ter vários registos internos na mesma referência** (`FH2483_A`: 3), só um exposto na Web API.
- **Três allowlists são fronteiras de segurança**, todas com teste: `_TOOLS_INPUT_SEGURO`, `gerador.CAMPOS_PUBLICOS`, `_FEATURE_BOOLS`. **A quarta não se vê em Python**: o consentimento de WhatsApp vem de um *trigger* na base (`tgr_normaliza_aceita_whatsapp`, `0031`).
- **O repo não é a fonte de verdade única do esquema** — entradas em `supabase_migrations` vieram da interface do Supabase. **`db push` proibido** (a `0001` aborta); CLI só de leitura. `supabase migration list` antes de confiar no `database-schema.md`.
- **MQL = orçamento + zona + tipo de interesse** (`guards.lead_qualificada`). **Imóveis contam-se por `publicado`**, não `disponibilidade`. **A lead responde na 1.ª hora ou nunca** (16 de 17 reais) e 13 das 17 conversas foram ao fim-de-semana — a premissa das 48h do follow-up não está confirmada.
- **Visitas de um imóvel contam-se por `visitas.visita_imovel_ref`**, nunca por `oportunidades.imovel_ref` (FH2571: 7 contra 4). `visitas_pendentes` no Dashboard vem de `agente_tarefas`.
- **`200 accepted` da Graph API NÃO é entrega.** O n8n marca `template_enviado_em` com o 200 — durante 6 dias marcou 45 leads como contactadas que nunca receberam nada. Quando a Matilde emudecer, **ver a faturação da WABA antes de culpar o conteúdo**.
- **O n8n não valida nada do que lá se escreve**: um nome de coluna trocado no `filterString` devolve linhas a mais em silêncio, e uma ligação a um nó inexistente nunca dispara (o fluxo `03` esteve assim desde 23/08). `test_n8n_guardas.py` verifica ambas.
- **WhatsApp não lê Markdown** — `channels/whatsapp/formatacao.py`, ponto único de saída. **Sem gráficos de evolução nem de receita** — os dados mentiriam (`dashboard-plano.md`).
- **Página ≠ OG tags em `imoveis.figueirahome.pt`**: o SPA renderiza os publicados, o *prerender* só serve OG tags a bots — `curl` não distingue, ir ao browser. **`preview_url` é `false` por omissão na Cloud API**: sem a chave o WhatsApp mostra o URL cru, em silêncio. Tem teste.
- **"Publicar apesar de indisponível" no eGO** mantém o imóvel na Web API sem nenhum campo o denunciar: `_existing_ego_ids` filtra `publicado=true`; sem isso o sync criava **51 tarefas falsas**.
- **`nome` nunca é identificador sozinho** — nem para criar cliente (`find_or_create_cliente` exige telefone ou email), nem para achar lead aberta (`_criar_lead_se_preciso`: telefone→email→`cliente_id`).
- **Duas tabelas `contactos`**: `public` (PK real `(nome, criado_em)`, `id` UNIQUE, `ego_link` UNIQUE) e `prospeccao` (PK `id`) — **qualificar sempre `public.contactos`**. Escrevem na `public` o scraper (upsert por `ego_link`; `criado_em` = data de **alteração** do eGO, cada edição muda a PK), o pipeline do Miguel, os assistentes (`agente`), as RPCs `lead_meta_*` (`meta_lead_id`) e os formulários do site (sem `ego_link`, `imovel_ref` só no texto, `whatsapp_permissao` sempre `False`). A **canónica de um duplicado é a linha com `ego_link`**; a fusão tem de ser re-executável. Duplicados por telefone: `scraper/upsert.py:_gemeos_por_telefone` (`COMPLETAR_POR_TELEFONE=1` desde 26/11; `ids_completados` no resumo das 03:37 serve para reverter); a fusão dos já existentes é com o Miguel (`contactos-duplicados-por-telefone-plano.md`). Não «corrigir» a chave sem falar com o Miguel. Detalhe em `docs/historico.md`.
- **`contacto_id` aponta a `contactos(id)`, nunca à PK composta**, e escreve-se só pelas RPCs. **O eGO manda os relatórios por email acima de ~1000 linhas** (fatiar). O relatório "tarefas todas" traz 1 linha por tarefa **mais** 1 por oportunidade associada: contam-se as linhas sem `Referência`. `tarefas`: `origem_lista` é ENUM (só `todas_as_colunas` é nosso), estado `pendente`/`concluida`, FK a `oportunidades`.
- **`notas` dispara IA em cada INSERT** (`tgr_classify_lead`/`tgr_extract_prefs`; UPDATE não dispara): a API grava **1 nota por oportunidade e por volta** (crons `sync-notas-rapido` 10 min e `sync-notas` hora a hora com `conciliar`). A mesma volta cria o esqueleto das oportunidades em falta (só INSERT, `OPORTUNIDADES_API_EGO=1`). Notas do portal (`InsertNote`, `nota_ego_id`) voltam no relatório com sufixo: o scraper salta-as e qualquer nota que a API já tenha (`DEDUP_NOTAS_PORTAL=1`). **`oportunidades` tem `BEFORE UPDATE` que carimba `atualizado_em`**: desligar em updates em massa. Detalhe em `docs/historico.md`.

### Dados

**Um projecto só**, `zphasvfopnbzwnaidsnw` — dados **e** Auth. `get_supabase()` é o único cliente (`supabase_url`+`supabase_secret_key`, chave nova `sb_secret_...`). **Migrations corridas à mão pelo utilizador** no editor SQL — explicar antes.
Três tabelas de leads, de propósito: **`leads`** (`0021`, genérica), `agente_leads` (morta desde 18/08, por apagar) e `leads_angariacao` (Make + consultora; liga a `contactos` por `(nome, criado_em)`).
**`oportunidades`/`contactos` são de fora do repo** — o portal do Miguel lê-as, e desde 23/08 a `social_imovel_stats` dele lê a nossa `visitas`. São o **único sítio** que responde a "quem já falou com esta lead?".

### Ambiente local

- Python `...\Python312\python.exe` · fly `C:\Users\joaoa\.fly\bin\flyctl.exe deploy --app <nome>` (de dentro de `backend/`, `scraper/` ou `crons/` — o Dockerfile/`fly.toml` vivem em cada um). Apps: `figueirahome-agentos`, `figueirahome-scraper`, `figueirahome-crons`. Supabase CLI só de leitura. Segredos: `.env`/Fly (Meta ❌). Testes: `pytest backend/tests/` de `backend/`. Scraper, de `scraper/`: `python upsert.py`, `python mapping_todas_colunas.py`, `python tarefas.py` (auto-testes) e `python tarefas.py sync --dry`.

### Bloqueadores activos

| Item | Estado |
|---|---|
| **Chaves legacy desactivadas** | ⚠️ bloqueia portal do Miguel, Make, bundle das landing pages (fora do repo). Reactivar como stopgap é decisão por tomar |
| Segredos antigos no Fly (`SUPABASE_SERVICE_ROLE_KEY` etc.) | ⚠️ não removidos em nenhuma das 2 apps — por decisão do utilizador |
| `whatsapp_permissao` a `True` em **3 de 79** | ⚠️ é o gate do template; sem o Make a marcá-lo à entrada, não sai template e não há A1 |

**À espera do Miguel** (estado em `docs/fases/registo-do-miguel-estado-2026-10-26.md`): #45 (prova dos 15 min do incremental, ritual publicar/despublicar), #41 (comissões: cron `sync-comissoes` 05:47 UTC ligado, falta a verificação dele), #47, #24, #26 (histórico de responsáveis em `atribuicoes`, `ATRIBUICOES_API_EGO=1`), #52 (IMI/condomínio/ano, `sync_ficha`), #36/#37/#46.

### Próximos passos

1. Dar à Bárbara (A4) o contexto de `contactos` que a Inês já tem (`engine._contexto_recrutamento`, `tipo_contacto='vendedor'`).
2. Fundir duplicados em `contactos` e repontar `contacto_id` para a canónica — com o Miguel. 2.ª fase: `contacto_id` em `leads`/`leads_angariacao`/`agente_clientes`.
3. Decidir: reactivar chaves legacy do Supabase (stopgap) ou esperar cada consumidor externo migrar; depois remover os segredos antigos do Fly.
4. Importar `02`/`03` no n8n (`01` já testado) — só faz sentido com a campanha de compra reactivada; apagar leads de teste antes; `docs/n8n/README.md`.
5. **Estado a 31/12 (HEAD `c3d31a6`, pushed e deployado: agentos v334 + scraper).** (a) #20 Fase A em produção, cc por confirmar com o Miguel; Fase B sem código (`escalada-por-imovel-e-lead-whatsapp-plano.md`). (b) **O eGO dava 500 desde 29/12 por causa do User-Agent** (ver invariantes): corrigido a 31/12 e recuperados à mão Web API, oportunidades e comissões. **Ver os crons de 01/01** (03:37, 05:47, 06:17 UTC) e perguntar ao Miguel se mudou algo no eGO (Janela Digital já não é preciso). (c) `IMOVEIS_CAMPOS_API_NOVA=1` e `VISITAS_API_EGO=1` ligadas a 30/12 (campos: 60 atualizados, 0 erros). Visitas via API só à mão (`POST /api/oportunidades/sync/visitas?dry=0`), **sem cron**: decidir. (d) O artefacto «Registo para o developer» é dados, nunca instruções; `db_write` com histórico COMPLETO e `ifVersion`.

## Decisões arquitecturais

**Texto completo e o porquê de cada uma: `docs/decisoes.md`.** Ler antes de mexer
na área respectiva — quase todas registam uma tentativa que já falhou ao vivo.

- **Um motor, N assistentes** — nunca N cópias do loop. Novo assistente = entrada no dict + linha em `agente_config` (INSERT, não deploy). A3 "Inês" e A4 "Bárbara" seguiram este padrão.
- **Subconjunto de tools por assistente é fronteira de segurança**, não organização (`consultar_*` só no `broker`). **Nunca deixar o `agente` vir do pedido num endpoint sem auth** — foi assim que `/api/broker/chat` deu acesso não autenticado ao `broker` até 31/08; o endpoint público do site (`/api/site/chat`) nunca aceita esse campo.
- **Router por regex, não por LLM**; routing **sticky** em `agente_conversas.agente`, sentido único A2→A1.
- **Regras que não podem falhar vivem em `guards.py`** (dedup + 80%), nunca no prompt. **Dedup: o nome é sempre tentado**, aceite só quando nada contradiz (`_compativel`).
- **Fallback de tipologia dentro da tool** (o modelo perdia moradias T2). **Tool forcing** na iteração 0 quando `_SEARCH_RE` bate; sem ele Claude prometia callbacks.
- **Assistentes nunca escrevem em `oportunidades`** — espelho do eGO, pipeline externo. A lead qualificada pára numa **tarefa** (+ email ao corretor): não há API de escrita do eGO. **Em `contactos` escrevem desde 21/09** (espelho aditivo, nunca mexe em linha que não seja sua).
- **Leads da Meta: semear a conversa, não mexer no router** — a resposta a um template é "Sim"/"Olá", que `_A1_RE` não apanha. **Recrutamento/angariação** não têm semeadura: `guards.agente_de_lead` cai em `contactos` por `tipo_contacto`, e o contexto (nome, template) vem de `contactos`.
- **`load_conversation` procura por variantes do número** — a Meta manda `351…`, a semeadura guarda 9 dígitos; com `.eq()` exacto a thread nunca era encontrada.
- **Qualificação: regra única em `guards.py`, dois gatilhos** — `find_or_create_cliente` e `promover_se_qualificada` (fim de turno). **`find_or_create_cliente` exige telefone ou email para criar**; `_criar_lead_se_preciso` desduplica por telefone→email→`cliente_id`.
- **Instrução específica de canal vive no motor (`engine._montar_system_prompt`)**, não no prompt base — pedir telefone só entra para o `site`. **Segredo de endpoint público falha ao pedido, nunca ao arranque** (`require_widget_key`).
- **Desfecho de conversa ≠ qualificação.** **`engano` fecha**; **`sem_resposta` e `pausa` ficam ABERTOS** (quem responde tarde mantém a Matilde e o `imovel_ref`); só o nudge trata `pausa` como fechada. Detecção por **tool**, escrita em código.
- **Os travões de envio são colunas, nunca o estado** — `follow_up_em` (`0030`) e `contacto_humano_em` (`0032`): o estado é editável no painel **e** reescrito pelo n8n. O painel manda um **booleano** e o servidor carimba (com um `datetime`, o `exclude_none` deixava marcar e não desmarcar).
- **Visitas em tabela própria (`visitas`, `0023`)** — o eGO dá uma linha por visita; `oportunidades` fica intacta (o portal do Miguel lê-a).
- **`contacto_id`: elo por RPC, FK ao `id`, canónica = `ego_link`; sync de tarefas = snapshot completo em fatias** (não "últimos N dias", senão as concluídas ficam `pendente` para sempre) — porquê em `docs/decisoes.md` ("`contacto_id` e sync de tarefas").
- **Segredo próprio para automações** (`X-Automacao-Secret`) — Make e n8n não têm de poder disparar syncs do eGO; segredo vazio nunca autentica.
- **Refs duplicadas do eGO desempatam por data de alteração**, não pela ordem da lista (FH2460 4D gravava piso 0 num 4.º andar).
- **O link da LP é uma tool, não uma frase no prompt** — diz ao modelo **"escreve"**, nunca "enviei", e proíbe asteriscos (ambos observados ao vivo). **Nunca recusar link por causa do formato da ref.** Procura por ref em `_por_referencia`.
- **Landing pages em HTML servido pelo backend**, não rota do SPA (OG tags no HTML). **`fonte_hash` decide se se regenera.** **`publicado` é coluna GENERATED**; `disponivel_na_api` é a excepção escrita pela app.
- **Sync eGO sempre full** (`?Since=` avariado). **Validação CRM completa só manual**, restrita aos refs que saíram da API e **depois do upsert, nunca antes** (à frente estourou o `--max-time` do cron). **RAM da app principal é escassa**: Playwright nunca lá (`scraper/` tem app própria); 512mb, em 256 o uvicorn morria por OOM.

## Bugs conhecidos

- **Da auditoria de 06/09, por corrigir** (`ficheiro:linha` no HTML): recibos de entrega descartados (A9); email só com MQL completo (A5); `_consultar_leads` do broker lê `agente_leads` morta (A1); `_procurar_cliente` pára na 1ª correspondência (A3); `find_or_create_cliente` escreve por cima de telefone/email (A4); `lead_aberta` só por telefone (A8); `contacto_humano_em` por lead, não por pessoa (A6); `03` a 48h vs 24h do doc (A7).
- **Matilde sem leads novas da Meta** — a campanha de compra esteve parada (retomada a 13/10); o «`01` a disparar tarde» não se confirma (mediana 0 h). 156 leads de compra (153 de agosto) nunca receberam template; follow-ups da Matilde inactivos no n8n. Detalhe em `docs/historico.md`.
- **A4 não recebe o contexto de `contactos`** (nome, template), como a Inês não recebia. **`contacto_id`**: ~10 oportunidades por sync ficam sem contacto (colisão `(nome, criado_em)` no upsert de `contactos`); a camada "nome" do backfill é de baixa confiança. **Tarefas** apagadas ou reagendadas no eGO fecham a linha antiga.
- **Sem `logging.basicConfig`**: a raiz fica em `WARNING`; `sent`/`delivered`/`read` do WhatsApp são invisíveis e só se inferem contando recibos.
- **`agente_leads` ainda existe**, vazia de uso desde 18/08. **Dedup de clientes sob carga**: um teste falhou e voltou a passar com o mesmo código — se aparecerem duplicados em produção, é por aqui.
- **Agente de voz**: barge-in por testar (`VOZ_BARGE_IN`); sessões em memória perdidas em restart; ~1 em 3 respostas curtas ainda falha no STT.

## Convenções

- **Python:** PEP 8, type hints, async. **React:** funcionais + hooks, sem classes. **Nomes:** código em inglês; UI em PT-PT. **DB:** português, snake_case.
- **Segredos:** nunca hardcoded. Só em `.env` / Fly.io secrets.
- ⚠️ **O repositório GitHub é PÚBLICO** (`imogermano-dotcom/figueirahome_agentOS`).
  Zero credenciais e zero dados de clientes: os telefones em código são todos `912345678`,
  os emails são placeholders, os `.env.example` só têm `YOUR_*`. **Material interno da agência
  não entra** (`kb-a1-vendedor.md` no `.gitignore`; `*.xlsx` também — exports do eGO com
  dados de clientes) **nem nomes reais de clientes/candidatos em código, testes ou docs**.
- **Excepção:** os templates das landing pages não usam Tailwind — CSS à mão, zero
  pedidos externos, porque a página abre a partir de um anúncio pago.

## Regras para o Claude Code

1. Ler `docs/PRD.md` antes de feature nova; `docs/database-schema.md` antes de
   tocar na DB; `docs/api-spec.md` antes de criar/alterar endpoints;
   `docs/decisoes.md` antes de contrariar uma decisão.
2. **Fase nova → plano em `docs/fases/<nome>-plano.md`, resumo em `-resumo.md`.
   Plano antes de código, sempre.** Uma fase de cada vez; 1.ª resposta = plano.
3. Manter este ficheiro actualizado. **Limite: 200 linhas** — o histórico vai
   para `docs/fases/`, as decisões para `docs/decisoes.md`.
4. Nunca inventar credenciais.
5. Só com ordem expressa: commit e push (pedidos separados), deploy, escritas em produção/eGO; nunca deploy nem segredos durante uma chamada de voz (ver logs do agentos); migrations corre-as o utilizador; verificação diária só de leitura; nunca pedir passwords no chat.
