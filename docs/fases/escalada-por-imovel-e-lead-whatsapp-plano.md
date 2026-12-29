# Escalada por imóvel e lead do WhatsApp (pedido #20, etapa de 14/12)

Estado: **Fase A em código (29/12), por commitar e deployar** (`imovel_citado`, `destinos_da_escalada`, `cc_diretor`, dedup por imóvel; 1440 testes). Assumido até o Miguel responder: cópia = `NOTIFICACOES_PARA` completo; só referências `FH…` escritas no texto, o 1.º imóvel citado (vários imóveis e «a casa da rua X» ficam de fora; `contactos.imovel_ref` da lead Meta também). **Fase B (lead no eGO) sem código**; falta a resposta do Miguel ao gatilho e às restantes perguntas da secção «Por confirmar».

## Problema

Quando uma pessoa escreve por WhatsApp sobre um imóvel concreto («Quero que a consultora me ligue sobre o FH2586») e o telefone não traz esse imóvel (sem lead Meta, sem anúncio de origem), três coisas correm mal:

1. **A tarefa fica sem `imovel_ref`.** `tools._escalar_para_humano` só grava o que o modelo passar em `inputs`. Nada o deduz do texto, da lead Meta ou da conversa.
2. **O email vai a quem não devia.** `notificar` envia ao diretor, à consultora do imóvel (se houver `imovel_ref`) e a **todas** as consultoras das oportunidades ativas do telefone (`consultoras_do_telefone` → `para_extra`). Com um telefone que tem OPs de várias consultoras, recebem todas, mesmo as que nada têm com o imóvel.
3. **Não nasce lead no eGO.** `marcar_interesse_real` só cobre compradores da Meta. Um pedido por WhatsApp sobre um imóvel que o telefone ainda não tem não chega ao eGO como lead; a consultora do imóvel só sabe pelo email.

Casos medidos desde 01/11 (contagens, sem dados de pessoas): emails a várias consultoras sem imóvel (13/12, 30/11 e 4 testes internos); imóvel presente mas email a outras consultoras (10/12, 21/11, 06/12); compradores com imóvel e sem OP, logo sem lead no eGO (11/12, 08/12, 01/12 e mais 4 por confirmar); 6 escaladas sem nenhuma pista de imóvel.

## Regra pedida (Miguel, 14/12), no âmbito confirmado a 14/12

Âmbito: **telefone sem imóvel associado, mas com um imóvel concreto citado no texto**.

- **Lead:** cria-se lead no eGO para o responsável desse imóvel **se o telefone não tem lead ativa nem oportunidade ativa desse imóvel**. Leads e OPs de **outros** imóveis não contam; o contacto já existir no eGO também não. «Ativo» = lead aberta na caixa ou OP ativa (não apagada). Arquivada, perdida ou descartada não conta.
- **Email:** com imóvel identificado, vai só à consultora do imóvel, com o Miguel em cópia, qualquer que seja o histórico do telefone.
- **Sem imóvel identificado:** as OPs do telefone são o último recurso. Se são de **uma** consultora, vai a ela (com o Miguel em cópia). Se são de mais de uma, vai **só ao Miguel**.
- **Vários imóveis:** três imóveis em três campanhas = 3 emails e 3 leads. O mesmo imóvel repetido não cria outra lead (acha a que criámos).

## O que não muda

- **Nunca 2.ª lead do mesmo imóvel:** continua. Lead aberta ou OP ativa do imóvel → nota e email, sem lead (`_lead_da_caixa`, `_responsavel_do_mesmo_imovel`, regra de 11/11 e 13/11).
- **Nunca criar sem responsável** (`SemConsultora`): sem consultora no eGO a lead não se cria e o email diz «criar à mão».
- Leads Meta, `LEAD_ENTRADA_EGO`, notas da conversa nas leads Meta (F3), regra dos 90 dias e resumo do cliente.
- Escritas no eGO só com a ordem expressa do utilizador. Este caminho nasce **desligado**.

## A mudança

