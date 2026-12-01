# Tabela `atribuicoes`: quem foi o responsável de cada oportunidade, e quando (pedido #26, passo 1)

> **Plano aprovado a 01/12/2026, nada implementado.** Escrito antes de código, por regra do projeto. Medições só de leitura.
> Parte do #26 (modelo com a oportunidade como eixo). Os ids `imovel_id`, `oportunidade_id` e `proprietario_id` ficam para o passo 2, depois de o Miguel responder se o portal usa ligações por texto.

## Porquê

O Miguel decidiu (04/10) que o responsável de um contacto ou oportunidade não é um campo único, porque muda: uma tabela `atribuicoes` com `desde` e `ate`, em que a linha sem `ate` é o responsável de agora. Quando o responsável muda, fecha-se a linha antiga e abre-se uma nova. Hoje só há o texto (`oportunidades.responsavel`, atualizado de hora a hora pela API), sem histórico: cada mudança apaga a anterior. Quanto mais tarde se começar, mais histórico se perde.

O #9 e o #30 já foram entregues sem esta tabela (a regra dos 90 dias usa o mapa de consultores da API em cada uso), por isso nada está bloqueado; é o histórico que não se recupera depois.

## O que medi a 01/12 (só leitura)

A API dá tudo o que a tabela precisa, e melhor do que o pedido esperava:

- Cada oportunidade ativa (**2 663**) traz o responsável atual em `assignToSecurityUserId` (2 663 com valor, 8 pessoas distintas) e **a data em que foi atribuído** em `assignToSecurityUserAlterDate` (2 663 com valor; a mais antiga é de 13/11/2017). O `desde` da primeira carga é por isso a data real da atribuição atual, não a da primeira sincronização.
- `assignToSecurityUserIds` é outra coisa: a lista de quem pode ver a oportunidade (o responsável vem sempre dentro dela). Não é o responsável.
- O `assignToSecurityUserId` é o **id do utilizador** (`securityUserId`) e não o `/person/ID` que o pedido cita; o mapa id → nome já existe (`ego_api.utilizadores()`, 15 utilizadores) e é o que a regra dos 90 dias usa. Proposta: guardar o id do utilizador e o nome.
- O sync horário das notas (`reconciliar_notas`, `7 7-19 * * *`) já lê as 2 663 ativas e já escreve `oportunidades.responsavel` por elas (`atualizar_existentes`). A tabela nova pendura-se aí: **zero chamadas extra à API**.
- `oportunidades` tem 26 398 linhas; as ativas são 2 663. As arquivadas (ganhas e perdidas, cerca de 19 000) não vêm nesta leitura e **não entram** neste passo (ver Decisões).
- O histórico real de mudanças anteriores a hoje não existe na API: só se conhece a atribuição atual e a data dela.

## Desenho

1. **Tabela `public.atribuicoes`** (migration `0061`, corrida por ti):

   | Coluna | Tipo | Notas |
   |---|---|---|
   | `id` | `bigint identity` | chave |
   | `oportunidade_ref` | `text not null` | FK lógica a `oportunidades.oportunidade_ref` (a chave de ligação de todas as tabelas; não é FK dura, o relatório apaga e recria linhas) |
   | `consultor_id` | `bigint not null` | id do utilizador no eGO |
   | `consultor_nome` | `text` | nome na altura (o utilizador pode sair do eGO) |
   | `desde` | `timestamptz not null` | `assignToSecurityUserAlterDate` |
   | `ate` | `timestamptz null` | nulo = responsável atual |
   | `fonte` | `text not null default 'api'` | `api` = lido do eGO; `carga` = primeira carga |
   | `criado_em` | `timestamptz default now()` | |

   Índice **único parcial** `(oportunidade_ref) where ate is null`: uma oportunidade só tem um responsável atual, garantido pela base. Índice `(oportunidade_ref, desde)` para o histórico e `(consultor_id) where ate is null` para «as oportunidades de um consultor».
