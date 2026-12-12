# Voz: testar a Telnyx Ultra (pedido #25, 03/12/2026)

> **Estado (12/12/2026): feito.** A Telnyx Ultra (voz Beatriz, escolhida a 04/12 contra a Isabel) está em produção em `VOZ_TTS`; o `voice_settings`/`VOZ_VELOCIDADE` não foi preciso. Antes: Azure `pt-PT-RaquelNeural` (para reverter). O texto abaixo é o plano original.
> Só leitura até ao OK de cada passo.

## Porquê

Chamadas de 02/12: a voz (Polly Inês, Azure Raquel/Duarte) soa «muito usada» e as pausas entre frases não mudam com SSML (`<break>` aceite pela Telnyx mas inaudível, `VOZ_SSML` ficou desligado). Não há conta ElevenLabs. A Ultra é a voz da própria Telnyx, usa a mesma chamada `speak` e promete ritmo controlável (`voice_settings.voice_speed`, 0.6–1.5).

## O que se sabe (documentação, por confirmar em teste)

- Formato da voz: `Provedor.Modelo.Voz`; a Ultra seria `Telnyx.Ultra.<VozId>`.
- A lista da Ultra mostra **português sem confirmar pt-PT**: pode soar a brasileiro. Só uma frase de teste diz.
- `voice_speed` 0.6–1.5 é o único controlo de ritmo; pausas entre frases só pela pontuação do texto (SSML não está confirmado nesta voz).
- Custo e latência de arranque da fala: desconhecidos, medir.
- Telnyx aceita voz inválida com 200 e falha depois (`call.speak.failed`): já está tratado (repete em texto simples com `Polly.Ines-Neural`), por isso uma voz errada não deixa a chamada muda, mas gasta um turno.

## Passos, cada um com o seu OK

1. **Só leitura: listar as vozes.** Ler a lista de vozes da Telnyx (endpoint de vozes TTS da conta, com a chave que já está no `.env`) e filtrar `Ultra` e português. Saída: ids exatos e idioma de cada uma. Nada se escreve. Se a lista não trouxer pt-PT, o plano pára aqui e a decisão volta a ti (só sobra mudar de Azure para outra voz Azure ou texto).
2. **Teste sem chamada real, sem custo de produção:** frase curta a uma só chamada de teste (o teu telemóvel) com `speak` direto e `voz_tts` da Ultra escolhida, script fora do repo. Ouves 2–3 vozes pt na mesma chamada; escolhes ou descartas. Criterios: soa a pt-PT, naturalidade, pausa entre frases, tempo até começar a falar.
3. **Código (só se o passo 2 for bom), atrás de interruptor:**
   - `speak` passa `voice_settings` (`voice_speed`) quando a voz é Ultra; segredo novo `VOZ_VELOCIDADE` (vazio = omite, voz normal).
   - `_VOZ_SEGURA` fica `Polly.Ines-Neural` (recurso do `call.speak.failed`, sem `voice_settings`).
   - Testes: `voice_settings` só em Ultra, omitido nas outras vozes; recurso mantém-se.
4. **Produção:** `VOZ_TTS` = voz Ultra escolhida (+ `VOZ_VELOCIDADE` se fizer falta), precisa de OK; uma chamada tua de ~1 min; medir no log o tempo até `call.speak.started` contra os ~1 s atuais.
5. **Registo:** `CLAUDE.md` (#25, na linha da voz) e nota do Miguel, com a voz escolhida e o que ele deve dizer sobre ela.

## O que NÃO entra

- ElevenLabs (sem conta). Voz por assistente. Gravação de chamadas. Falar por frases (TTS parcial): plano à parte se a latência voltar a incomodar.
- Mexer no texto da resposta (prompt) para criar pausas: só se o passo 2 mostrar que a voz Ultra não tem pausa e o texto a puder fazer.

## Riscos

- Sem pt-PT na Ultra: descarta-se, nada ficou alterado.
- Arranque da fala mais lento que Polly/Azure: cancela o ganho do streaming (3 s → 1,4 s). Critério de corte no passo 4: se o início da fala passar de ~1,5 s, volta-se à voz anterior.
- Custo por minuto superior: ver a tabela de preços da Telnyx antes do passo 4 e dizer-te o número.

Reverter: `VOZ_TTS=Azure.pt-PT-RaquelNeural` e apagar `VOZ_VELOCIDADE`, sem deploy.
