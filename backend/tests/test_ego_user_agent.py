"""O eGO responde 500 ao User-Agent por omissão do httpx (30/12): os clientes do CRM levam o de browser."""
from app.integrations import egorealestate_crm
from app.integrations.ego_api import _UA


def test_cliente_do_crm_leva_user_agent_de_browser():
    c = egorealestate_crm.authenticated_client()
    assert c.headers["User-Agent"] == _UA
    assert "python-httpx" not in c.headers["User-Agent"]
