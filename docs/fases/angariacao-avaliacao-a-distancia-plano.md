# Angariação: avaliação à distância (pedido #61, 04/12/2026)

> **Passo 1 em curso (prompt + tool, sem migration, sem fotos).** Os passos 2 e 3 só com OK expresso.

## Porquê

03/12: um proprietário escreveu «Quero vender» (apartamento em Buarcos, ainda não à venda), disse «só quero ter uma ideia» e recusou a visita. A Bárbara insistiu na visita (passo 3 do prompt) e, ao «Não» seguinte, chamou `encerrar_lead` (bloco «ENGANO OU DESINTERESSE»). A lead perdeu-se: `nao_contactar_em` marcado, conversa fechada.

Causa: o prompt só conhece dois desfechos (visita ou desinteresse) e a descrição de `encerrar_lead` não separa «não quero visita» de «não quero vender».

## Regra (do Miguel, #61)

1. Recusar a visita ou o contacto por telefone **não** é recusar a lead, nem motivo para `encerrar_lead`.
2. A Bárbara passa à recolha dos dados do imóvel, uma pergunta de cada vez: morada completa, porta, andar e fração, tipologia e área, garagem, varandas, estado (renovado / bom / precisa de obras).
3. Pergunta se prefere receber o valor por email ou WhatsApp (se email, pede o endereço).
4. Explica que recebe um valor indicativo, com intervalo largo, porque não houve visita. **Nunca diz um número**: a regra «Nunca estimes um valor» mantém-se, quem devolve o valor é a equipa.
5. Os dados chegam à equipa pela tarefa e pelo email (bloco «Imóvel a angariar», #20), com a marca «avaliação à distância» e o canal.
6. `encerrar_lead` só com recusa explícita («não quero vender», «não me contactem», #49).

## Passo 1 — o que se faz (só código e texto; sem migration, sem deploy sem OK)

- `assistants.py` `_PROMPT_A4`: o passo 3 passa a ter 3 saídas (visita / só uma ideia do valor / não quer vender); secção nova «SÓ UMA IDEIA DO VALOR (SEM VISITA)»; o bloco «ENGANO OU DESINTERESSE» diz que não à visita não é desinteresse; «COMISSÃO E VALORES» diz que o valor indicativo vem da equipa.
- `tools.py` `encerrar_lead`: a descrição diz que recusar visita ou telefone não é `sem_interesse`.
- `tools.py` `escalar_para_humano` (campos opcionais, só angariação): `detalhes_imovel` (texto livre: porta, andar/fração, tipologia/área, garagem, varandas, estado), `canal_valor` (`email` | `whatsapp`), `email_valor`. Motivo fixo `avaliação à distância`.
- `_bloco_imovel_a_angariar`: leva os detalhes e, na avaliação à distância, a linha «Avaliação à distância: sem visita — devolver valor indicativo com intervalo largo por <canal>». O rodapé do email («O consultor entra em contacto directamente») e a instrução devolvida ao modelo mudam nesse motivo: o cliente recebe o valor, não uma chamada.
- A informação que chega depois (mais dados, fotos por outro canal) usa o caminho já existente de atualização da escalada (mesmo motivo).
- Testes: esquema da tool, bloco e rodapé, instrução devolvida, textos-chave do prompt e da descrição de `encerrar_lead`. Ensaio com o modelo real sobre a conversa de 03/12 (esperado: 0 `encerrar_lead`, passa à recolha) e os controlos «não quero vender» / «não me contactem» (têm de encerrar).

## Fora do passo 1

- **Fotos.** O WhatsApp só lê texto (#10, `webhook.py`): a Bárbara não as pede no chat. Se as instruções adicionais da Bárbara (`agente_config`, não o repo público) trouxerem um endereço ou número para as fotos, diz-o; sem isso, a escalada diz «fotos por pedir». Passo 2 (decisão do Miguel): ou continua por esse canal, ou o backend descarrega a imagem pela Graph API para um bucket privado do Supabase.
- **Marca persistente no contacto** (coluna ou tabela nova, migration pelo utilizador): passo 3, só se a tarefa/email não chegarem.
- **Follow-up «só para o que falta»**: o follow-up de angariação (n8n, 24 h e 72 h) é genérico e fica como está.
- **Recuperar a lead de 03/12**: escrita em produção (limpar `nao_contactar_em`), só com OK; ou o Miguel contacta à mão.

## Riscos

- O modelo continuar a ler «não» como desinteresse: o ensaio com o modelo real decide; se falhar, regra em código (`encerrar_lead` da Bárbara só com recusa explícita na última mensagem).
- Escalar cedo demais: a tarefa nasce quando há canal e o essencial do imóvel; o resto entra como atualização.
- A Bárbara dar um intervalo de valores: a regra mantém-se e o ensaio verifica-o.

Reverter: reverter o commit; nenhuma migration nem segredo envolvidos.

## Resultado do passo 1 (04/12, por deployar)

- Testes: 1310 passam (6 novos em `test_escalar_aviso.py`).
- Ensaio com o modelo real (Sonnet 4.6, 8 amostras por cenário, conversa de 03/12 como histórico): «só quero ter uma ideia, não quero visita» → 0/8 `encerrar_lead`, 0/8 insistem na visita, 0/8 dão valor, passa à recolha (morada, porta…). «Não» à pergunta antiga da visita → 0/8 encerram. «Estou no estrangeiro, não me liguem, quanto vale?» → 0/8 encerram, 0/8 dão valor. Controlos: «Afinal não quero vender» e «Não me contactem mais» → 8/8 encerram.
- Fluxo completo (4 amostras, respostas ordenadas): `guardar_dados_cliente` + `escalar_para_humano` com `motivo="avaliação à distância"`, `canal_valor="email"`, `email_valor`, `detalhes_imovel` e `zona_imovel`; a despedida confirma que o valor chega ao email, sem número nem chamada. O nome tem de estar na conversa (no WhatsApp vem do perfil).
- Por ver com uma conversa real.
