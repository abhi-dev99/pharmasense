from tests.conftest import RAJIV


def test_national_map_shape_and_basis(client):
    j = client.get("/api/v1/risk/national?disease=malaria").json()
    assert j["type"] == "FeatureCollection" and len(j["features"]) > 400
    f = j["features"][0]
    assert set(f["properties"]) >= {"mag", "id", "name", "cases"} and 0 <= f["properties"]["mag"] <= 5
    assert j["meta"]["data_as_of"] == "2024-12-23"
    assert client.get("/api/v1/risk/national?disease=typhoid").status_code == 400      # no data -> no pretending


def test_district_risk_is_real_forecast_for_malaria_and_labelled_descriptive_for_dengue(client, rajiv):
    headers, user = rajiv
    j = client.get("/api/v1/risk/district/jharkhand__godda?diseases=malaria,dengue", headers=headers).json()
    by = {s["disease"]: s for s in j["scores"]}
    assert by["malaria"]["model_used"].startswith("gradient_boosting") and by["malaria"]["risk_level"] in {"LOW", "MEDIUM", "HIGH"}
    assert by["malaria"]["interval_80"][0] <= by["malaria"]["predicted_cases"] <= by["malaria"]["interval_80"][1]
    assert "descriptive" in by["dengue"]["model_used"]                                  # never presented as a forecast
    assert client.get("/api/v1/risk/district/nowhere", headers=headers).status_code == 404


def test_hospital_forecast_uses_icmr_and_respects_budget(client, rajiv):
    headers, user = rajiv
    j = client.get(f"/api/v1/forecast/hospital/{user['hospital_id']}", headers=headers).json()
    assert len(j["orders"]) <= 8 and j["assumptions"]["note"]
    for o in j["orders"]:
        assert o["order_quantity"] > 0 and o["urgency"] in {"HIGH", "MEDIUM", "LOW"} and o["order_cost_inr"] > 0
    capped = client.get(f"/api/v1/forecast/hospital/{user['hospital_id']}?budget_inr=1000", headers=headers).json()
    if j["orders"]:
        assert capped["optimization_status"] == "BUDGET_CONSTRAINED" and capped["total_cost_inr"] <= j["total_cost_inr"]


def test_outbreak_drives_icmr_demand(client):
    """Godda (HIGH malaria surge) must show malaria-forecast-driven demand that Chennai does not."""
    from tests.conftest import login
    h, u = login(client, "godda@pharmasense.in")
    j = client.get(f"/api/v1/forecast/hospital/{u['hospital_id']}", headers=h).json()
    assert j["outlook"]["district_malaria_cases"] > 100
    assert any("malaria forecast adds" in o["reason"] for o in j["orders"])
    # ICMR arithmetic: hospital cases x blended units/case. Artemether-lumefantrine = 0.8*(24/2) + 0.2*24 = 14.4 per case
    al = next(o for o in j["orders"] if o["drug_name"].startswith("Artemether-Lumefantrine"))
    expected = round(j["outlook"]["hospital_malaria_cases"] * 14.4)
    assert abs(int(al["reason"].split("adds ")[1].split(" units")[0].replace(",", "")) - expected) <= max(30, expected * 0.03)
    # a quiet district must NOT get outbreak-driven demand
    h2, u2 = login(client)
    quiet = client.get(f"/api/v1/forecast/hospital/{u2['hospital_id']}", headers=h2).json()
    assert quiet["outlook"]["district_malaria_cases"] * 10 < j["outlook"]["district_malaria_cases"]


def test_model_evaluation_is_public_and_honest(client):
    j = client.get("/api/v1/model/evaluation").json()
    assert j["version"] == "malaria_gbm_v2" and len(j["backtest_h1_national"]) > 90 and j["limitations"]
    assert j["metrics"]["1"]["served"]["r2"] > 0.9 and "event_served" in j["metrics"]["1"] and j["feature_importance_h1"]


def test_inventory_and_brief(client, rajiv):
    headers, user = rajiv
    inv = client.get(f"/api/v1/hospitals/{user['hospital_id']}/inventory", headers=headers).json()["inventory"]
    assert len(inv) == 16 and {"name", "price_inr", "icmr_diseases"} <= set(inv[0]["drugs"])
    b = client.get(f"/api/v1/brief/hospital/{user['hospital_id']}", headers=headers).json()
    assert b["source"] == "template" and "**" in b["brief_markdown"]


def test_health_reports_provider_without_leaking_secrets(client):
    j = client.get("/health").json()
    assert j["db"] == "up" and j["whatsapp_provider"] == "mock" and j["models"]["malaria"] == "malaria_gbm_v2"
    assert "secret" not in str(j).lower() and "token" not in str(j).lower()


def test_public_national_map_is_cached_per_container(client, monkeypatch):
    from backend.services import risk
    risk._NATIONAL_CACHE.clear()
    first = client.get("/api/v1/risk/national?disease=malaria").json()
    calls = []
    monkeypatch.setattr(risk, "_national_geojson", lambda d: calls.append(d) or {})
    assert client.get("/api/v1/risk/national?disease=malaria").json() == first and not calls     # served from the cache, no DB work
    risk._NATIONAL_CACHE.clear()
