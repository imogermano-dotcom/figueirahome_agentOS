# API do eGO CRM — procedimento e armadilhas

Conhecimento geral da API, válido para qualquer cliente com eGO. Dados de cada
agência (ids, contagens, contactos) ficam no `README.md` do cliente, nunca aqui.

Fonte: testes de leitura e escritas de teste (entidades, leads, oportunidades,
permissões e eliminações), feitos de 2026-10-14 a 2026-10-22 na agência de outro
cliente. Estado em 2026-10-22; as secções mais antigas não foram retestadas.

- Especificação (OpenAPI, 806 operações): `references/ego/api-1.json`
- Base URL: `https://api.egocrm.com`
- Autenticação: Bearer JWT, validade de 24 horas.

## Antes de começar

- Credenciais num `.env` da pasta do cliente (gitignored): `EGO_BASE_URL`,
  `EGO_USERNAME`, `EGO_PASSWORD`, `EGO_APPLICATION_ID`. Não escrever a password
  no chat nem em ficheiros versionados.
- Cada agência tem o seu `applicationId`. Usar só o da agência do cliente em
  causa; o login pode listar outras agências a que o utilizador tem acesso.
- Primeiro só leituras (`Get*`, `List*`). Escritas só com ordem expressa do dono do projeto.

## Login (dois passos)

1. `POST /authentication/Authentication/Login` com `{username, password}`.
   Devolve `applicationsAvailable` (agências) e um token ainda sem agência.
2. `GET /authentication/Authentication/LoginToApplication?applicationId=X`
   devolve o token já preso à agência. Usar este.

## Armadilhas já encontradas

- **Cloudflare:** o User-Agent por omissão do Python dá 403 (erro 1010).
  Enviar um User-Agent de browser. Também nos nós HTTP do n8n.
- **`applicationId` na query:** as listagens POST (`ListLeadByPage`,
  `ListOpportunityByPage`, `ListRealestateByPage`) levam `?applicationId=X`.
  Sem isso, `ListLeadByPage` dá 400. Corpo `{}` devolve tudo.
- **`GetEmployee`:** precisa de `?securityUserId=...&applicationId=...`. Sem
  `securityUserId` dá 404.
- **Listagens POST de entidades** (`ListEntityByPage`, `...FastSearch`) deram 401
  mesmo com permissão `entity/list`. Funciona
  `GET /entity/Entity/ListEntityByApplication?applicationId=X`, que devolve todas.
  Causa do 401 por apurar.
- **Git Bash no Windows:** argumentos que começam por `/` são convertidos em
  caminhos do Windows. Usar `MSYS_NO_PATHCONV=1`.
- **Python:** `python -I` ignora `PYTHONIOENCODING`; usar
  `sys.stdout.reconfigure(encoding="utf-8")`. Gravar JSON com `encoding="utf-8"`.

## Escrever com `UpdateEntity` (risco real)

Não há endpoint só para adicionar um contacto: só `PUT /entity/Entity/UpdateEntity`,
que recebe a entidade inteira.

- **Incidente (2026-10-14):** o `UpdateEntity` não aceita `rolesBitFlag` e o servidor
  recalcula-o a partir de `roles`. Numa entidade com `roles` vazio e
  `rolesBitFlag` `None`, o PUT passou-o a 0 e a entidade **desapareceu das
  listagens e da interface**. Repôs-se atribuindo um tipo de contacto no PUT
  (`roles: [{"id": N}]`).
- **Regra:** nunca fazer PUT numa entidade com `roles` vazio sem atribuir antes um
  tipo (por exemplo 19 «Outros» ou 109 «Parceiro de Negócios»).
- **Procedimento:**
  1. `GetEntity?entityId=...&applicationId=...` e guardar cópia (UTF-8).
  2. Montar o corpo só com os campos de `EntityRequestDto`.
  3. Contacto novo: `{id: 0, contact, personalContactTypeId,
     personalContactPlaceId, entityId}`. `personalContactPlaceId` é obrigatório.
  4. PUT, depois `GetEntity` outra vez e comparar campo a campo.
  5. Confirmar que continua em `ListEntityByApplication`.
