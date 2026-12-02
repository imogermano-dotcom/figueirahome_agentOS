# Voz mais natural: a voz e as pausas entre frases (pedido #25, chamada de 02/12)

> **Plano, nada implementado (02/12/2026).** Só leitura até aqui.

## O que se ouve (feedback do utilizador, 02/12)

1. **Pausa entre as frases**, por exemplo no atendimento (saudação e respostas com mais de uma frase).
2. **A voz é muito conhecida** (as vozes Polly/Azure são as mais usadas em atendimentos automáticos).

## O que o código faz hoje

- `telnyx_api.speak` envia **texto simples** (`payload`, `voice = VOZ_TTS`, `language = pt-PT`) numa única chamada por resposta. A saudação (`saudacao()`) é uma única chamada `speak`.
- `VOZ_TTS` é um segredo do Fly (por omissão `Polly.Ines-Neural`; a nota de 19/10 diz que em produção estava `Azure.pt-PT-RaquelNeural`). Troca-se sem deploy.
- Não há SSML, nem controlo de pausas, ritmo ou tom.

## O que se sabe da Telnyx (documentação)

- Formato da voz: `Provedor.Modelo.Voz` (`Azure.pt-PT-RaquelNeural`, `AWS.Polly...`, `Telnyx.NaturalHD...`).
- **NaturalHD** e **Ultra** listam português **sem variante**: não está confirmado que haja pt-PT; pode soar a brasileiro. Só se sabe com uma frase de teste.
- **ElevenLabs**: aceita a chave do utilizador (`voice_settings.api_key_ref`); a documentação avisa que a latência pode exceder a do Polly/Azure, o que pesa contra os ganhos do streaming.
- **SSML**: confirmado no endpoint da conferência (`payload_type`: `text` por omissão ou `ssml`); **por confirmar no `speak` da chamada** (a lista de valores veio cortada).

## Passos, cada um com OK

1. **Medir onde está a pausa (só leitura).** Dos logs da chamada: tempo entre `call.speak.ended` e o fim da fala da pessoa, e entre o fim de uma resposta e o início da seguinte; ver se a saudação e as respostas com várias frases têm pausas longas por si (da voz) ou por latência nossa. Sem isto não se sabe se a pausa é da voz ou do sistema.
2. **Ler a página do `speak`** da Telnyx e confirmar `payload_type: "ssml"`, as vozes que o aceitam e o limite de caracteres.
3. **Experimentar vozes** (2–3, em chamadas curtas, só trocando `VOZ_TTS`; cada troca escreve num segredo do Fly e precisa de OK): uma outra voz Azure pt-PT (`Duarte`, `Fernanda`), uma NaturalHD/Ultra em português (a confirmar se é pt-PT) e, se o utilizador tiver conta, uma ElevenLabs. Critérios: naturalidade, sotaque pt-PT, latência do início da fala.
4. **SSML, se for suportado:** `speak` passa a mandar `payload_type: "ssml"` com `<break>` curto entre frases e ritmo ligeiramente mais vivo (`<prosody rate>`), só na voz do motor; texto simples fica como recurso se o SSML falhar. Atrás de interruptor (`VOZ_SSML`, vazio = texto simples). Teste: o texto limpo (`limpar_para_voz`) é escapado e as pausas só entram entre frases.
5. **Ajuste do prompt da voz** (frases curtas, pontuação que marque a pausa, números por extenso) só se o passo 1 mostrar que a pausa é da escrita e não da voz.
6. Registo no `CLAUDE.md` (#25) e na nota do Miguel.

## O que NÃO entra

- Falar por frases (a 1.ª frase vai ao TTS antes de o modelo acabar): plano à parte se a latência continuar a incomodar.
- Gravar áudio das chamadas ou voz por assistente (decisões abertas com o Miguel no #25).

## Riscos

- Voz mais natural pode ser **mais lenta a arrancar** (ElevenLabs): trocar só se o ganho de naturalidade compensar a latência já ganha.
- Vozes NaturalHD/Ultra sem pt-PT soam a português do Brasil: um cliente de Figueira da Foz estranha; descarta-se se for o caso.
- SSML mal formado: o `speak` falha e a chamada fica muda. Mitigação: escapar o texto, e cair para texto simples se a Telnyx devolver erro.

Reverter: trocar `VOZ_TTS` de volta; apagar `VOZ_SSML`.