2. **RLS ligada, sem políticas** (só o backend com a chave de serviço lê e escreve); não é consumida pelo portal do Miguel nem pelo painel, por isso nada a quebrar.
3. **Sync** `ego_atribuicoes.sincronizar(sb, ativas, gravar)`, chamado no fim de `reconciliar_notas` a seguir a `atualizar_existentes`, com `ativas` já lidas. Para cada oportunidade ativa com `assignToSecurityUserId`:
   - sem linha aberta → abre uma (`desde` = `assignToSecurityUserAlterDate`, `fonte='carga'` na primeira carga e `'api'` depois);
   - linha aberta com o mesmo consultor → nada;
   - linha aberta com outro consultor → **fecha-a com `ate` = a nova `assignToSecurityUserAlterDate`** (a data real da mudança, não a da leitura) e abre a nova.
   Escritas por lotes do **mesmo conjunto de colunas** (regra do projeto) e só dos que mudam; primeiro fecha, depois abre, para o índice único nunca rejeitar.
4. **Interruptor** `ATRIBUICOES_API_EGO` (vazio = só conta, como as outras): ligado grava. `dry` devolve contagens (a abrir, a fechar, sem mudança, sem consultor).
5. **Registo** no resumo do `reconciliar_notas` (`atribuicoes: {abertas, fechadas, iguais, erros}`) e aviso de falha como os outros (uma falha aqui não derruba as notas, como as oportunidades).
6. **Consulta:** uma view `atribuicao_atual (oportunidade_ref, consultor_id, consultor_nome, desde)` fica para quando houver quem a leia; sem consumidor, YAGNI.

## Limites conhecidos

- **Só ativas.** Uma oportunidade que passa a Ganha ou Perdida deixa de vir na leitura: a linha fica aberta, com o último responsável (que é quem a fechou). Não se fecha por «saiu da lista», porque isso confundiria com um erro de leitura.
- **Resolução de 1 hora.** Duas mudanças de responsável entre duas leituras só deixam a primeira e a última (o eGO só dá a data da última). Aceitável: é o ritmo do sync de notas.
- **Sem histórico anterior a hoje.** A primeira carga põe `desde` = data da atribuição atual; quem foi responsável antes não se sabe.
- **Contactos fora deste passo.** O pedido também fala de atribuições por contacto; o responsável do contacto só vem no export de contactos (não na API de oportunidades). Fica para o passo 2, se o Miguel o quiser.
- **Travão:** se a leitura vier com menos de 90 % das ativas da corrida anterior (ou o mapa de utilizadores falhar), não se fecha nem abre nada. Um consultor sem nome no mapa grava `consultor_nome` vazio, nunca falha.

## Decisões (01/12, aceites as 3 propostas)

1. **Id do utilizador** (o que a API dá) em vez do `/person/ID` do pedido. Mudar depois é uma coluna.
2. **Arquivadas:** ficam de fora (~19 000 linhas sem uso hoje). Se a regra dos 90 dias ou o portal as quiserem, faz-se uma carga única à parte.
3. **Nome do consultor em texto** ao lado do id (ajuda a ler a tabela e sobrevive a um utilizador removido do eGO).

## Testes (antes de código)

Primeira carga abre uma linha por oportunidade com a data da API; mesmo consultor não escreve nada; troca fecha a antiga com a data nova e abre outra; ordem fecha-depois-abre (o índice único); leitura incompleta (menos de 90 %) não escreve; consultor sem nome no mapa; `dry` não escreve; falha num lote conta erros e continua; falha da tabela não derruba as notas.

## Passos, cada um com OK

1. **Migration `0061`** escrita em `supabase/migrations/` e explicada antes; **corres tu** no editor SQL (`db push` proibido), com a verificação no fim do ficheiro.
2. Código, testes e `dry` em produção (contagens; esperado: ~2 663 a abrir, 0 a fechar na primeira vez).
3. Commit, push e deploy (a migration **antes** do deploy).
4. Primeira carga real com OK (`ATRIBUICOES_API_EGO=1`); comparar com `oportunidades.responsavel` (devem coincidir nas 2 663).
5. Nas semanas seguintes ver as primeiras mudanças reais de responsável a fecharem e abrirem linhas; registo no `CLAUDE.md` e no registo do Miguel; #26 continua **Parcial** até ao passo 2 (ids).

Reverter: `ATRIBUICOES_API_EGO` vazio (e retirar a chamada); a tabela é nova e nada a lê, por isso pode ficar ou fazer-se `drop table public.atribuicoes`.