**1. Imóvel da escalada (`tools._escalar_para_humano`).** `imovel_ref` = o que o modelo passou, ou, por esta ordem: referência no texto (`FH` + dígitos, com `leads_para_ego.ref_do_anuncio`/`_ref_base` para a normalizar) na mensagem e no resumo; `contactos.imovel_ref` do telefone (lead Meta); o anúncio da conversa semeada. Só vale se existir em `imoveis` (nunca gravar uma referência inventada). Mais de um imóvel na mesma mensagem: um por imóvel, máx. 3. A rede em código (`engine._escalar_se_precisa`) já passa a mensagem como `resumo`, por isso a dedução cobre-a. O prompt da Matilde ganha a instrução de passar `imovel_ref` quando a pessoa o cita.

**2. Destinatários (`notificacoes.notificar` e `_escalar_para_humano`).**
- Com `imovel_ref` e consultora com email: `para` = a consultora, `cc` = `NOTIFICACOES_PARA`; `para_extra` fica vazio. O corpo continua a listar as OPs do telefone, só como informação.
- Sem `imovel_ref`: `para_extra` só se `ligacao["nomes"]` tem **uma** consultora; com mais de uma, só `NOTIFICACOES_PARA`, e o corpo diz porquê.
- Imóvel sem consultora com email: cai em `NOTIFICACOES_PARA`, como hoje (o corpo já o diz).
- `notificar` ganha o parâmetro `cc` (campo `cc` do Resend); os restantes chamadores não mudam.

**3. Dedup da escalada por imóvel.** `_tarefa_ja_registada` e `_atualizar_escalada` filtram também por `imovel_ref` quando existe: o mesmo motivo para outro imóvel na mesma conversa é uma tarefa nova (e um email novo). O mesmo imóvel e motivo continua a atualizar a pendente. Sem `imovel_ref`, comportamento atual.

**4. Lead do WhatsApp (módulo novo, pequeno: `backend/app/lead_whatsapp_imovel.py`).** Chamado no fim de `_escalar_para_humano` (e na tool `pedir_visita`, a confirmar no código) quando há `imovel_ref` e o telefone é válido (9 dígitos ou mais):
1. Já registámos uma lead deste telefone e imóvel nos últimos 2 dias? (`agente_sync_log`, tipo `lead_whatsapp_imovel`) → não cria. Cobre o intervalo entre a consultora promover a lead a OP e o espelho da OP chegar.
2. Lead aberta deste imóvel na caixa (`ego_api.leads_abertas` + `_lead_da_caixa`) ou OP ativa deste imóvel (`_responsavel_do_mesmo_imovel`)? → não cria; acrescenta a nota (reutiliza `notas_para_ego`: OBS da lead ou nota na oportunidade) e o email já segue pelo ponto 2.
3. Senão cria pelo `InsertLead`: `_criar_lead` com a linha montada (nome, telefone, `imovel_ref`), atribuída à consultora do imóvel. Origem Internet, sub-origem «Whatsapp Business 4002», título = nome do cliente (sem nome, o telefone), observação = pedido e resumo da conversa, no formato do `observacao_da_lead` mas sem os textos da Meta. `SemConsultora` não marca e o email diz para criar à mão.
4. Regista em `agente_sync_log` (`lead_whatsapp_imovel`: telefone, imóvel, id da lead, resultado).

Interruptor **`LEAD_WHATSAPP_IMOVEL`**: vazio = nada; `seco` = só regista o que criaria; qualquer outro valor = cria. Mesmo desenho do `RESUMO_CLIENTE_EGO`.

## Por confirmar com o Miguel

1. **Gatilho.** Proponho: só quando a conversa escala (`escalar_para_humano`, inclui a rede em código) ou regista visita. Uma pergunta que a Matilde responde sozinha («qual o preço do FH2586?») não cria lead. Se ele quiser lead em qualquer mensagem que cite um imóvel, quase toda a conversa cria uma.
2. **Cópia ao Miguel** = `NOTIFICACOES_PARA` completo, ou só ele?
3. **Imóvel dado sem referência** («a casa da rua X»): só se a pesquisa devolver um único imóvel. Senão a tarefa fica sem imóvel e o email vai pela regra de «sem imóvel».
4. **Casos antigos** sem lead no eGO (os de 01/12, 08/12 e 11/12, mais os 4 por confirmar): criar retroativamente? É escrita no eGO, só com ordem expressa dele e do utilizador. Não faz parte desta fase.

