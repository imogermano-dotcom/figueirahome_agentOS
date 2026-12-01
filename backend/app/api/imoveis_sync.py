import asyncio
import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import require_auth, require_sync_access
from app.config import settings
from app.db.supabase_client import get_supabase
from app.integrations.imoveis_sync import (
    sync_egorealestate_api, sync_egorealestate_crm, sync_imoveis_incremental, sync_imoveis_todos, sync_morada_gps,
    sync_ficha,
)
from app.notificacoes import falha_de_sync

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


@router.post("/imoveis/sync/egorealestate/api")
async def sync_egorealestate_api_endpoint(request: Request, acesso=Depends(require_sync_access)):
    origem = "cron" if acesso == "sync-secret" else "manual"
    if origem == "cron":
        logger.warning(
            "Sync API (imoveis) via sync-secret — client=%s x-forwarded-for=%s fly-client-ip=%s user-agent=%s",
            request.client.host if request.client else None,
            request.headers.get("x-forwarded-for"),
            request.headers.get("fly-client-ip"),
            request.headers.get("user-agent"),
        )
    try:
        return await sync_egorealestate_api(origem)
    except RuntimeError as e:
        await falha_de_sync("egorealestate_api", "imóveis (Web API)", origem, str(e))
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:
        logger.exception("Falha no sync eGO Real Estate (API)")
        await falha_de_sync("egorealestate_api", "imóveis (Web API)", origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha ao sincronizar com a Web API do eGO Real Estate.")


@router.post("/imoveis/sync/egorealestate/todos")
async def sync_imoveis_todos_endpoint(dry: bool = False, acesso=Depends(require_sync_access)):
    """Imóveis de todos os estados pela API nova do eGO (pedido #45). `?dry=1` lê e compara sem escrever."""
    origem = "cron" if acesso == "sync-secret" else "manual"
    try:
        return await sync_imoveis_todos(origem, dry)
    except Exception as e:
        logger.exception("Falha no sync dos imóveis de todos os estados")
        await falha_de_sync("egorealestate_imoveis_todos", "imóveis (todos os estados)", origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha a sincronizar os imóveis de todos os estados.")


@router.post("/imoveis/sync/egorealestate/incremental")
async def sync_imoveis_incremental_endpoint(dry: bool = False, acesso=Depends(require_sync_access)):
    """Só os imóveis alterados no eGO desde a última corrida (pedido #45; cron de 10 em 10 min). `?dry=1` lê e compara sem escrever."""
    from datetime import datetime, timedelta, timezone

    from app.db.supabase_client import get_supabase

    origem = "cron" if acesso == "sync-secret" else "manual"
    try:
        return await sync_imoveis_incremental(origem, dry)
    except Exception as e:
        logger.exception("Falha no sync incremental dos imóveis")
        # 144 corridas por dia: um email por falha seria ruído. Só avisa se não houve outro erro na última hora
        # (o resto fica no log); uma avaria que dure mais de uma hora volta a avisar.
        try:
            desde = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            recente = (get_supabase().table("agente_sync_log").select("executado_em").eq("tipo", "egorealestate_imoveis_incremental_erro")
                       .gte("executado_em", desde).limit(1).execute().data)
        except Exception:
            recente = []
        await falha_de_sync("egorealestate_imoveis_incremental", "imóveis (incremental)", "manual" if recente else origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha a sincronizar os imóveis alterados.")


async def _scraper_comissoes(dry: bool) -> dict:
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(
            f"{settings.scraper_service_url}/run/imoveis-comissoes", params={"dry": "true" if dry else "false"},
            headers={"X-Scraper-Secret": settings.scraper_service_secret},
        )
        resp.raise_for_status()
        return resp.json()


@router.post("/imoveis/sync/comissoes")
async def sync_comissoes_endpoint(dry: bool = True, acesso=Depends(require_sync_access)):
    """Comissões por imóvel pelo relatório do eGO CRM, via scraper (pedido #41, `docs/fases/comissoes-imoveis-plano.md`). **Dry-run por
    omissão** (`?dry=0` grava, é o que o cron faz); ~90 s."""
    origem = "cron" if acesso == "sync-secret" else "manual"
    if not settings.scraper_service_url or not settings.scraper_service_secret:
        raise HTTPException(status_code=502, detail="SCRAPER_SERVICE_URL/SECRET não configurados.")
    try:
        resumo = await _scraper_comissoes(dry)
    except httpx.HTTPStatusError as e:
        logger.error("Scraper devolveu erro no sync das comissões: %s", e.response.text[:300])
        await falha_de_sync("egorealestate_comissoes", "comissões dos imóveis", origem, e.response.text)
        raise HTTPException(status_code=502, detail=e.response.text[:300])
    except Exception as e:
        logger.exception("Falha ao contactar o serviço de scraping das comissões")
        await falha_de_sync("egorealestate_comissoes", "comissões dos imóveis", origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha ao contactar o serviço de scraping.")
    if not dry:
        try:
            await asyncio.get_event_loop().run_in_executor(None, lambda: get_supabase().table("agente_sync_log").insert(
                {"tipo": "egorealestate_comissoes", "resumo": resumo, "origem": origem}).execute())
        except Exception:
            logger.exception("Falha a gravar o log do sync das comissões (o sync correu)")
    return resumo


@router.post("/imoveis/sync/ficha-extra")
async def sync_ficha_endpoint(dry: bool = True, acesso=Depends(require_sync_access)):
    """Pedido #52: preenche IMI, condomínio, periodicidade (só mensal) e ano de construção vazios pela API nova. **Só conta por omissão**; escrever = `?dry=0`."""
    origem = "cron" if acesso == "sync-secret" else "manual"
    try:
        return await sync_ficha(origem, dry)
    except Exception as e:
        logger.exception("Falha a preencher a ficha dos imóveis")
        await falha_de_sync("egorealestate_ficha", "imóveis (IMI, condomínio e ano)", origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha a preencher a ficha dos imóveis.")


@router.post("/imoveis/sync/morada-gps")
async def sync_morada_gps_endpoint(dry: bool = True, acesso=Depends(require_sync_access)):
    """Fase 1b: preenche morada, piso, fração e GPS vazios pela API nova. **Só conta por omissão**; escrever = `?dry=0`."""
    origem = "cron" if acesso == "sync-secret" else "manual"
    try:
        return await sync_morada_gps(origem, dry)
    except Exception as e:
        logger.exception("Falha a preencher morada e GPS dos imóveis")
        await falha_de_sync("egorealestate_morada_gps", "imóveis (morada e GPS)", origem, repr(e))
        raise HTTPException(status_code=502, detail="Falha a preencher morada e GPS dos imóveis.")


@router.post("/imoveis/sync/egorealestate/crm")
async def sync_egorealestate_crm_endpoint(acesso=Depends(require_sync_access)):
    origem = "cron" if acesso == "sync-secret" else "manual"
    try:
        return await sync_egorealestate_crm(origem)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("Falha no sync eGO Real Estate (CRM)")
        raise HTTPException(status_code=502, detail="Falha ao validar disponibilidade no CRM eGO Real Estate.")


@router.get("/imoveis/sync/log", dependencies=[Depends(require_auth)])
async def sync_log_endpoint(limit: int = 20):
    def _fetch():
        return (
            get_supabase()
            .table("agente_sync_log")
            .select("*")
            .eq("tipo", "egorealestate_api")
            .order("executado_em", desc=True)
            .limit(limit)
            .execute()
        )

    resp = await asyncio.get_event_loop().run_in_executor(None, _fetch)
    return resp.data


@router.delete("/imoveis/sync/log", status_code=204, dependencies=[Depends(require_auth)])
async def apagar_log_sync():
    def _delete():
        return (
            get_supabase().table("agente_sync_log")
            .delete()
            .eq("tipo", "egorealestate_api")
            .execute()
        )

    await asyncio.get_event_loop().run_in_executor(None, _delete)