- **Efeito residual:** o PUT pôs `securityGroupId` a 0 numa entidade que tinha 6906;
  `securityGroupIds` manteve-se. Sem impacto visível confirmado.
- **`InsertEntity` funciona** (2026-10-19): corpo com `firstName` e `applicationId`;
  enviar `roles` logo na criação (por exemplo `[{"id": 19}]`) e `personalContacts`
  com `personalContactPlaceId`. Devolve o id da nova entidade.
- **`InsertLead`** (`POST /lead/Lead/InsertLead?securityUserId=...&applicationId=...`;
  sem `securityUserId` dá 400): deu 401 enquanto o utilizador não tinha a permissão
  **`internetlead/insert`** (id 483), mesmo com `lead/insert` ligado e depois de
  receber grupo e estado de utilizador avançado. Passou a funcionar (devolve só o
  id da lead, número) depois de essa permissão ser ligada ao utilizador e de um
  login novo (2026-10-20). Era a única diferença de leads entre o
  super-utilizador (que a tinha) e os restantes utilizadores da agência.
  Lição: **`lead/insert` não basta na API; confirmar `internetlead/insert`** com
  `ListSecurityFeatures`.
- **Criar uma lead visível** (confirmado na interface a 2026-10-21):
  - Enviar a **atribuição**: `assignToSecurityUserId` e a lista
    `assignToSecurityUserIDList` (por exemplo o próprio utilizador). Uma lead sem
    colaborador atribuído é criada (`GetLead` devolve-a) mas **não aparece em
    `ListLeadByPage` nem na aplicação**.
  - No pedido o tipo chama-se **`typeId`** (não `leadTypeId`, que é ignorado) e o
    tipo mestre `masterLeadTypeId`. Usados: `typeId` 7 (Pedido de Contacto) e
    `masterLeadTypeId` 2 (Venda). Ao ler o registo o campo é `leadTypeId` e o
    tipo mestre vem em `masterTypeId`: os nomes de leitura e de escrita diferem.
  - O `securityUserId` da query não fica gravado como criador (vem 0). Mas, sem
    `assignToSecurityUserId`, é a ele que a lead fica atribuída: **nunca o deixar como
    único campo de pessoa** (a lead de teste foi para o utilizador errado).
  - **`UpdateLead` funciona (2026-10-22), com condições.** O teste de 2026-10-20
    (200 com `0`, nada alterado) falhou por causa do corpo, não do pedido:
    - É um `PUT` que **substitui a lead**: tem de levar o corpo **completo**. Um corpo só
      com o `id` apagou título, email e telefone; um corpo com título ou contactos
      vazios responde `0` e não altera nada.
    - Os nomes de leitura e de escrita diferem (`obs` / `observation`, `leadTypeId` /
      `typeId`, `masterTypeId` / `masterLeadTypeId`): montar o corpo a partir do
      `GetLead`, convertendo os campos.
    - Boa prática: ler antes, alterar só o que se quer, escrever, **ler outra vez**
      e confirmar que mais nada mudou. A reatribuição foi testada assim.
    - Mesmo assim, **ler bem o pedido antes de criar**: um nome ou título mal escrito
      só se corrige com este cuidado.
  - Cada lead de teste fica na base do cliente (as visíveis aparecem na aplicação
    e podem gerar avisos). Antes de criar várias, combinar com o cliente e manter
    uma lista dos ids criados.
  - O utilizador que cria pode receber leads reais por distribuição automática
    (`allowAssignLeads`); avisar o cliente.
  - Para reduzir impacto nas estatísticas, as leads de teste usaram `originId` 11
    («Outros») e não Internet/Meta.
