# Voz: quem diz «quero vender» — plano

Data: 20/12/2026. Origem: verificação diária de 19/12, chamada C3 (A1, canal voz). Estado: **plano, sem código**.

## O problema

Na chamada C3 a pessoa disse «Quero comprar uma casa» e, logo a seguir, «Quero vender». A Matilde respondeu «Pode dizer-me a zona e o tipo de imóvel que quer vender?» e seguiu com as perguntas de compra. Nos 4 turnos da chamada `tools_usadas` ficou vazio: nem `guardar_dados_cliente`, nem `escalar_para_humano`. Se a pessoa tivesse desligado, a equipa de angariação nunca saberia que havia um vendedor.

## Porquê (causa)

1. **A passagem entre assistentes não existe na voz.** `engine._CANAL_PASSAGEM = ("whatsapp", "site")` ("na voz a passagem fica fora desta fase") e `tools._TOOLS_DE_VOZ` só tem `guardar_dados_cliente`, `pedir_visita`, `escalar_para_humano`, `encerrar_lead`. Não há `passar_para`.
2. **`_INSTRUCAO_VOZ` não diz nada sobre quem quer vender.** O modelo improvisa, e como está no papel de compra continua nele.
3. **A rede em código não cobre a venda.** `_escalar_se_precisa` usa `guards.precisa_de_pessoa` (propostas, reclamações, falar com alguém, proprietário...). `guards.quer_passar_para` (que já deteta «quero vender») só corre no ramo da passagem, que a voz não usa.

## Opções

- **A. Passagem completa à Bárbara na voz.** O motor repete o turno do zero com o novo assistente (`_responder_sem_lock(..., agente=destino, passagem_de=agente)`). Na voz, `VOZ_STREAMING=1` faz a frase sair antes de a ferramenta correr: haveria duas respostas seguidas, ou a latência do turno a dobrar. Mexe no motor, na voz e nos testes de ambos. Risco alto.
- **B. Escalar como venda, sem passagem (recomendada).** A Matilde recolhe zona, tipo e nome e escala com o motivo «quer vender ou avaliar o imóvel». Reutiliza peças que já existem e já foram provadas em chamada real: `escalar_para_humano`, a rede `_escalar_se_precisa` e a regra de uma tarefa por chamada (a 2.ª escalada atualiza a pendente).

Escolha: **B**. Na voz o objetivo é pôr um consultor a ligar à pessoa, e a B consegue-o. A passagem só compensa se se quiser a conversa de angariação completa por telefone, e isso fica para outra fase.

## O que muda (opção B)

### 1. Instrução de voz (`engine._INSTRUCAO_VOZ`)
Uma frase nova: se a pessoa diz que quer vender, arrendar o seu imóvel ou saber quanto vale, deixa de falar de compra; pergunta, uma de cada vez, o tipo de imóvel, a zona e o nome; pergunta se um consultor pode ligar para este número; chama `escalar_para_humano` com o motivo «quer vender ou avaliar o imóvel» e o resumo com os dados. Quem quer vender **e** comprar: mesmo caminho, com a compra no resumo («também procura comprar»), tal como na Bárbara.

### 2. Rede em código (`engine._escalar_se_precisa` + `guards`)
Para o canal `voz`, nos assistentes A1, A2 e A3: se `guards.quer_passar_para(mensagem) == "vender_ou_avaliar"` e o modelo não registou nada no turno, escala com o motivo «quer vender ou avaliar o imóvel» e a mensagem tal e qual no resumo. Não se cria regex nova: usa-se `_QUER_VENDER`/`_NAO_VENDER`, já ensaiadas no WhatsApp. A Bárbara (A4) fica de fora: vender é o seu papel e o prompt dela já escala.

Como a regra é «uma chamada = uma tarefa», a escalada da rede (feita ao primeiro «quero vender») é depois **atualizada** pela escalada final do modelo, já com zona, tipo e nome.

### 3. Testes
- `test_precisa_de_pessoa.py` (ou ficheiro novo ao lado): «Quero vender» / «Quero comprar» + «Quero vender» na voz escalam com o motivo certo; só comprar não escala; «não quero vender» não escala; A4 não escala pela rede; com `escalar_para_humano` já usado no turno a rede não repete.
- Caso C3 reproduzido (as duas frases em sequência) com o modelo simulado, a confirmar a 1 tarefa e 1 atualização.
- Ensaio com o modelo real (como nos planos anteriores da voz): 5–10 frases de venda na voz, contar quantas chamam a ferramenta sem a rede.

## O que fica de fora
- Passagem à Bárbara por voz (opção A).
- Avaliação de valores por telefone (a instrução de voz já proíbe comentar preços).
- Qualquer alteração a prompts de `agente_config` (ver fase 2).

## Risco e reversão
Baixo. Duas frases de texto e uma condição na rede, sem mexer no motor da passagem. Reverter = repor o texto e a condição. Sem migration, sem segredo novo. **Deploy nunca durante uma chamada** (confirmar `get_calls` ativas antes).

