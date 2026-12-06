"""The setup wizard stamps the pipeline it writes, through the same helper as the editor."""
from services import pipeline_edits
from test_onboarding_journey import install, setup  # noqa: F401


def test_wizard_save_stamps_its_hybrid_pipeline(install):
    client, _ = install
    response = client.post("/wizard/save", json=setup(provider="local_hybrid", hybrid_llm_provider="groq", groq_key="synthetic"))
    assert response.status_code == 200, response.text
    assert set(pipeline_edits.read()) == {"local_hybrid_groq"}


def test_wizard_save_without_pipeline_records_nothing(install):
    client, _ = install
    assert client.post("/wizard/save", json=setup()).status_code == 200
    assert pipeline_edits.read() == {}
