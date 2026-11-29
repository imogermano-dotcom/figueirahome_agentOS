# Resumo do cliente ao criar a lead + regra dos 90 dias (pedidos #9 e #30, parte do #26) — plano

> **Plano, nada implementado.** Cada fase com OK próprio. Sem nomes nem telefones de pessoas (o repositório é público): **os nomes dos consultores nunca entram em código nem em testes**, vivem na base.

## Pedido

- **#9:** ao criar a lead, verificar se o cliente já existe e mostrar-lhe um **resumo** (oportunidades, última interação, notas, consultor), respeitando os prazos. Decisão do Miguel (20/11): o resumo vai **no OBS da lead do eGO e no email à consultora**; no OBS, curto e sem pormenores sensíveis das notas (fica visível a quem abrir a lead).
- **#30 (regra dos 90 dias, reunião de 16/09, afinada a 04/10):** se o consultor A falou com o cliente, o consultor B só recebe o aviso de que o cliente já está a ser acompanhado, **sem detalhes**. O histórico completo é partilhado se (a) passaram 90 dias sem nenhum contacto de A, ou (b) A tem uma tarefa com esse cliente em atraso há mais de 7 dias. Exceção: se o cliente pediu para ser contactado mais tarde e há tarefa agendada para essa data, a proteção mantém-se até lá (mais 7 dias de margem). Conta a **última interação de cada consultor** (autor e data das notas), não o responsável formal. **As conversas do agente de WhatsApp não contam.**
- **#26 (só a parte de que a regra precisa):** autores normalizados. A tabela `atribuicoes` completa não entra aqui.

O resumo **depende** da regra: sem ela, o resumo podia mostrar a um consultor o que outro está a trabalhar. Por isso o #30 vai primeiro e o #9 usa-o.

## O que existe (medido a 29/11, só leitura)

