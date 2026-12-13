# Plano — «Contactado pelo agente» e conversa completa (pedido #19)

**Estado (13/12/2026): plano, nada implementado.** Falta a resposta do Miguel às duas perguntas do fim.

## O pedido

Três coisas por contacto: `contactado_pelo_agente`, `contactado_em` e a conversa completa. Registo de 26/10: Parcial.

## O que já existe (medido a 13/12)

| Pedido | Equivalente hoje | Limite |
|---|---|---|
| `contactado_em` | `contactos.template_enviado_em` (n8n, com o `200` da Graph API) | o `200` não é entrega |
| `contactado_pelo_agente` | `template_enviado_em` não nulo; `agente` diz quem trata | contacto sem template mas com conversa iniciada por nós não conta |
| prova de receção | `contactos.whatsapp_entregue_em` / `whatsapp_falhou_em` (recibos da Meta, desde 16/10) | 13 de 382 sem recibo; 8 responderam sem recibo de entrega: **a falta de recibo não prova que não chegou** |
| conversa completa | `agente_conversas.mensagens` (352 conversas WhatsApp) | ligada **só pelo telefone**, sem `contacto_id` |

Ligação conversa → contacto por telefone (variantes `351`/`00351`/9 dígitos), 352 conversas WhatsApp:

- **153** ligam a um só contacto.
- **154** ligam a 2 ou mais (duplicados por telefone, o #27: a canónica é a que tem `ego_link`).
- **45** não ligam a nenhum (pessoas que só falaram com o assistente, sem linha em `contactos`).

## Proposta

Fase 1 (só leitura, sem tocar nos fluxos): **vista `contactos_agente`** com `contacto_id`, `contactado_pelo_agente`, `contactado_em`, `entregue_em`, `falhou_em`, `respondeu_em`, `agente` e o `id` da conversa. Definições:

- `contactado_em` = o primeiro de `template_enviado_em` e a primeira mensagem do assistente na conversa.
- `contactado_pelo_agente` = `contactado_em` não nulo.
- `entregue_em` à parte: não se mistura com o envio.

Fase 2: **`contacto_id` em `agente_conversas`**, escrito por RPC (como nas outras tabelas; nunca por upsert em lote) com a mesma regra do `contacto_id` de 01/10: canónica = a linha com `ego_link`; telefone com várias linhas sem canónica fica por ligar, não se escolhe ao acaso. Backfill das 352 conversas, reversível por uma coluna `contacto_match`. Escrever também no momento em que a conversa nasce, quando o telefone já tem contacto.

Fase 3 (só depois da resposta do Miguel): se quiser colunas físicas em vez de vista, ou os follow-ups a partir da entrega.

## Decisões pendentes

1. **Base das 48 h dos follow-ups:** a entrega (`whatsapp_entregue_em`) ou o envio (`template_enviado_em`)? Hoje o n8n usa o envio. Só a entrega prova receção, mas 13 contactos nunca receberam recibo; usar só a entrega travaria o follow-up a esses.
2. **Vista ou colunas físicas** no portal dele.

## Riscos

- A vista lê `contactos`, que o portal do Miguel também usa: não acrescentar colunas nem triggers à tabela na Fase 1.
- Nenhuma escrita em `oportunidades` (invariante). Migration corrida à mão pelo utilizador, com explicação antes.
- Repo público: sem telefones nem nomes nos testes e docs.

## Testes

Vista: um contacto com template e recibo, um com template sem recibo, um sem template e com conversa, um sem nada. RPC: telefone com 1 canónica, com 2 sem canónica, sem contacto.
