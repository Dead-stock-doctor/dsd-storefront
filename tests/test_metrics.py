from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app import llm
from app.main import app


def test_metrics_endpoint():
    """D61: every service serves Prometheus metrics at /metrics."""
    r = TestClient(app).get("/metrics")
    assert r.status_code == 200 and "dsd_llm_calls_total" in r.text


async def test_unconfigured_model_is_counted():
    def n():
        return REGISTRY.get_sample_value("dsd_llm_calls_total", {"component": "storefront", "outcome": "unconfigured"}) or 0

    before = n()
    assert await llm.write("s", "h") is None
    assert n() == before + 1
