-- ════════════════════════════════════════════════
-- Migration 0061 — `atribuicoes`: quem foi o responsável de cada oportunidade, e quando
-- ════════════════════════════════════════════════
-- Pedido #26, passo 1 (docs/fases/atribuicoes-plano.md). O responsável de uma oportunidade muda, por isso não é um campo único:
-- cada linha é um período (`desde` → `ate`), e a linha sem `ate` é o responsável de agora. Quando o eGO troca o responsável, o sync
-- fecha a linha antiga com a data real da mudança e abre uma nova. Hoje só há o texto `oportunidades.responsavel`, sem histórico.
--
-- Tabela NOVA e vazia: nada existente é lido nem alterado, e o código que a escreve ainda não está em produção. Nada a quebra.
-- Só o backend (chave de serviço, que ignora a RLS) a lê e escreve: a RLS fica ligada e SEM políticas, por isso o painel e o portal
-- do Miguel (que usam outras chaves) não vêem nada nela, de propósito (não há consumidor).
--
-- ⚠️ ORDEM: esta migration ANTES do deploy do código. Com o código novo e sem a tabela, o passo das atribuições falha e fica
-- registado no resumo, mas o sync das notas e das oportunidades NÃO pára (cada parte corre à parte). Mesmo assim, corre-a primeiro.
-- Corre por partes, vendo o resultado de cada uma.

-- 1. A tabela. `oportunidade_ref` não é FK dura: o relatório apaga e recria linhas de `oportunidades`, e uma FK partia o sync.
create table if not exists public.atribuicoes (
  id               bigint generated always as identity primary key,
  oportunidade_ref text        not null,
  consultor_id     bigint      not null,          -- id do utilizador no eGO (`assignToSecurityUserId`), não o /person/ID
  consultor_nome   text,                          -- o nome na altura; sobrevive a um utilizador removido do eGO
  desde            timestamptz not null,          -- `assignToSecurityUserAlterDate` da API: a data real da atribuição
  ate              timestamptz,                   -- NULL = o responsável atual
  fonte            text        not null default 'api' check (fonte in ('api', 'carga')),  -- `carga` = a primeira carga
  criado_em        timestamptz not null default now(),
  constraint atribuicoes_periodo_valido check (ate is null or ate >= desde)
);

-- 2. Um só responsável atual por oportunidade, garantido pela base (o sync fecha a linha antiga ANTES de abrir a nova).
create unique index if not exists atribuicoes_uma_aberta_por_oportunidade
  on public.atribuicoes (oportunidade_ref) where ate is null;
-- Histórico de uma oportunidade e «as oportunidades de um consultor».
create index if not exists atribuicoes_oportunidade_desde_idx on public.atribuicoes (oportunidade_ref, desde);
create index if not exists atribuicoes_consultor_atual_idx on public.atribuicoes (consultor_id) where ate is null;

-- 3. RLS ligada e sem políticas: só a chave de serviço do backend entra.
alter table public.atribuicoes enable row level security;

-- 4. Verificação (esperado: existe = 1, linhas = 0, indices = 3, rls = true, politicas = 0).
select (select count(*) from information_schema.tables where table_schema = 'public' and table_name = 'atribuicoes') as existe,
       (select count(*) from public.atribuicoes) as linhas,
       (select count(*) from pg_indexes where schemaname = 'public' and tablename = 'atribuicoes'
          and indexname in ('atribuicoes_uma_aberta_por_oportunidade', 'atribuicoes_oportunidade_desde_idx', 'atribuicoes_consultor_atual_idx')) as indices,
       (select relrowsecurity from pg_class where oid = 'public.atribuicoes'::regclass) as rls,
       (select count(*) from pg_policies where schemaname = 'public' and tablename = 'atribuicoes') as politicas;

-- 5. Reverter (se alguma coisa correr mal; nada a lê, por isso é seguro em qualquer altura antes de ligar o código):
--    drop table if exists public.atribuicoes;