- **Verificação de existência:** feita ao criar a lead (telefone e email); aviso por email à consultora quando coincide com oportunidade ou lead existente (`_avisar_oportunidade_ativa`, `_avisar_lead_na_caixa`); `Contacto já existente no eGO.` no OBS (`observacao_da_lead`). **Não há resumo.**
- **Notas:** 106 960, com **129 autores distintos**; 9 autores são só iniciais (2 648 notas) e 5 862 notas não têm autor. As notas novas da API trazem o nome completo.
- **Tarefas:** `tarefa_responsavel`, `tarefa_due_iso`, `tarefa_status` (`pendente`/`concluida`); 2 052 pendentes, todas batem com o eGO (fechadas as legadas a 23–24/11, pedido #8, o que evita falsos «em atraso»).
- **Ligação ao contacto:** `contacto_id` em oportunidades, notas e tarefas (cobertura ~81–84 %), com telefone e email como alternativa.
- **Não existe** a tabela `atribuicoes`; o mapa de consultores vem da API em cada uso (ver F1).
- **Cuidados com os autores:** (1) as notas que a Matilde escreve no eGO (observações, notas na oportunidade) e as do portal («— registado no portal Figueira Home por …») saem com o utilizador da API como autor, **não são interação de um consultor** (as do portal trazem o autor real no sufixo; a confirmar na F1); (2) o relatório e a API não escrevem o autor da mesma forma («AS» contra o nome completo).

## Desenho

### F1 — Autores normalizados (a parte do #26 de que a regra precisa)
- **Sem migration nem tabela (decidido a 29/11 depois de ler os dados):** o mapa vem da `ego_api.utilizadores()` (`ListEmployees`, 15 utilizadores) em cada uso, com as iniciais derivadas do nome. Nada se guarda, por isso não há nomes novos em lado nenhum e nada fica desatualizado.
- `backend/app/autores.py` (sem I/O): `mapa_de_autores`, `autor_normalizado(texto, mapa)` e `e_interacao_de_consultor`. Nome completo e iniciais dão a mesma identidade; iniciais de duas pessoas ficam `?xx` (nunca se adivinha); quem já saiu do eGO fica com o nome da nota. **Não se reescreve `notas.nota_autor`**: normaliza-se na leitura.
- **Feito e testado (22 testes, nomes inventados).** Aplicado às notas reais (só leitura): 129 autores → 122 identidades; 99 651 notas (93 %) são de um utilizador atual; 1 436 notas de 110 autores não estão na lista (quem saiu e uns textos soltos, incluindo as iniciais sem candidato); 11 notas com iniciais ambíguas; 5 862 sem autor, que não contam.
- Não conta como interação de consultor: nota sem autor, `[Matilde …]`, e o que o utilizador da API escreve (só 9 notas, 7 delas da Matilde). As 97 notas do portal com o sufixo não têm o utilizador da API como autor; **a confirmar com o Miguel** se esse autor é a pessoa que escreveu.
- Por listar ao Miguel: as iniciais ambíguas (11 notas) e a de 2 letras sem nenhum utilizador (187 notas).

### F2 — A regra (função pura, com os casos do Miguel)
`historico_partilhado(consultor_b, interacoes, tarefas, agora) -> {"partilhado": bool, "protegido_por": [consultor_id], "motivo": str}`:
- Para cada consultor A ≠ B com interação: **protege** se a última interação de A ≥ `agora − 90 d`, **ou** A tem tarefa pendente com esse contacto agendada para o futuro (ou vencida há ≤ 7 d). **Liberta** se A tem tarefa pendente vencida há **> 7 d**, ou passaram 90 d sem interação e não há tarefa agendada.
- Partilha o histórico só se **nenhum** A protege. A = B nunca protege. Mudar o responsável formal não altera nada (não entra).
- Casos de teste (os 7 do #30): A há 30 d → só aviso; A há 100 d sem tarefa → tudo; A há 30 d com tarefa vencida há 3 d → só aviso; vencida há 8 d → tudo; A há 100 d com tarefa agendada daqui a 8 meses → só aviso; cliente que só falou com o agente → tudo; mudar o responsável formal → igual. Mais: A = B, dois consultores com proteção diferente, tarefa concluída, contacto sem tarefas.

**Feito e testado (29/11):** `backend/app/regra_90_dias.py` (`historico_partilhado(consultor_b, interacoes, tarefas, agora)`) com 23 testes: os 7 casos do #30, os limites (90 dias protege, 91 liberta; 7 dias de atraso protege, 8 liberta), A = B, dois consultores, tarefa concluída, sem data, de outro consultor. Escolhas minhas, a confirmar com o Miguel: (1) uma tarefa de A **sem interação de A** não o torna «acompanhante» (a regra fala de quem falou com o cliente); (2) tarefa **sem data** não conta; (3) se A tem uma tarefa vencida há mais de 7 dias **e** outra agendada, **protege** (a regra não diz qual prevalece).

### F3 — Ler os dados (só leitura)
`resumo_do_cliente.py`: dado o contacto (por `contacto_id`; telefone e email se faltar), reúne oportunidades (estado, ref, imóvel, consultor), notas (autor normalizado, data), tarefas e a última interação por consultor. Devolve também `ligado_por` (id, telefone ou email), para a confiança do match ficar à vista.

**Feito e testado (29/11):** `backend/app/resumo_do_cliente.py` (`resumo_do_cliente(contacto_id|telefone, email, consultor_b)`, 20 testes) e `ego_api.utilizador_da_api()`. **A regra aplica-se na leitura**: se o histórico não se partilha, o resultado nem traz `detalhes`. Só dá pormenores com elo firme (`contacto_id`, ou telefone **e** email); só telefone ou só email diz «sem pormenores». Levanta se o mapa de consultores não vier do eGO (um resumo sem autores normalizados contaria mal a regra); quem chama não escreve resumo nesse caso. Nunca escreve (o teste usa uma base sem `insert`/`update`). **Ensaio em seco com as 52 leads Meta desde 14/11** (só contagens): 51 com histórico (todas pelo elo telefone+email), 1 sem; tendo como B o responsável da oportunidade ativa, **42 partilham o histórico e 9 ficam protegidas** por outro consultor.

### F4 — O texto
- **OBS (curto, ≤ ~300 caracteres, sem texto das notas):**
  - Protegido: «Cliente já acompanhado por outro consultor; contactar o responsável antes de avançar.»
  - Partilhado: «Cliente já conhecido: N oportunidades (X ativas), última interação dd/mm com <consultor>.»
- **Email à consultora:** mais completo, mas **também respeita a regra**: se protegido, só o aviso; se partilhado, oportunidades, estado, última interação e as últimas notas (resumidas). Sai nos emails que já existem.
- Quando a pessoa **não** existe: nada muda (nenhum resumo).

**Feito e testado (29/11):** `texto_para_obs` (≤ 300 caracteres) e `linhas_para_email` em `resumo_do_cliente.py`, mais `autores.nome_para_texto` (nome com acentos como vem do eGO). Só escrevem o que a regra deixou em `detalhes`; **nunca o texto das notas** (decisão minha: o email leva oportunidades e contagens, não excertos; a pergunta do Miguel era «notas» como contagem e última interação). Protegido: o aviso sem nome nem números. Só telefone ou só email: «Possível cliente já conhecido… confirmar no eGO». Ensaio nas leads Meta desde 14/11 (consultor mascarado): o maior OBS tem 99 caracteres e saem 5 frases diferentes.

### F5 — Ligar (atrás de interruptor)
- `RESUMO_CLIENTE_EGO` (segredo do Fly; vazio = não faz nada). Pontos: `_criar_pela_entrada` / rede (OBS), `_avisar_oportunidade_ativa`, `_avisar_lead_na_caixa` e o email de «já no eGO voltou a responder».
- **Antes de ligar, corrida em seco** sobre as leads dos últimos dias: imprime (mascarado) o que escreveria; só se liga depois de ver.
- Escrever no OBS usa o `ego_api.escrever_na_lead` já existente (só acrescenta, nunca apaga).

**Passo 1 da F5 feito e testado (29/11, ainda não deployado):** `RESUMO_CLIENTE_EGO` (config; vazio = desligado e sem nenhuma consulta; `seco` = calcula e regista em `agente_sync_log` `resumo_cliente_seco`, sem escrever no eGO nem nos emails; `1` = liga). Liga-se em `_criar_lead` (o resumo entra no OBS no lugar de «Contacto já existente no eGO.»; B = a consultora a quem a lead vai atribuída, pelo nome na `ListEmployees`) e nos emails `_avisar_oportunidade_ativa` (B = responsável da oportunidade) e `_avisar_lead_na_caixa` (B = `imoveis.angariador`). Tudo nunca levanta: se o resumo falhar a lead cria-se na mesma e o aviso sai sempre. **Correção da F3 nesta passagem:** o ensaio mostrava «já existe no eGO, sem oportunidades» para pessoas novas, porque a ficha da própria lead (sem `ego_link`) contava; agora só contam fichas com `ego_link` e a da própria lead é ignorada. Suite: 1207 testes.

## O que não muda
Não se apaga nem se reescreve nada em `notas`/`tarefas`/`oportunidades`. Nada é escrito no eGO sem o interruptor. As conversas da Matilde não contam como interação (nem se leem para o resumo). A regra não corta a criação da lead nem o aviso à consultora: só decide **quanto** se mostra.

## Riscos
- **Falsos «protegido»:** autor mal normalizado ou nota da Matilde contada como interação de um consultor deixa o cliente «acompanhado» para sempre. Defesa: o filtro da F1 e a lista de casos por resolver.
- **Falsos «partilhado»:** `contacto_id` em falta (16–19 % sem elo) faz o resumo não ver o histórico e mostrar «cliente novo». Defesa: telefone e email como alternativa, e `ligado_por` no resumo; na dúvida o texto diz «histórico não confirmado».
- **Sensibilidade do OBS:** fica visível a quem abrir a lead. Por isso o OBS nunca leva texto de notas.
- **Match por telefone partilhado** (família, agência): só se resume quando o match é por `contacto_id` ou por telefone **e** email; só telefone dá aviso sem detalhes.
- **Interações de A que o eGO não regista como nota** (chamada sem nota): a regra só vê o que está nas notas. Limite assumido, a dizer ao Miguel.

## Perguntas (Miguel)
1. **Nome de A no aviso:** «já acompanhado por outro consultor» (sem nome) ou «por <consultor A>»? O pedido diz «sem detalhes»; o nome ajuda B a saber a quem ligar.
2. **O que conta como interação além das notas:** visitas realizadas e tarefas concluídas contam? Proposta: só notas, como decidido a 04/10.
3. **Onde vê B o aviso (pergunta de 26/10 do #30):** proposta, no OBS e no email que já existem, sem ecrã novo (o #9 já o disse a 20/11).
4. **Autores por resolver (F1):** lista de iniciais ambíguas e notas sem autor, para ele dizer quem são.
5. **Combinações que a regra não define (F2):** um consultor com uma tarefa vencida há mais de 7 dias e outra agendada para o futuro protege ou liberta? E uma tarefa de A sem nenhuma nota de A conta? (Hoje: protege; não conta.)

## Passos (cada um com OK próprio)
1. **F1 (feita, por commitar):** função de normalização com testes (`app/autores.py`), sem migration; lista de autores por resolver para o Miguel.
2. **F2:** função da regra com os casos de teste, sem escrever em lado nenhum.
3. **F3 + F4:** leitura e texto, ainda sem ligar; corrida em seco sobre as leads recentes.
4. **F5:** ligar `RESUMO_CLIENTE_EGO`, commit, push e deploy do backend.
5. Verificar com uma lead real; nota ao Miguel no #9 e no #30; resumo em `resumo-do-cliente-resumo.md`; CLAUDE.md.

## Fecho
O **#9** fecha com a F5. O **#30** fecha com a F2 mais a F5 (a regra a decidir o que o resumo mostra). O **#26** fica parcial (autores normalizados); a tabela `atribuicoes` continua por decidir.
