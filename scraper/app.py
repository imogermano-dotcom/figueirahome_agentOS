import hmac
import logging

from fastapi import FastAPI, Header, HTTPException

import comissoes
import config
import oportunidades_completo
import tarefas

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok"}


def _check_secret(x_scraper_secret: str | None) -> None:
    if not config.scraper_service_secret or not x_scraper_secret or not hmac.compare_digest(
        x_scraper_secret, config.scraper_service_secret
    ):
        raise HTTPException(status_code=401, detail="Secret inválido.")


@app.post("/run/oportunidades-completo")
async def run_oportunidades_completo(x_scraper_secret: str = Header(None, alias="X-Scraper-Secret")):
    _check_secret(x_scraper_secret)
    try:
        return await oportunidades_completo.run(headless=True)
    except RuntimeError as e:
        logger.error("Falha no scrape de oportunidades (relatório completo): %s", e)
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("Falha no scrape de oportunidades (relatório completo)")
        raise HTTPException(status_code=502, detail="Falha ao correr o scraper de oportunidades.")


@app.post("/run/tarefas")
async def run_tarefas(x_scraper_secret: str = Header(None, alias="X-Scraper-Secret")):
    """Snapshot das tarefas activas do eGO -> `tarefas` (ver `tarefas.py`). ~150 s."""
    _check_secret(x_scraper_secret)
    try:
        return await tarefas.run(headless=True)
    except RuntimeError as e:
        logger.error("Falha no sync de tarefas: %s", e)
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("Falha no sync de tarefas")
        raise HTTPException(status_code=502, detail="Falha ao correr o scraper de tarefas.")


@app.post("/run/imoveis-comissoes")
async def run_imoveis_comissoes(dry: bool = True, x_scraper_secret: str = Header(None, alias="X-Scraper-Secret")):
    """Comissões por imóvel pelo relatório `jmarques_imoveis` -> `imoveis` (pedido #41, ver `comissoes.py`). Dry-run por omissão: `?dry=0` grava."""
    _check_secret(x_scraper_secret)
    try:
        return await comissoes.run(headless=True, gravar_na_bd=not dry)
    except RuntimeError as e:
        logger.error("Falha no sync das comissões: %s", e)
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("Falha no sync das comissões")
        raise HTTPException(status_code=502, detail="Falha ao correr o scraper das comissões.")
