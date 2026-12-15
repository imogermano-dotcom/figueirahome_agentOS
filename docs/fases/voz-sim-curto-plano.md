# Voz: o «sim» sozinho perde-se — plano

Data: 15/12/2026. Origem: chamada de teste do Miguel (A4, venda), 13:11 UTC.

## Problema

Depois de «Quer que um consultor entre em contacto…?» passaram 42 s até à resposta seguinte, que veio em
frase longa («Pode ligar para este número»). Não há nenhuma resposta intermédia no histórico: o «sim» foi
perdido antes de chegar ao motor. Nas 13 chamadas desde 25/11, as respostas à oferta de contacto
demoram 15–34 s e vêm quase sempre em frase longa («Sim, pode ligar», «Sim, já»). O doc
`voz-telnyx-resumo.md` já dizia: respostas curtas falham ~1 em 3.

Não se prova a causa: os registos do VAD e do STT só vão para o log do Fly, que guarda minutos
(os da chamada de hoje já não existem).

## Causa provável

`vad.MIN_FALA_MS = 150`. Um «sim» ao telefone tem pouca energia (o «s» e o «m» ficam abaixo do limiar, que
sobe até 1000), pelo que o tempo acima do limiar pode ficar abaixo de 150 ms. O detetor descarta a frase por
«curta», o motor nunca a vê e a chamada fica calada até ao «Está aí?» (8 s).

Outras causas possíveis, que também não deixam rasto: o Whisper devolve vazio duas vezes; o filtro de
alucinações apanha a resposta curta.

## Passo 1 — medir

Cada fala perdida fica em `agente_sync_log`, `tipo = 'voz_stt_descarte'`, `origem = 'voz'`, com
`resumo = {motivo, fala_ms, pico, media, limiar}`. Sem texto, sem telefone, sem id de chamada.

Motivos: `curta` (VAD, abaixo de `MIN_FALA_MS`) e `stt_vazio` (o STT devolveu vazio ou filtrou uma alucinação).
Nunca levanta e nunca bloqueia o turno (tarefa solta, como `stt._comparacoes`).

## Passo 2 — corrigir

- `MIN_FALA_MS` 150 → 80. Um estalido de 80–150 ms passa a ir ao Whisper, que o devolve vazio
  (já tratado: «Desculpe, não percebi») ou filtrado como alucinação.
- Sem prolongamento por «hangover» nesta fase: só se o passo 1 mostrar frases cortadas no «m» final.
  (ponytail: constante única; subir de novo se os estalidos gerarem muitos `stt_vazio`.)

Reversão: `MIN_FALA_MS = 150`.

## O que não muda

Limiar adaptativo, fim de frase a 550 ms, pré-roll, cauda de 250 ms, retentativa do STT a 16 kHz, rede em
código do «sim» à oferta de contacto.

## Testes

- O estalido de 100 ms deixa de ser descartado: passa a 60 ms (3 blocos).
- Uma fala de 100 ms fecha frase.
- Descarte por curta e STT vazio chamam o registo, com os motivos certos; os testes do WebSocket
  substituem o registo para nunca escreverem na base.

## Deploy e medição

Só fora de uma chamada. Depois do deploy, o Miguel faz uma chamada de teste e diz «sim» sozinho umas 5 vezes
à oferta de contacto. Ler `voz_stt_descarte` e os intervalos pergunta→resposta em `agente_conversas`.
Critério: nenhum intervalo acima de ~10 s e 0 `curta` em respostas de «sim».

## Resultado da chamada de teste (15/12, 14:07) e passo seguinte

- O «Sim.» sozinho foi entendido (6 s) e não houve nenhum descarte `curta`: a correção do VAD funcionou.
- Um `stt_vazio`: palavra de 200 ms com muita energia (pico 14878) que o Whisper devolveu vazia à 1.ª e à 2.ª.
- A frase dita antes da ferramenta saiu «Fico a aguardar — um momento.», contra a regra do prompt.

Alterações:
- `stt.transcribe`: 3.ª tentativa com 1 s de silêncio de cada lado, só se as duas primeiras vierem vazias.
- `claude_agent.limpar_para_voz`: retira, em código, as frases com «fico a aguardar/registar», «um momento», «já registo»
  e «aguarde» (se só houver enchimento, mantém o texto). Reversão: apagar `_ENCHIMENTO`.

## Estado final (15/12, 2.ª chamada de teste, 14:18)

- Em produção (agentos v319): `MIN_FALA_MS` 80, 3.ª tentativa do STT, filtro do enchimento, registo `voz_stt_descarte`.
- 0 descartes `curta`; o enchimento «Fico a registar» já não é dito. 2 `stt_vazio` em áudio claro (0,6 e 0,9 s): o modelo
  principal devolve vazio nas 3 tentativas; a assistente pede para repetir (~7 s, antes 15–42 s).
- Decisão: deixar assim. Alternativa não feita: `gpt-4o-mini-transcribe` como 4.ª tentativa só em respostas <0,7 s
  (acertou o «Sim.» perdido, mas erra muito noutras frases e arrisca texto errado em vez de «não percebi»).
- Reabrir se `voz_stt_descarte` mostrar `stt_vazio` frequente em respostas de «sim».

## Fase 2 — palavras isoladas (3.ª chamada de teste, 15/12, 14:27)

9 `stt_vazio` em ~20 turnos: 5 «não» curtos seguidos (160–240 ms) sem resposta, que custaram ~60 s, e 2 «sim» de 220 e
280 ms. Energia boa (pico 12 000–19 000): não é o VAD, é o modelo principal a devolver vazio em palavras isoladas, nas
3 tentativas. Frases de 2+ palavras passaram sempre. Nos casos lidos, o `gpt-4o-mini-transcribe` e o `whisper-1`
acertaram («Sim.», «Não, não.») mas noutros turnos alucinam («Hum.», «Fim.», «Bom dia.»).

Alteração (`stt.py`): se o principal devolver vazio nas 3 tentativas, pede-se o mesmo áudio ao `gpt-4o-mini-transcribe` e
ao `whisper-1` e só se aceita o texto se:
1. for uma resposta curta de lista fechada (≤3 palavras, todas em: sim, não, ok, okay, certo, claro, pode, obrigado,
   obrigada, exato, correto, pois, isso, talvez), ou
2. os dois modelos concordarem (iguais sem maiúsculas nem pontuação), não vazios e sem alucinação conhecida.

Qualquer outra coisa continua vazia (a assistente pede para repetir). Custo: 2 chamadas extra de STT só nos turnos que
hoje falham. Reversão: apagar `_fallback_curto` e a chamada em `transcribe`.

Testes: escolha (lista fechada, concordância, alucinações recusadas, discordância) e o encadeamento em `transcribe`.
Medição depois do deploy: nova chamada com «sim»/«não» isolados; ver `voz_stt_descarte` e as linhas «STT fallback» no log.