## Passos prévios (só leitura)

- **Feito a 14/12 (`ListLeadOrigin`, `ListLeadSubOrigin`, GET):** «4002» é o **id** da sub-origem, não parte do nome: id **4002** = «Whatsapp Business», com origem **1** = «Internet». Constantes novas: origem 1, sub-origem 4002 (hoje o código usa origem 11 / sub-origem 34798477 «Facebook campanha»: `_ORIGEM_OUTROS`, `_SUBORIGEM_FACEBOOK_CAMPANHA`). Existem outras com «whatsapp» no nome que **não** são esta: 565 «eGO Whatsapp» (Internet) e 34813158 «whatsApp» (origem 11 «Outros»). O Miguel deve confirmar que quer a 4002.
- **Por ver:** se o `InsertLead` aceita lead sem email. No schema `email` é opcional (`null` ou texto), mas a Web API (`PUT /v1/Lead`) exigia `EML`, e o schema não prova o que o servidor aceita. Os números do WhatsApp normalmente não têm email. Só se prova com uma lead real (escrita no eGO, com ordem expressa), no passo `seco`→ligado. Se o exigir, a lead não se cria e o email diz «criar à mão»; decide-se com o Miguel o que pôr.

## Riscos

| Risco | Mitigação |
|---|---|
| Lead para uma pessoa que o eGO já tem noutro imóvel é exatamente o que se pede, mas pode parecer duplicado à equipa | A observação diz «pedido por WhatsApp sobre o imóvel X» e a origem própria permite filtrar |
| Referência escrita ao acaso («FH1234» que não existe) | Só vale se existir em `imoveis` |
| Promoção da lead a OP antes de o espelho a mostrar → lead repetida | Registo local de 2 dias (passo 1 da lead) |
| Consultora do imóvel inativa ou sem email | O email cai em `NOTIFICACOES_PARA` e o corpo diz o motivo; lead não se cria (`SemConsultora`) |
| Pessoa de outra consultora fica sem aviso (a OP dela é de outro imóvel) | É o que o Miguel pediu; o corpo do email continua a listar as OPs do telefone |
| Volume de emails e leads | 1 por imóvel e motivo; interruptor; modo `seco` primeiro |

## Testes

- `backend/tests`: dedução do `imovel_ref` (texto, lead Meta, referência inexistente, vários imóveis); destinatários (com imóvel → consultora + cópia, sem imóvel com 1 e com 2 consultoras); dedup por imóvel (outro imóvel = tarefa nova, mesmo imóvel = atualiza); lead (cria; lead aberta do imóvel → nota; OP ativa do imóvel → nota; lead/OP de outro imóvel → cria; `SemConsultora`; repetição em 2 dias → não cria; `seco` e desligado → não escreve no eGO). Telefone de teste `912345678`.
- Ao vivo, depois de o utilizador autorizar: um número de teste que tenha OPs de duas consultoras escreve à linha do WhatsApp sobre o imóvel de teste cuja responsável seja o Miguel (FH2584). Esperado: tarefa com o `imovel_ref`, email só à consultora do imóvel com o Miguel em cópia, uma lead «Whatsapp Business 4002» no eGO, e nenhuma segunda lead se repetir a mensagem. Sem imóvel e com OPs de duas consultoras: email só ao Miguel.

## Deploy e reversão

- Backend (`figueirahome-agentos`). **Nunca durante uma chamada de voz.**
- Ordem: 1) destinatários, `imovel_ref` e dedup (sem escrever no eGO); 2) lead em modo `seco` durante 1–2 dias a ver o `agente_sync_log`; 3) ligar `LEAD_WHATSAPP_IMOVEL` só com ordem expressa.
- Reverter: `flyctl secrets unset LEAD_WHATSAPP_IMOVEL`. As leads já criadas ficam no eGO e saem pelo `agente_sync_log` (`lead_whatsapp_imovel`), para o Miguel as descartar.

## Ordem de trabalho

1. Passos prévios em leitura (ids da sub-origem, email obrigatório?).
2. Respostas do Miguel (gatilho, cópia).
3. Fase A: `imovel_ref`, destinatários, dedup + testes. Commit, e push e deploy só com ordem.
4. Fase B: lead em `seco`, depois ligada.