- **Ligar uma permissão** (alteração de segurança, só com ordem expressa do dono da
  conta): `POST /organization/SecurityUser/InsertSecurityUserPermissions?securityUserId=...&securityFeatureId=...&securityAccessFlag=true&applicationId=...`
  (sem corpo; responde `true`). O id da funcionalidade vem de `ListSecurityFeatures`
  (`securityFeatureID`). O Claude não executa estas alterações; o utilizador corre o
  comando no seu terminal. Passa a valer num token novo. O utilizador da integração
  conseguiu ligar a sua própria `internetlead/insert` por esta via, tendo
  `employee/manageAccess` e `employee/edit`. Não usar `DeleteAllSecurityUserPermissions`.
- **`InsertOpportunity` funciona** (2026-10-20), com `?securityUserId=...&applicationId=...`.
  Com o corpo mínimo (listas obrigatórias vazias, título, nome, email, telefone,
  `originId`, `leadStage`) deu 400 sem detalhe; foi aceite depois de acrescentar
  `leadTypeId` e `masterLeadTypeId`. A resposta é um JSON
  `{"id": ..., "reference": ...}`, não um número. Ao ler o registo, os campos de
  tipo apareceram vazios: o `leadTypeId` enviado foi ignorado (o nome certo no
  pedido é `typeId`, ver `InsertLead`). Não foi testado de novo com `typeId`
  nem com atribuição, por isso a visibilidade da oportunidade de teste na
  interface está por confirmar.
- **Promover uma lead** (`POST /lead/Lead/UpgradeLeadToOpportunity`, sem corpo; testado
  em 2026-10-20) é o caminho normal do eGO:
  - Parâmetros na query: `leadId`, `upgradeUserId`, `applicationId` e **`reference` e
    `observations`, obrigatórios** (a especificação não o diz; sem eles dá 400 e não
    altera nada). Responde 200 `true`.
  - A oportunidade fica com o **mesmo id** da lead, que sai de `ListLeadByPage` e
    entra em `ListOpportunityByPage`. Mantém fase, tipo, tipo mestre, atribuição e título.
  - **O `reference` enviado substituiu o campo `name`** (o nome ficou igual ao
    valor do `reference` e o `reference` do registo ficou vazio). Para não perder o
    nome, enviar o próprio nome da lead como `reference`. Não confirmado se é regra.
  - A lead deixa de existir como lead e não se sabe se a promoção se desfaz.
- **Contagens que mudam sem intervenção:** a lista de oportunidades pode perder
  registos entre leituras (uma oportunidade de teste deixou de aparecer em
  `ListOpportunityByPage` mas continuava legível com `GetOpportunity`). Antes de
  tirar conclusões de uma diferença de contagem, comparar ids e não só totais.
- **Apagar** (testado em 2026-10-21):
  - **Lead:** apagar é **permanente**. `DELETE /lead/Lead/DeleteLead?leadId=...&leadDeleteReasonId=...&securityUserId=...&applicationId=...`
    respondeu 200 e `GetLead` passou a dar 404; funcionou até numa lead invisível
    que o `UpdateLead` não encontrava. Apagar na aplicação tem o mesmo efeito.
    Motivos em `GET /lead/LeadMetadata/ListLeadDeleteReason?applicationId=...`
    (por exemplo 4 «Testes internos»; variam por agência).
  - **Oportunidade:** apagar na aplicação é **lógico**: o registo continua legível
    com `GetOpportunity`, com `fieldStatusId` 1 (os activos têm 0), e sai de
    `ListOpportunityByPage`. Não testado o `Delete*` da API para oportunidades.
  - `SetLeadNoInterest` faz eliminação lógica de uma lead; não foi testado.
  - O Claude não executa eliminações permanentes: o utilizador corre o comando
    no terminal (ver «Ligar uma permissão» para o formato PowerShell).
  - `DeleteEntity` e `Delete*` de entidades não foram testados.
