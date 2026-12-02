# Voz mais fluida (pedido #25, chamada de 02/12)

> **Plano, nada implementado (02/12/2026).** Só leitura até aqui.

## Medição (chamada de teste de 02/12, logs do Fly)

Tempo por turno, do fim da fala da pessoa ao início da resposta:

| Etapa | Tempo | Onde |
|---|---|---|
| Silêncio até dar a frase por acabada | ~0,45–0,7 s | `vad.FIM_DE_FRASE_MS = 700` (menos a cauda de 250 ms que segue com a frase) |
| STT (OpenAI) | 0,4–1,0 s | `stt.transcribe` |
| Modelo | **1,1 s** sem ferramenta, **3,1–3,6 s** com `guardar_dados_cliente`/`escalar` | `engine.responder`, `client.post` sem streaming |
| TTS da Telnyx a arrancar | não medido (~0,5 s?) | `telnyx_api.speak` |

Total sentido: 2,5 a 6 s. **O gargalo é o modelo nos turnos com ferramenta:** o motor espera pela resposta inteira, incluindo o JSON do `tool_use`, antes de devolver a frase. A F1.1 já deixa o registo para depois da frase, mas a frase só chega quando a resposta completa chega (`engine.py`, ramo `stop_reason == "tool_use"` com `diferir`). São ~2 s de silêncio em quase todos os turnos a partir do orçamento.

## O que muda

### 1. Streaming do modelo na voz (o ganho grande)

Só no canal `voz` (WhatsApp, painel e site não mudam). Pedido com `"stream": true` e leitura dos eventos SSE:

- O bloco de **texto** completa-se antes do `tool_use` (o modelo escreve a frase e depois chama a ferramenta). Quando o bloco seguinte arranca como `tool_use` e o nome está na lista `_TOOLS_DIFERIVEIS_NA_VOZ`, o motor **devolve a frase logo** e o resto do fluxo (o JSON da ferramenta) é lido em segundo plano, entrando em `diferir` como hoje (`_registar`). A frase deixa de esperar pelos tokens da ferramenta.
- Se o 2.º bloco for uma ferramenta **não** diferível (ex.: `pedir_visita`, que pode recusar), o fluxo continua como hoje: lê até ao fim, executa, 2.ª chamada.
- Se a resposta for só texto (`end_turn`), nada muda: a frase completa-se e devolve-se (sem ganho; o texto já é rápido, ~1,1 s).
- `usage` (tokens, cache) vem em `message_start` e `message_delta`; o custo e o `agente_interacoes` mantêm os mesmos campos. `latencia_ms` passa a medir até à frase devolvida; acrescenta-se ao log «Claude (X s)» o tempo até à 1.ª frase.
- **Falha do stream antes da 1.ª frase** (erro de rede, evento estranho): cai para o pedido sem streaming, como hoje. Depois da frase já devolvida, falha na leitura da ferramenta regista-se (`logger.exception`) e a ferramenta não corre; a pessoa já ouviu a resposta.
- Interruptor `VOZ_STREAMING` (vazio = desligado, comportamento atual). Reverter = apagar o segredo, sem deploy.

Ganho estimado: turnos com ferramenta de ~3,3 s para ~1,2 s.

### 2. Pausa de fim de frase de 700 para ~500 ms

`vad.FIM_DE_FRASE_MS`. Uma constante, mas o risco é cortar a pessoa a meio de uma pausa para pensar (vimos frases curtas e números ditos devagar). Ganho ~0,2 s por turno. Começa a 550 e só desce com chamadas reais que o permitam.

## O que NÃO entra

- Falar por frases (enviar a 1.ª frase ao TTS antes de o modelo acabar a 2.ª): ganho nos turnos só de texto, mas exige várias chamadas `speak` seguidas e controlo do `is_speaking`; plano à parte se a medição depois disto ainda for má.
- Modelo mais pequeno na voz, gravar os dados só no fim, STT diferente: não medidos; só se 1 e 2 não chegarem.
- Dedup da 2.ª tarefa de escalada na mesma chamada (visto a 02/12): assunto à parte.

## Testes (antes de código)

Fluxo SSE simulado (`httpx.MockTransport`): texto + `tool_use` diferível → devolve a frase antes de o JSON da ferramenta acabar e a ferramenta corre depois (`esperar_diferidos`); texto + ferramenta não diferível → continua e faz a 2.ª chamada; só texto → igual a hoje; erro antes da 1.ª frase → cai para o pedido normal; `usage` somado de `message_start` + `message_delta`; interruptor desligado → caminho antigo. Os testes existentes da voz e do WhatsApp têm de continuar a passar.

## Riscos

- O fim do stream corre depois de a frase sair; o bloqueio da conversa (`diferir`) tem de continuar seguro como na F1.1 (a ferramenta e a gravação do turno correm antes de o turno seguinte começar). Cobre-se com um teste de ordem.
- Eventos SSE novos ou ordem inesperada: cai para o pedido normal.
- Sem ensaio com o modelo real: o que se mede é uma chamada de teste tua.

## Passos, cada um com OK

1. Este plano (aprovar ou ajustar).
2. Código e testes (streaming atrás de `VOZ_STREAMING`; pausa a 550 ms), `pytest` completo; sem commit.
3. Commit e push; deploy da `figueirahome-agentos`; ligar `VOZ_STREAMING=1` no Fly.
4. Chamada de teste tua; medir nos logs o tempo até à 1.ª frase por turno, comparar com os 3,1–3,6 s.
5. Registo no `CLAUDE.md` (linha do #25) e na nota do Miguel.

Reverter: apagar `VOZ_STREAMING` (streaming) ou reverter o commit (pausa).
