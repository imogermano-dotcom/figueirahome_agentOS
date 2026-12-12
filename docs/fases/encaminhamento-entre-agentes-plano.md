# Encaminhamento entre agentes — plano (pedido #63)

> Mexe em `engine.py` (motor único) e em `channels/whatsapp/webhook.py`. **Plano antes de código** (CLAUDE.md, regra 2).
> **Reabre** `encaminhamento-pelo-modelo-plano.md` (07/10), que decidiu «medir primeiro» e fixou a condição de reabertura:
> «se aparecer tráfego real que o router falha». Apareceu a 10/12.

## O caso que reabre o plano (10/12)

Uma conversa na Matilde (WhatsApp 928) era afinal de angariação: a pessoa e o marido herdaram uma casa (há muito noutra
imobiliária, sem movimento), querem vender com urgência e comprar uma moradia T2/T3 mais pequena até 300 000 €. Moram fora
e pediram contacto por WhatsApp. A conversa foi escalada, ganhou informação nova, e **só chegou ao Miguel o email de
«atualização da escalada»**: nenhuma passagem à Bárbara, sem o bloco «Imóvel a angariar», sem registo da pessoa como
vendedora.

## Porque aconteceu (lido no código)

1. **O webhook força o assistente pela lead.** `webhook._handle_message` chama `guards.agente_de_lead(from_number)` antes
   do router: um comprador com lead aberta é sempre a Matilde (`tipo` compra/arrendamento → A1). O router nem corre.
2. **A Matilde não tem como passar a conversa.** Só tem `escalar_para_humano` (e as ferramentas de registo). O prompt da
   Maria manda «escalar com motivo venda»; o da Matilde só pergunta «tem algum imóvel para vender?» no fim e regista com
   `guardar_dados_cliente`.
3. **O router é sticky e de sentido único** (A2 → A1/A3/A4; nunca entre A1/A3/A4). Mesmo sem o ponto 1, uma conversa que
   começou como comprador não volta ao router.
4. **A escalada da Matilde não leva o bloco «Imóvel a angariar»**: `tipo_imovel`, `zona_imovel`, `outra_agencia` só vêm
   da Bárbara (`tools._bloco_imovel_a_angariar`).

O `scripts/monitorizar_encaminhamento.py --dias 30` (156 conversas) dá hoje **1 «por resolver»** (um candidato a
recrutamento a meio de uma conversa da Matilde, msg 3/9) e o 2.º caso de vendedor já o router corrigido resolveria. O
script mede o que as regex apanham; **não apanhou o caso de 10/12** (a pessoa não o disse em frases-tipo), e isso é por si
só o argumento para a decisão por modelo. A ver ao implementar: alargar o script.

## Pedido (resumo do #63)

