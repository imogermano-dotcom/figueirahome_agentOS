# Fase — Lead da Meta que escreve de OUTRO número de WhatsApp

Estado: **F1 em produção desde 06/12 (`8995a6d`, v302); F2 (notas e email) em produção desde 11/12 (`8442071`, v309), provada com 2 leads reais.** Origem: verificação diária de 06/12, conversas C4 e C5.

## Problema

A pessoa preenche o formulário da Meta com um número e abre o WhatsApp a partir de outro (ou o do formulário nem tem WhatsApp:
erro `131026` no template). A mensagem pré-preenchida da Meta chega do número **que escreveu**, e todo o encaminhamento é por esse número:

| Passo | Como decide hoje | Com número diferente |
|---|---|---|
| Router (`webhook._handle_message`) | `guards.agente_de_lead(from_number)` → `lead_aberta` / `contacto_meta_aberto` por telefone | sem lead → `route()` por regex → **Maria** (`a2_geral`) |
| Contexto (`engine._contexto_inicial`) | `lead_aberta(telefone)` | sem template, sem `imovel_ref`, sem `ficha` |
| `respondeu_em` (`engine`, fim do turno) | `lead` vinda do contexto | nunca se marca (o nudge e os follow-ups continuam a achar que não respondeu) |

Efeito em C4 (FH2572, a2_geral, menu genérico) e C5 (FH2585, 1.ª resposta da Maria, só à 2.ª passou à Matilde, sem o imóvel no contexto, pediu «T1»).

**Dimensão** (21 dias até 06/12): 36 conversas começam pela mensagem pré-preenchida, **12 (33%)** vêm de um número que não está em `leads`/`contactos`; 8 abriram em `a2_geral`.
É o limite já registado no CLAUDE.md («Fora: resposta de OUTRO número»).

## Ideia

A mensagem pré-preenchida traz os dados do formulário. Formato real (PT, `teu`/`seu` variam, ordem dos campos varia):

```
Olá! Preenchi o teu formulário e gostaria de saber mais sobre o teu negócio.

Full name: <nome>
Phone number: +<número do formulário>
Aceitas receber informações pelo WhatsApp?: <resposta>
Email: <email>
```

Resolver a lead pelo **email** (e confirmar com o nome) e usar o telefone **da lead** como `telefone` do turno. O motor já separa `participante`
(a conversa, quem escreveu, para onde se responde) de `telefone` (a identidade para perfil/lead/contexto): é o que a voz faz (`responder(..., telefone=from)`).
Sem coluna nova, sem migration, sem estado novo: nos turnos seguintes volta-se a ler a 1.ª mensagem da própria conversa.

## Passos (cada um com o seu OK)

### F1 — código (sem migration)

1. `guards.py`:
   - `dados_do_formulario(texto) -> dict | None`: reconhece a mensagem pré-preenchida (começa por «Olá! Preenchi», sem distinguir `teu`/`seu`) e extrai `Email`, `Full name`, `Phone number`. Qualquer outro texto → `None`.
   - `telefone_da_lead_pelo_formulario(from_number, texto, participante) -> str | None`. Só corre se `agente_de_lead(from_number)` for `None` (quem já bate pelo número não muda). Fonte dos dados: a mensagem atual, ou a 1.ª mensagem da pessoa na conversa existente (`load_conversation`). Procura:
     - `leads` abertas (mesmos estados e janela de 30 dias de `lead_aberta`) por `email` exato (sem maiúsculas), confirmado com `_compativel` no nome; devolve o telefone normalizado da lead;
     - senão `contactos` Meta (`recrutamento`/`vendedor`/`comprador`) por `email`, com `template_enviado_em` na janela, mesmo critério.
     Falha ou ambiguidade (2 leads com o mesmo email e nomes diferentes) → `None` (comportamento de hoje). Nunca levanta.
2. `webhook._handle_message`: `tel_lead = await telefone_da_lead_pelo_formulario(...)`; `agente_de_lead(tel_lead or from_number)`; `responder(..., telefone=tel_lead)`. Resposta continua a sair para `from_number`.
3. `engine._responder_sem_lock`: `telefone = normalizar(telefone_voz if canal == "voz" else (telefone or participante))` (hoje o WhatsApp ignora o parâmetro). `lead_aberta`, `_contexto_inicial`, `marcar_lead_respondeu` e `contacto_meta_aberto` passam a ver a lead.
4. Registo em `agente_sync_log` (`lead_outro_numero`: lead id, tabela, agente; sem nomes nem números) para medir e para auditar.
5. Testes (`tests/test_lead_outro_numero.py`, dados `912345678` e emails placeholder): parsing das duas variantes (`teu`/`seu`), ordem dos campos trocada, texto normal → `None`, email que não existe → `None`, nome incompatível → `None`, lead fechada/fora da janela → `None`, 2.ª mensagem sem texto do formulário usa a 1.ª da conversa, e que o `telefone` passado ao motor é o da lead e o destino da resposta continua a ser o remetente.