## Verificação depois do deploy
- Chamada de teste a dizer «quero vender» (e «quero comprar e vender»): 1 tarefa de escalada «URGENTE — … vender ou avaliar», 1 email, `tools_usadas` preenchido.
- `verificacao-diaria`: procurar chamadas de voz com «vender» no texto e sem escalada.

## Fase 2 (a analisar a seguir): conhecimento das assistentes

Pedido do utilizador: perceber se as assistentes conseguem qualificar a lead/contacto com o conhecimento e contexto que têm, e se é preciso mudar ou acrescentar. A analisar **depois** da opção B, só leitura:

1. **O que a Bárbara pede a um vendedor** (`_PROMPT_A4` / `agente_config`): tipo, zona, outra agência, motivo, prazo, avaliação à distância (#61). Comparar com o que uma consultora precisa para ligar (zona, tipo, estado, prazo, nome, contacto).
2. **O que a Matilde (A1) sabe de venda**: hoje só tem a regra de passar. Na voz, com a B, decide-se que perguntas mínimas faz (zona, tipo, nome) e se isso chega.
3. **Voz vs. WhatsApp**: na voz só há 4 ferramentas e respostas até 25 palavras; ver que dados a Bárbara recolhe por WhatsApp que na voz se perdem (por exemplo `tipo_imovel`/`zona_imovel`/`outra_agencia`, que só `guardar_dados_cliente` da Bárbara grava).
4. **Qualificação**: o que conta como «vendedor qualificado» para a escalada (bloco «Imóvel a angariar») e se a escalada da voz o preenche.
5. **Contexto de `contactos`**: a Bárbara ainda não recebe o contexto de `contactos` que a Inês já tem (`engine._contexto_recrutamento`, `tipo_contacto='vendedor'`; próximo passo 1 do CLAUDE.md).

Saída da fase 2: lista curta de lacunas, com a proposta (acrescentar ao prompt, mudar a KB, ou dados de contexto) e o que se pode ensaiar com o modelo real. Nada se altera em `agente_config` sem confirmação.

### Resultado da análise (20/12, só leitura)

O que a Bárbara pede (`_PROMPT_A4`, em código; a linha em `agente_config` só tem tom e a regra da comissão): tipo, zona/morada, outra agência (ou particular), confirmação explícita para a visita, nome; na avaliação à distância ainda porta, andar e fração, tipologia e área, garagem, varandas, estado, e o canal do valor. O que a consultora vê é o bloco «Imóvel a angariar».

Lacunas encontradas:

1. **A Matilde não sabe nada de venda.** O prompt dela (A1, ~39 mil caracteres) não tem nenhuma regra para quem quer vender. A única referência é uma pergunta de perfil a compradores («tem algum imóvel para vender ou arrendar?»), que pode até provocar o «quero vender» e a deixa sem destino. A regra de passar vive no motor (`_INSTRUCAO_PASSAGEM`) e só entra em WhatsApp e site. Na voz entra só o que a B acrescentar.
2. **Na voz a escalada seguinte perde os campos do imóvel.** Com a regra «uma chamada = uma tarefa», a 2.ª escalada vai para o ramo de atualização de `_escalar_para_humano`, que só acrescenta o `resumo` (e «também procura comprar»). `tipo_imovel`, `zona_imovel` e `outra_agencia` só entram no bloco «Imóvel a angariar» na 1.ª escalada. Com a B (rede primeiro, modelo depois) os dados do imóvel chegariam à consultora só se o modelo os pusesse no resumo. **Correção necessária na B:** ou a atualização leva o bloco, ou a instrução de voz manda pôr tipo, zona e nome no resumo.
3. **A atualização também não grava o nome** (`find_or_create_cliente` está depois do ramo de atualização). O nome tem de ir por `guardar_dados_cliente`, que a voz já tem.
4. **A voz pede muito para o telefone.** A Bárbara faz 3 perguntas num bloco e depois pede confirmação; a voz faz uma pergunta de cada vez, com 25 palavras no máximo. Mínimo viável por telefone: o que quer vender e onde, o nome, e se um consultor pode ligar. «Outra agência» e os detalhes ficam para o consultor, em vez de alongar a chamada.
5. **Não é necessário nada de novo na KB para qualificar.** A qualificação de um vendedor é curta (tipo, zona, contacto) e a avaliação de valor é proibida em todas as assistentes. O que falta é regra de comportamento, não conhecimento.
6. **Contexto de `contactos`** (próximo passo 1 do CLAUDE.md): só faz diferença no WhatsApp, onde a Bárbara recebe a pessoa por template. Na voz não se aplica.
7. **Uma linha em `agente_config` com a chave `voz`** («recolhe o nome, o tipo de interesse (comprar, arrendar, vender)…») é do agente de voz antigo. Não confirmei que o motor a leia com `VOZ_COMO_CANAL=1`; confirmar antes de mexer em instruções de voz para não haver duas fontes.

Proposta para a B, em consequência: (a) a instrução de voz fixa as 3 perguntas mínimas e manda pôr tipo, zona, nome e «também compra» no resumo; (b) a atualização de uma escalada passa a levar o bloco «Imóvel a angariar» quando o pedido o traz (mudança pequena em `tools.py`); (c) nenhuma alteração a `agente_config` nem à KB; (d) verificar o ponto 7.
