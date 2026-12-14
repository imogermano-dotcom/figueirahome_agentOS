# Completar com `ego_link` também a linha de um assistente (pedido #27) — plano

Estado: **só plano** (14/12/2026). Nada de código, deploy nem dados tocado. Continua `contactos-duplicados-por-telefone-plano.md` e a etapa de 11/12 (Meta, site e FSBO completam-se pelo telefone).

## 1. O problema

Quando o scraper traz do eGO uma pessoa com `ego_link` novo, `scraper/upsert.py:_gemeos_por_telefone` procura uma linha do mesmo telefone sem `ego_link` e, se for única e o nome for compatível, completa-a em vez de criar outra. A linha só **não** se completa se tiver `agente` preenchido (`upsert.py:230`, `and not unica.get("agente")`).

Ora a linha de uma lead da Meta ganha `agente` assim que a Matilde (ou a Inês, ou a Bárbara) fala com a pessoa. É exatamente o fluxo normal de uma lead que converte: entra pela Meta, a assistente conversa, a consultora promove-a no eGO, o scraper traz a pessoa. Resultado: a etapa de 11/12 só apanha as linhas **sem** conversa; as das leads com conversa, que são as que interessam, continuam a duplicar-se.

### Medido a 14/12 (só contagens, sem nomes nem telefones)

- 474 linhas de `contactos` têm `agente` e não têm `ego_link`.
- Linhas do scraper (`origem=scraper`, `ego_link`) desde 25/11 cujo telefone está numa dessas linhas: **88** (12 em novembro, 69 de 1 a 10/12, 7 de 11/12 em diante).
- Dia 13/12: 5 linhas do scraper, 4 com gémeo da Meta; 3 desses 4 são gémeos com `agente`, sem `ego_link` e com o mesmo nome. O cron de 13/12 contou 0 completados e 6 `duplicados_por_resolver`; o de 14/12, 0 e 3. O quarto tem um gémeo que já tinha `ego_link` e nome diferente (não é candidato).

Conclusão: a medição do #27 não desce para perto de 0 enquanto esta exclusão existir.

## 2. O que não se muda

- O resto da regra: **uma só candidata**, **nome compatível** (`_mesmo_nome`), candidata **sem `ego_link` nem `ego_person_id`**, só quando `COMPLETAR_POR_TELEFONE=1`.
- O UPDATE continua a escrever só `ego_link` e `ego_person_id` e mantém o guard `.is_("ego_link","null").is_("ego_person_id","null")` (seguro contra corrida).
- `_protegidos` continua a impedir o upsert de mexer em `nome`, `criado_em` (a PK) e nos contactos já preenchidos de uma linha cuja `origem` não seja `scraper`.

## 3. A mudança

Uma linha em `scraper/upsert.py`: tirar `and not unica.get("agente")` da condição de completar (e atualizar o docstring, que diz «Candidata de assistente (`agente`) não se completa»). O `select` já traz `agente`; deixa de ser usado na decisão, pode ficar para o futuro `ids_completados`. Não se acrescenta flag nem configuração (ponytail: o interruptor `COMPLETAR_POR_TELEFONE` já cobre a reversão).

**Teste** (auto-teste do próprio `upsert.py`, linhas ~550 a 553): hoje afirma que a candidata de um assistente conta como `duplicados_por_resolver` e não se completa. Passa a afirmar que se completa (`completados_por_telefone == 1`, `ids_completados == ["m"]`, UPDATE só com `ego_link` e `ego_person_id`). Mantêm-se os casos de várias candidatas, nome sem relação e `ego_link` já existente.

## 4. Verificação de risco (feita a 14/12, leitura)

Procurei no backend tudo o que lê `ego_link`, `ego_person_id` ou depende de uma linha com `agente` não ter `ego_link`:

| Sítio | O que faz | Efeito de a linha Meta ganhar `ego_link` |
|---|---|---|
| `leads_para_ego._contacto_conhecido` | procura **outro** contacto com `ego_link` no mesmo telefone | exclui a própria linha com `neq("id", ...)`: nenhum |
| `resumo_do_cliente._contactos` | fichas do eGO por telefone/email | recebe `ignorar_contacto=linha.id` em todos os chamadores: nenhum |
| `guards._contacto_ja_no_ego`, `_espelhar_em_contactos` | filtram por `meta_lead_id`, `ego_lead_em`, `agente` | não leem `ego_link`: nenhum |
| trigger `fn_normaliza_origem_contactos` (`0062`) | `meta_lead_id` e `agente` mandam na `origem`; `ego_link` só a põe se estiver vazia | a linha mantém `meta`/`assistente`; `_protegidos` continua a aplicar-se |
| RPCs `set_contacto_oportunidades` / `propagar_contacto_id` (`0046`/`0056`) | ligam por `ego_link`, canónica = a que o tem | as oportunidades passam a ligar à linha da Meta, que é o objetivo |

Nenhum assistente, nudge, vigia ou fluxo n8n do repo depende de o `ego_link` estar ausente. Fora do repo (portal do Miguel, pipeline dele): a linha deixa de aparecer duplicada, o que é o pedido; **não verificado**, perguntar-lhe se algo lá filtra «linhas com `agente` sem `ego_link`».

## 5. O que isto não resolve

- **As ~88 duplicações já feitas** (e as anteriores a 25/11): o `ego_link` já está na linha do scraper e a coluna é UNIQUE, por isso a linha do assistente já não o pode receber. Não se resolvem sozinhas; vão para a fusão dos 9 204 duplicados com o Miguel (`contactos-duplicados-por-telefone-plano.md`).
- Decisão **por tomar**: propor ao Miguel uma fusão pontual só destes ~88 (as que têm conversa são as de maior valor, porque a conversa e a lead ficam ligadas a duas linhas), ou deixá-los para a fusão geral. Mexe em `contactos` e na PK de produção: só com OK dele e do utilizador, e com a fusão re-executável que a invariante do CLAUDE.md exige.

## 6. Deploy e reversão

- Deploy da `figueirahome-scraper` (de `scraper/`), com OK do utilizador. O scraper tem corridas às 03:37 UTC; não há chamada de voz envolvida (é outra app).
- Antes: `pytest`/auto-teste do `upsert.py` verde e `python upsert.py` sem erros.
- Depois: 1.º cron com a regra (resumo das 03:37 de `egorealestate_oportunidades_completo`): ler `completados_por_telefone` e `ids_completados`; `duplicados_por_resolver` deve descer. Repetir `scripts/medir_gemeos_meta.py` nos dias seguintes e comparar os gémeos com `agente`.
- **Reversão:** `flyctl secrets unset COMPLETAR_POR_TELEFONE` na `figueirahome-scraper` (desliga toda a etapa), ou, para desfazer linhas já completadas, `ego_link` e `ego_person_id` a `NULL` nos `ids_completados` do resumo (só uuids, com limite por corrida; o resto fica só contado em `ids_completados_omitidos`).

## 7. Riscos

- **Nome compatível mas pessoa diferente** (pai e filho com o mesmo telemóvel): a regra de nome (`_mesmo_nome`) e a «uma só candidata» já são o travão; com `agente` o dano seria uma conversa ligada à ficha errada. Mitigação: o resumo traz `ids_completados`, reversível. Vigiar na 1.ª semana.
- **Linha de assistente sem `meta_lead_id`** (origem `assistente`, p.ex. contacto do site ou da voz): também passa a completar-se; `_protegidos` trata-a como linha de fora (não lhe muda `nome` nem `criado_em`).
- Corrida entre o UPDATE do scraper e uma escrita de assistente na mesma linha: o UPDATE só toca em `ego_link` e `ego_person_id`; o assistente escreve outras colunas. Sem conflito.

## 8. Ordem

1. OK ao plano (utilizador).
2. Mudança de código e teste (uma linha mais o teste); commit e push com OK separado.
3. Deploy da scraper com OK expresso do utilizador.
4. Ver o resumo das 03:37 seguinte; fechar o «por confirmar» do #27 quando os gémeos novos com `agente` forem 0.
5. Em paralelo, nota ao Miguel: a pergunta do §4 (filtros no portal) e a decisão do §5 (fusão pontual das ~88 contra a geral).