### F2 — o que fica por ver (decidir depois de medir F1)

- **Quem liga:** nas escaladas e tarefas o `telefone` passa a ser o do formulário. C4 mostra que pode não ter WhatsApp; a consultora deve ver **os dois** (o do formulário e o de quem escreveu). Hoje `_escalar_para_humano` só leva um: acrescentar «Escreveu de <número>» ao resumo.
- **`tratar_respondeu_depois`** (cron, email à consultora de lead já no eGO) e as notas para o eGO (`notas_para_ego`) procuram a conversa pelo telefone da lead: não a encontram. Alargar a procura à conversa cuja 1.ª mensagem traz o email da lead.
- Nudge e follow-ups: o nudge escreve para `participante` (certo); os follow-ups do n8n filtram `respondeu_em`/`whatsapp_falhou_em` por `contactos`, passam a saber que respondeu (certo), mas continuam a ir para o número do formulário.

## Riscos

- **Alguém forja a mensagem** com o email de outra pessoa para receber o seu contexto. Exige adivinhar um email de uma lead aberta dos últimos 30 dias, confirmado com o nome; o que ganha é o que a Matilde diz (nome e imóvel do anúncio). Aceitável; nunca se devolve email, telefone nem ficha crua. Fica registado em `lead_outro_numero`.
- **Email partilhado** (casal, escritório): 2 leads → ambiguidade → não faz nada.
- **Custo:** 1 consulta extra (`leads` por email) só quando o número não tem lead e a mensagem é a pré-preenchida ou a conversa começou por ela.
- **Não se muda** `leads.telefone` nem `contactos` (o eGO, a dedup e o cron dependem deles).

## Medir (depois do deploy)

Mesma consulta da verificação de 06/12: conversas que começam pela mensagem pré-preenchida e vêm de número fora de `leads`/`contactos`.
Esperado: **0 abrem em `a2_geral`**, 1.ª resposta com o imóvel do anúncio, `respondeu_em` marcado, linhas `lead_outro_numero` a bater com o número de casos.

## Fora do âmbito

- Conversas passadas (as 12): sem backfill.
- Mensagens que não são a pré-preenchida, de números desconhecidos (continuam na Maria).
- Casar por nome sozinho (`nome` nunca é identificador sozinho, CLAUDE.md).

## F2 — notas para o eGO e email «respondeu depois» (11/12/2026)

**Medido a 11/12:** 5 pessoas escreveram de outro número desde 06/12, todas na Matilde (F1 certa). 3 com conversa real e lead no eGO
(entradas 08/12 e 10/12): **nenhuma nota «respondeu» e nenhum email** à consultora (uma só tem a nota de recusa, que vem de
`nao_contactar_em`). Causa: `_conversa_do`, `_mensagens_do` e `_conversa_depois` (`leads_para_ego.py`, usados também por
`notas_para_ego.py` e pelo OBS da lead criada) procuram a conversa só pelo telefone da lead.

**Correção (só código):** uma função partilhada `_linha_da_conversa(telefone, desde, email)` substitui as três consultas. Primeiro por
telefone, como hoje; se não houver conversa desta entrada, procura entre as conversas de WhatsApp com atividade desde a entrada a que
**começa pela mensagem pré-preenchida com o email da lead** (`guards.dados_do_formulario`; a mais recente, se houver mais do que uma).
Só corre para quem tem `respondeu_em` (marcado na lead certa pela F1), por isso o custo extra é pequeno.

**Efeito ao ligar:** as 3 leads apanham-se sozinhas na volta seguinte (dentro das janelas de 14 e 7 dias): nota «respondeu» e email,
1–3 dias atrasados. Na que já tem a nota de recusa, a nota «respondeu» fica depois dela.

**Fica para depois:** escaladas com os dois números («Escreveu de …») e follow-ups do n8n para o número do formulário.

**Visto a 11/12 (produção):** …544 — nota «respondeu» nas observações às 09:50 UTC, email às 11:20 (2 h depois do lembrete das 09:12).
…172 — nota na oportunidade às 09:21, mas o email não saía: `guards.e_recusa` lia «Mais não tenho entrada» como recusa (`não tenho`
sozinho). Corrigido em `bae1d98` («não tenho/estou» só com «interesse/interessado»; «não quero/preciso/pretendo» só a acabar a frase
ou com «mais»/«nada»); email às 13:20, na 1.ª volta depois do deploy.
