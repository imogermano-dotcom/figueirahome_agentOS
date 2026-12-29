from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Anthropic
    anthropic_api_key: str = ""

    # Telnyx
    telnyx_api_key: str = ""
    telnyx_public_key: str = ""
    telnyx_phone_number: str = ""
    # STT da voz: whisper-1 percebia mal números e nomes em áudio de telefone (17/10); gpt-4o-transcribe é bem melhor.
    stt_model: str = "gpt-4o-transcribe"
    # Modelos a comparar com o `stt_model` (separados por vírgula): correm em segundo plano e só escrevem o texto
    # nos logs, sem custo de latência na chamada. Vazio = desligado.
    stt_comparar: str = ""
    # Barge-in: se a pessoa fala por cima da assistente, o TTS pára. Desligado por omissão até se testar à parte.
    voz_barge_in: bool = False
    voz_tts: str = "Polly.Ines-Neural"  # voz do `speak` da Telnyx, ex. Azure.pt-PT-RaquelNeural
    # A voz usa o motor dos assistentes (canal `voz`) em vez do agente à parte (`voz-como-canal-plano.md`). Falso = agente antigo.
    voz_como_canal: bool = False
    # Streaming do modelo na voz: a frase sai antes de o modelo acabar de escrever a ferramenta (`voz-fluidez-plano.md`). Falso = pedido normal.
    voz_streaming: bool = False
    # Passagem da conversa entre assistentes (tool `passar_para` + rede em código + webhook que respeita a passagem). Falso = como antes.
    encaminhar_entre_agentes: bool = False  # `encaminhamento-entre-agentes-plano.md`, pedido #63
    # SSML no `speak`: pausa curta e controlada entre frases, em vez da pausa longa da voz (`voz-voz-e-pausas-plano.md`).
    # Falso = texto simples. `voz_pausa_ms` é a pausa entre frases; `voz_ritmo` (ex. «105%») acelera a fala, vazio = normal.
    voz_ssml: bool = False
    voz_pausa_ms: int = 180
    voz_ritmo: str = ""

    # Supabase — projecto único (o de Auth, `fykbo...`, foi eliminado a
    # 13/09 e integrado neste — ver docs/fases/migracao-supabase-chaves-novas-plano.md).
    # Chave nova (`sb_secret_...`): as antigas anon/service_role foram
    # desactivadas pelo Supabase a nível de projecto em 12/09.
    supabase_url: str = ""
    supabase_secret_key: str = ""

    # eGO Real Estate — CRM da agência (fonte de verdade para imóveis)
    egorealestate_api_key: str = ""
    egorealestate_base_url: str = "http://websiteapi.egorealestate.com"
    egorealestate_language: str = "PT-PT"
    egorealestate_sync_secret: str = ""  # header X-Sync-Secret, usado pelo cron (GitHub Actions)

    # eGO Real Estate — CRM backoffice autenticado (validação de disponibilidade,
    # cobre imóveis nunca publicados que a Web API pública não vê)
    egorealestate_crm_username: str = ""
    egorealestate_crm_password: str = ""
    egorealestate_crm_base_url: str = "https://admin.egorealestate.com"
    egorealestate_crm_office: str = "FIGUEIRAHOME"  # escritório a escolher quando a conta tem mais de um cliente

    # API do eGO (api.egocrm.com) — mesmas credenciais do CRM; escritório escolhido por nome (`egorealestate_crm_office`).
    egoapi_base_url: str = "https://api.egocrm.com"
    # Leads de compra da Meta sem resposta ao WhatsApp → eGO (`docs/fases/lead-compra-para-ego-plano.md`).
    # Data ISO a partir da qual as leads entram. Vazio = desligado: nunca envia, nem o histórico.
    # Como se cria a lead de compra no eGO: "webapi" (PUT /v1/Lead, o do Make; por omissão) ou "api" (InsertLead, precisa
    # de internetlead/insert no utilizador da API). Muda-se no Fly sem deploy.
    ego_criar_lead_por: str = "webapi"
    lead_compra_ego_desde: str = ""
    # Pedido #17 (27/11): o n8n cria a lead no eGO à entrada (`POST /api/leads/meta/{id}/entrada`). Vazio = o endpoint não faz nada.
    lead_entrada_ego: str = ""
    # Corte da Web API (`imoveis-so-api-nova-plano.md`, Fase 2): características e localização dos imóveis do site gravadas pela API
    # nova. Vazio = só conta (dry-run no resumo do sync); qualquer valor = grava.
    imoveis_campos_api_nova: str = ""
    # Pedido #17, fase 3: a conversa entra como nota na lead/oportunidade do eGO (`notas_para_ego`, cron de 10 em 10 min). Vazio = só conta (dry-run).
    lead_notas_ego: str = ""
    # Pedido #17: quem responde à Matilde com interesse real também vira lead no eGO. Vazio = desligado (nada se marca).
    lead_interesse_ego: str = ""
    # Pedidos #9/#30: resumo do cliente no OBS da lead e nos emails à consultora, com a regra dos 90 dias. Vazio = desligado;
    # `seco` = calcula e regista em `agente_sync_log` (`resumo_cliente_seco`) sem escrever no eGO nem nos emails; `1` = liga.
    resumo_cliente_ego: str = ""
    # Compradores Meta que responderam à Matilde e deixaram a conversa parada: criar a lead no eGO (vazio = desligado).
    lead_respondeu_ego: str = ""
    # Fase A2: grava as notas novas das oportunidades ativas lidas pela API do eGO (cron das 04:17). Vazio = só conta (dry-run).
    notas_api_ego: str = ""
    # Cria o esqueleto das oportunidades novas do eGO que o relatório ainda não trouxe (docs/fases/oportunidades-em-falta-pela-api-plano.md).
    # Vazio = só conta (`criaria` no resumo da volta das notas).
    oportunidades_api_ego: str = ""
    # P3 do mesmo plano: atualiza as oportunidades EXISTENTES pela API (a API manda nas editadas depois do relatório; senão só preenche vazios).
    # Vazio = só conta (`atualizar` no resumo da volta das notas).
    oportunidades_atualizar_api_ego: str = ""
    # #26 (atribuicoes-plano.md): grava o histórico de responsáveis em `atribuicoes`. Vazio = só conta (`atribuicoes` no resumo da volta das notas).
    atribuicoes_api_ego: str = ""
    # P2 de docs/fases/api-a-substituir-scraper-acelerado-plano.md: grava as visitas lidas pela API do eGO. Vazio = só conta (dry-run).
    visitas_api_ego: str = ""
    # F2: o endpoint das tarefas lê pela API do eGO em vez do scraper (docs/fases/tarefas-pela-api-plano.md). Vazio = scraper.
    tarefas_via_api: str = ""

    # Scraper de relatório eGO (jmarques_todas_as_colunas) — app Fly.io
    # separada e dedicada, Playwright não cabe na RAM da app principal.
    scraper_service_url: str = ""
    scraper_service_secret: str = ""

    # Automações externas (Make, n8n) — header X-Automacao-Secret.
    # Segredo próprio e não o de sync: quem ingere leads não tem de poder
    # disparar syncs do eGO, e rodar um não obriga a rodar o outro.
    automacao_secret: str = ""
    n8n_secret: str = ""  # header X-N8N-Secret: só abre os endpoints que o n8n chama (`require_n8n_access`)
    # só para scripts locais (`scripts/n8n_execucoes.py`): o .env aceita-os, a app não os usa
    n8n_url: str = ""
    n8n_api_key: str = ""
    n8n_basic_user: str = ""
    n8n_basic_pass: str = ""

    # UptimeRobot — chave read-only, só getMonitors. O nosso próprio cron de
    # uptime foi desactivado 23/09 (redundante, o utilizador já tinha isto).
    uptimerobot_api_key: str = ""

    # OpenAI
    openai_api_key: str = ""

    # Meta WhatsApp Business
    meta_whatsapp_token: str = ""       # Graph API access token
    meta_app_secret: str = ""           # Meta App Secret (para verificar assinaturas)
    meta_phone_number_id: str = ""
    meta_verify_token: str = ""
    meta_api_version: str = "v19.0"

    # Notificações ao corretor (lead qualificada, escalamento), via Resend
    # (REVISTO 2026-08-31 — trocou o Microsoft Graph, ver docs/decisoes.md).
    # Tudo vazio = notificações desligadas, sem erro: permite deployar antes de
    # haver credenciais. `notificacoes_para` aceita vários, separados por vírgula.
    resend_api_key: str = ""
    resend_remetente: str = ""       # remetente verificado no domínio Resend
    notificacoes_para: str = ""
    # Quem recebe, além de `notificacoes_para`, os avisos de FALHA do sistema (syncs do eGO). Vazio = só os
    # destinatários normais. Segredo no Fly, nunca no repo (público).
    alertas_para: str = ""

    # Chat do site (figueirahome.pt) -- chave partilhada com o Worker que faz
    # proxy do widget (header X-Widget-Key). Vazio = nenhum pedido passa
    # (ver require_widget_key em api/deps.py) -- ao contrário do Resend, aqui
    # "sem configurar" nunca pode significar "endpoint público aberto".
    widget_chat_secret: str = ""

    # App
    app_base_url: str = "http://localhost:8000"
    frontend_url: str = "http://localhost:5173"
    environment: str = "development"


settings = Settings()
