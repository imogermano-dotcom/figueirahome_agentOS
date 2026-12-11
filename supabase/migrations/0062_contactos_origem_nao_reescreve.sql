-- ════════════════════════════════════════════════
-- Migration 0062 — `origem` de contactos: o ego_link não a reescreve
-- ════════════════════════════════════════════════
-- Pedido #27, etapa de 11/12: o scraper passa a completar com `ego_link` a linha que a pessoa já tem
-- (Meta, site, FSBO) em vez de criar outra. O trigger da `0042` punha então `origem = 'scraper'` em
-- qualquer linha com `ego_link`, e o site e o FSBO perdiam a origem (a Meta não, tem prioridade).
-- Também é a `origem` que diz ao scraper que não deve mudar o nome nem o `criado_em` dessa linha.
-- Agora `scraper` só se põe quando a origem está vazia. Meta e assistente continuam a mandar.

create or replace function public.fn_normaliza_origem_contactos()
returns trigger
language plpgsql
as $$
begin
  if new.meta_lead_id is not null then
    new.origem := 'meta';
  elsif new.agente is not null then
    new.origem := 'assistente';
  elsif new.ego_link is not null and new.origem is null then
    new.origem := 'scraper';
  end if;

  return new;
end;
$$;

-- VERIFICAÇÃO (só leitura)
-- select prosrc like '%new.origem is null%' from pg_proc where proname = 'fn_normaliza_origem_contactos';