- **Ver as configurações dos utilizadores da agência** (só leitura):
  `GET /authentication/Authentication/ListEmployees?applicationId=...` dá os ids;
  `GetEmployee?securityUserId=...&applicationId=...` dá a configuração (super e
  utilizador avançado, grupo, `functionalityConfiguration`, notificações de leads).
  **A ficha traz dados pessoais (NIF, IBAN, morada): ler só os campos de
  configuração.** `GET /authentication/Authentication/ListSecurityFeaturesShares?securityUserId=...&applicationId=...`
  dá as permissões efectivas de outro utilizador, para comparar. Há utilizadores de
  sistema (Support, Zapier) que não são pessoas. O significado de
  `functionalityConfiguration` (0, 1, 3) não está confirmado.
- **Permissões vão no token:** depois de o cliente alterar permissões, fazer novo
  login (`Login` e `LoginToApplication`) antes de testar. Mudam também o que as
  listagens devolvem: `ListEntityByApplication` passou de 4266 para 9539 entidades
  depois de o utilizador receber grupo e estado de utilizador avançado. Comparar
  contagens entre tokens só com a mesma permissão.

## Tabelas de referência (globais, `applicationId` 0)

Confirmar sempre com a chamada indicada; podem mudar.

- **Fases de lead** (`ListLeadStage`): 1 Activa, 2 Ganha, 3 Perdida.
- **Origens** (`ListLeadOrigin`): 1 Internet, 2 Placa/Autocolante, 3 Ponto de
  Venda, 4 Folheto, 5 Imprensa, 6 Amigo, 7 Outdoor, 8 Feira, 9 Rádio, 10 TV,
  11 Outros, 12 Prospeção de Rua, 13 Loja/Agência, 21 Parceiro de Negócios.
  Não existe origem «Meta»: as leads Meta vêm como Internet, com sub-origem
  própria (`ListLeadSubOrigin`, configurada por agência).
- **Tipos de lead** (`ListLeadType`): 1 Procura, 2 Oferta, 3 Pedido de Visita,
  4 Pedido de Informação, 5 Pedido de Reserva, 6 Crédito, 7 Pedido de Contacto,
  16 Pedido de Proposta, entre outros. O valor 0 é «sem tipo».
- **Estados de imóvel** (`ListRealestateStatus`): 2 Disponível, 3 Vendido,
  4 Reservado, 5 Arrendado, 7 Em Prospecção, 8 Retirado, 9 Por validar.
  Filtro: `ListRealestateByPage` com `{"realestateStatus": [2]}`.
- **Tipos de contacto / roles** (`GetRole?roleId=N`), com o `rolesBitFlag`
  observado: 1 Potencial Cliente (1), 2 Proprietário (2), 4 Angariador (8),
  6 Cliente (16), 17 Comercial (64), 19 Outros (64), 109 Parceiro de Negócios (64).
- **Contactos** (`personalContacts`): tipo 2 é telefone; o tipo 1 é email mas
  também traz telefones, por isso classificar pelo formato do valor.
  Telefones aparecem em vários formatos (`9…`, `00351…`, `+351…`).
- Nomes de imóveis, naturezas e negócios: `ListNatureType`, `ListBusinessType`
  (a chave é `Id`) e `ListLocationById`. Preço em `businesses[].prices[].value`.

## Leitura útil

- `ListOpportunityByPage?applicationId=X` com `{}`: a base real de contactos
  comerciais. As leads novas são promovidas a oportunidades, por isso
  `ListLeadByPage` fica quase vazio.
- `ListEntityByApplication`: todas as entidades, com `personalContacts`.
- `ListRealestateByPage`: imóveis. Cuidado: pode incluir imóveis de rede/MLS que
  não são da agência (referências `I99P…`, sem morada).
- `ListSecurityFeatures` e `GetPermissionsForGroup`: permissões do utilizador e
  de um grupo.

## RGPD

As entidades trazem NIF, IBAN, data de nascimento e observações. Ler só o que o
projecto precisa (nome, email, telefone, ids) e não guardar o resto. Antes de
importar contactos para email marketing, confirmar o significado de `rgpdStatus`
(0, 1 e 2 observados; significado por confirmar) e dos códigos `emailSMTPStatus`
(0, 500, 511, 700).