1. Conversa de venda/angariação na Matilde → passa à Bárbara, com tarefa e email (bloco «Imóvel a angariar», como no #20).
2. O mesmo entre os outros agentes: recrutamento → Inês; comprador que entra pela Bárbara → Matilde.
3. Vendedor que também compra: registado nos dois lados.
4. Ponto de situação (resposta ao Miguel: hoje **não existe** encaminhamento; só o router A2 → A1/A3/A4, uma vez).

## Desenho

### 1. A pessoa continua no mesmo número (decidido)
Cada assistente tem o seu número no WhatsApp (928 = Matilde), mas o webhook responde sempre pelo `phone_number_id` que
recebeu a mensagem. **Decidido (11/12): a passagem é interna, no mesmo número.** A Bárbara responde pelo 928, apresenta-se
(«sou a Bárbara, trato de angariação») e não repete perguntas já respondidas. Mandar a pessoa escrever para outro número
perde-a (e o #63 diz «mesmo número ou passagem do contexto»). Custo: o nome/foto do número é o da Matilde.

### 2. Quem decide: o modelo, com rede em código (decidido)
- Tool `passar_para(destino, motivo)` — **enum fechado**: `comprar_arrendar` → A1, `vender_ou_avaliar` → A4,
  `trabalhar` → A3. O mapeamento vive em código; nunca `broker` nem `a2_geral`.
- **Quem a tem:** A2 (os 3 destinos), **A1** (`vender_ou_avaliar`, `trabalhar`), **A4** (`comprar_arrendar`).
  A3 não passa nada (um candidato que também quer comprar é caso de consultor).
- **Rede em código** (a tool pode não ser chamada: o ensaio do #20 deu 0–3 em 3): `guards.quer_vender` /
  `guards.quer_trabalhar` para frases claras («quero vender», «tenho uma casa para vender», «herdámos uma casa…
  queremos vender») quando a A1 não chamou nada. Só WhatsApp e site; só A1/A2.
- **Mantém-se do plano de 07/10:** uma passagem por turno; nunca para o mesmo assistente; falha ao aplicar (destino
  inativo em `agente_config`) → o assistente atual responde e fica registado; o `agente` nunca vem do pedido.
- **Muda face a 07/10:** a A1 **pode** passar mesmo com lead da Meta aberta (o caso de 10/12 é exatamente um comprador
  da Meta que também vende) e sem limite de mensagens quando o sinal é claro. A passagem **não fecha** a lead de compra.

### 3. Execução no motor
Como previsto a 07/10: o motor **repete o turno do zero com o novo assistente** sobre o mesmo histórico (novo `spec`,
`system_prompt`, tools, mais a nota «esta conversa passou de outra assistente: apresenta-te e não repitas perguntas»),
grava `agente=destino` e devolve só a resposta do novo. Um `tool_use` de uma tool que o destino não declara pode ser
rejeitado pela API, por isso não se continua a mesma lista de mensagens.

### 4. O webhook deixa de pisar a passagem (crítico)
Sem isto a passagem dura **uma** mensagem: na seguinte o `agente_de_lead` devolve A1 outra vez (lead de compra aberta)
e a Matilde retoma a conversa de angariação. Regra: `agente_de_lead` só força o assistente se a thread **não tem agente**
ou tem A1/A2; se a thread já está na Bárbara ou na Inês (por passagem), respeita-se. Teste dedicado.
**Implementado em duas vezes:** a 11/12 para A3/A4 (`152f0bc`) e a 12/12 para A1 também (`a40edc4`): um contacto de
vendedor ou recrutamento da Meta (`agente_de_lead` = A4/A3) tirava a conversa à Matilde a cada mensagem, o que escondeu a
passagem para a Inês no teste ao vivo. Agora, com o interruptor ligado, o dono da conversa (A1/A3/A4) ganha; thread nova ou
expirada (48 h) segue a lead como antes. Risco aceite: candidata que responde só «Sim» ao template com conversa recente na
Matilde fica nela até dizer o que quer (sem caso real).

### 5. Registo e avisos
- **Tarefa e email** da Bárbara (`_escalar_para_humano`) com o bloco «Imóvel a angariar»; quando a Matilde já tinha
  escalado a mesma conversa com motivo de venda, a da Bárbara **atualiza** essa tarefa em vez de abrir outra
  (`_tarefa_ja_registada`/`_atualizar_escalada`; a rever na implementação, a chave hoje é conversa+motivo).
- **Vendedor e comprador:** `contactos.tipo_contacto` guarda um só valor e a linha pode ser do eGO, por isso **não se
  reescreve**. Fica nos dois sítios assim: a lead de compra mantém-se (`leads`, `ego_lead_em`, notas); a angariação vai
  em `agente_clientes` (tipo de interesse e notas com orçamento e zona de compra) e no texto da tarefa/email, com a linha
  «Também procura comprar: T2/T3 até 300 000 €». **Decisão por confirmar com o Miguel:** querem mesmo dois registos
  (lead de compra no eGO + angariação) ou basta o email/tarefa a dizer «também compra»?
- Sentido inverso (A4 → A1): a pessoa que entrou pela Bárbara e diz que quer comprar passa à Matilde; sem lead de compra
  nova no eGO por esta via (só o que o fluxo de interesse real já faz), por decidir.

### 6. Interruptor e deploy
`ENCAMINHAR_ENTRE_AGENTES=1` (vazio = tudo como hoje, incluindo o `agente_de_lead`). Deploy só com a verificação de
chamadas de voz em curso. Reversão: apagar o segredo; ou `git revert`. Sem migration.

## Fases (uma de cada vez)
- **F1 — Matilde/Maria → Bárbara e Inês** (o caso de 10/12): tool + rede + ponto 4 do desenho + bloco no email.
- **F2 — Bárbara → Matilde** e o registo dos dois lados (depende da decisão do Miguel no ponto 5).
- **F3 — Medir:** alargar `monitorizar_encaminhamento.py` (conversas com `passar_para`, passagens seguidas de retorno,
  conversas onde a pessoa diz que vende e ninguém passou).

## Testes
1. `destino` fora do enum rejeitado; `broker`/`a2_geral` inalcançáveis.
2. A1 + `passar_para(vender_ou_avaliar)` com lead Meta aberta → resposta com o prompt da A4, `agente=A4` gravado, tarefa com
   bloco «Imóvel a angariar».
3. Mensagem seguinte da mesma pessoa (lead de compra aberta) → continua na A4 (o webhook não a devolve à A1).
4. Rede: frase clara de venda na A1 sem tool → passa; «à venda» dita por um comprador («o anúncio está à venda?») → não passa.
5. A3 e A4 sem `passar_para` para destinos proibidos; uma passagem por turno; falha no destino → o atual responde.
6. Regressão: sem interruptor, comportamento e nº de chamadas à API iguais; `pytest backend/tests/` (hoje 1 344).
7. Ensaio com o modelo real (padrão do #20) sobre a conversa de 10/12 reescrita sem dados pessoais.

## Prova em produção
Conversa de teste no 928: «quero vender a minha casa» → Bárbara responde pelo 928, chega tarefa/email com o bloco
«Imóvel a angariar», a mensagem seguinte continua na Bárbara. «Quero trabalhar connosco» → Inês. Lead de compra de teste
que diz que também vende → idem, sem fechar a lead de compra.

## Estado (12/12/2026)
**F1 em produção** desde 11/12 (`152f0bc`, `ENCAMINHAR_ENTRE_AGENTES=1`, v312) com o ponto 4 completado a 12/12 (`a40edc4`).
Provada ao vivo no 928 com o número de teste: Matilde → Bárbara («Afinal também tenho uma casa para vender», passagem pelo
modelo; a mensagem seguinte continuou na Bárbara; tarefa e email com o bloco «Imóvel a angariar»: tipo, zona e outra agência)
e Matilde → Inês («quero trabalhar convosco», passagem pela rede em código, `origem: codigo`; a Inês apresentou-se sem repetir
perguntas). Testes: 1 375 verdes. Tarefas de teste fechadas à mão. **Por ver com casos reais:** nudge da lead de compra depois de
uma passagem; dedup da escalada quando a Matilde já escalou por outro motivo; Bárbara/Inês presas quando a pessoa muda de ideias
(F2). **Aprendido:** o teste de uma passagem precisa de um número sem contacto de vendedor/recrutamento em `contactos`, senão o
`agente_de_lead` esconde-a.

**F2 em produção** a 12/12 (`e63645d`, `005b6ea`). A Bárbara passa à Matilde quem só quer comprar ou arrendar (`passar_para`
`comprar_arrendar`, mais a rede `guards.quer_comprar`, que não dispara se a mensagem fala em vender); a Inês passa à Bárbara quem
diz que vende (a Inês continua a ficar com quem quer trabalhar). Quem vende **e** compra fica na Bárbara, que ao escalar preenche
`tambem_procura_comprar`: o bloco «Imóvel a angariar» do email e da tarefa leva «Também procura comprar: …», e a atualização de
uma escalada já existente também (`005b6ea`). Sem lead nova no eGO por esta via. O destino não tem a tool nem a instrução de passagem
(uma passagem por turno). Ensaio com o modelo real: 24/24 (passa/não passa). Provada ao vivo: Bárbara → Matilde (pesquisa no mesmo
turno). **Não provada ao vivo:** a linha «Também procura comprar» numa escalada real (o teste caiu no dedup e, depois de escalar, o
modelo não repete a tool: ponto aberto, só com caso real). **Aprendido:** o dedup da escalada (`_tarefa_ja_registada`) compara só
conversa e motivo, em qualquer estado: uma tarefa fechada à mão engole uma escalada nova com o mesmo motivo.
**F3 (medir) feita a 12/12:** `scripts/monitorizar_encaminhamento.py` ganhou [4] passagens por rota e origem (modelo|código) com as
conversas de 2+ passagens, e [5] conversas que ficaram no assistente de origem apesar de uma frase clara (`resumir_passagens`,
`sem_passagem`, testadas). Primeira leitura: 3 passagens, todas de teste, [5] a 0. **A ver com tráfego real.**

## Decisões
Tomadas a 11/12/2026:
1. **Mesmo número:** a passagem é interna, a Bárbara responde pelo 928.
2. **Modelo + rede em código.**
3. **A Matilde pode passar mesmo com lead da Meta aberta** (sem limite de mensagens quando o sinal é claro).

Tomadas a 12/12/2026 (a confirmar com o Miguel quando responder no #63):
4. **Vendedor que também compra: só aviso.** A angariação mantém-se; o email e a tarefa da Bárbara levam «Também procura comprar: …». Sem lead de compra nova nem escrita em `contactos`.
5. **A4 → A1 sem lead nova no eGO por esta via** (só o que o fluxo de interesse real já faz).
