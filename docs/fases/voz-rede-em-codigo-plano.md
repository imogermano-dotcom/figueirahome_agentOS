# Rede em código para a voz (pedido #25, verificação de 02/12)

> **Plano, nada implementado (02/12/2026).** Escrito antes de código, por regra do projeto. Só leitura até aqui.

## Porquê

A rede do pedido #20 (`engine._escalar_se_precisa`): se a mensagem precisa de uma pessoa e o modelo não registou nada no turno, o motor escala por ele. **Só corre no WhatsApp** (`canal != "whatsapp"` devolve falso), por isso a voz, que usa o mesmo motor desde 26/10, não a tem.

Das 10 chamadas desde a F1 (todas de teste, 27/10 a 06/11): em **V1** («Sim, pode ligar») e **V4** («Sim, o corretor pode me ligar para este número») a pessoa aceitou ser contactada e o modelo só gravou os dados, **sem escalar**: não há tarefa nem email. Nas V3 e V10 a chamada acabou antes de a pessoa responder à oferta (a rede não ajuda: ver Limites). Nas V6, V7, V8 e V9 o modelo escalou sozinho.

## O que muda

1. **`_escalar_se_precisa` passa a valer também para o canal `voz`**, nos 4 assistentes (a voz serve todos, pedido #25; no WhatsApp continua só a Matilde e a Maria). Mesma lógica e mesmos motivos; `escalar_para_humano` já funciona na voz (V6 a V9).
2. **Decidir antes, executar depois.** Na voz o motor devolve a frase logo e deixa o registo para a seguir (`diferir`, F1.1). A decisão (`precisa_de_pessoa` ou `aceitou_contacto`) é só texto e não custa nada; **a tarefa e o email correm no fim do turno** (`diferir`), nunca à frente da resposta, para não somar segundos de silêncio ao telefone.
3. **Se a pessoa aceitou e o modelo repetiu a pergunta**, a frase passa a ser a de escalada (`_RESPOSTA_ESCALADA`), como no WhatsApp (C6).
4. **Ajustes só para a voz**, porque o telefone fala de maneira diferente do texto:
   - a oferta de contacto da voz («**um consultor pode ligar-lhe para este mesmo número?**») não bate na `_OFERTA_DE_CONTACTO` de hoje, que só conhece «quer que o consultor contacte»: acrescentar-lhe esta forma (serve também ao WhatsApp);
   - o «sim» curto aceita até **60 caracteres** na voz (30 no texto): «Sim, o corretor pode me ligar para este número» tem 46 e a transcrição junta frases;
   - **«robô» sozinho não escala na voz.** A saudação diz que é uma assistente virtual e quem liga pergunta «é um robô?»; isso não é pedido de pessoa e mandava um email «URGENTE» a cada chamada (os outros pedidos de falar com alguém continuam a escalar).
5. **Registo:** `tools_detalhe` com `origem: codigo` (como no WhatsApp) e `logger.info` com o motivo, para se contar quantas vezes a rede apanha o que o modelo falhou.

## O que NÃO cobre

- Chamada que termina **sem** a pessoa responder à oferta (V3, V10): sem resposta não há pedido. Fica para a «desistência»: depois de 3 repetições o agente desliga sem registo (V4, V5); tratá-lo é outra decisão (escalar sempre que há interesse e a chamada acaba, ou só registar).
- A voz afirmar factos que não pesquisou (V10): é o ponto 3 da verificação, plano à parte (pesquisa por voz, F2).
- Latência dos turnos com ferramenta (7 a 8,6 s): plano à parte, precisa de uma chamada de medição.

## Testes (antes de código)

Transcrições das V1 e V4 (com o texto de hoje, sem dados pessoais): a rede escala. «Sim, pode ligar» à oferta da voz escala; «sim» a outra pergunta não. «Sim» curto depois de o modelo ter chamado `escalar_para_humano` não escala outra vez. «É um robô?» na voz não escala e no WhatsApp mantém o comportamento de hoje. «Quero falar com um consultor» na voz escala. A escalada na voz vai para `diferir` e não atrasa a frase. Falha da ferramenta não levanta. Os testes existentes da rede do WhatsApp continuam a passar.

## Riscos

- **Falso positivo:** um «sim» curto a uma pergunta que não era a oferta de contacto. A condição é apertada (a última frase da assistente tem de ter a oferta) e o dedup de «um aviso por pessoa em 24 h» já protege a consultora de repetições.
- **Duas tarefas** se o modelo escalar no turno a seguir: a rede só corre se o modelo não registou **neste** turno; o dedup de 24 h apanha o resto.
- Sem ensaio com o modelo real: a rede é código determinístico; o que o modelo diz continua por ver numa chamada real.

## Passos, cada um com OK

1. Este plano (aprovar ou ajustar).
2. Código e testes, `pytest` completo; sem commit.
3. Commit e push; deploy da `figueirahome-agentos`.
4. **Chamada de teste tua** (ligas e aceitas o contacto): ver a tarefa e o email, e o `tools_detalhe` com `origem: codigo` se o modelo falhar.
5. Registo no `CLAUDE.md` (linha do #25) e na nota do Miguel.

Reverter: reverter o commit. Nenhum interruptor novo: a rede só escala quando o modelo não o fez, e o WhatsApp não muda.
