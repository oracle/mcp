"""Exercise Cloud discovery against the pinned SDK without contacting OCI."""

import pytest

from oracle.oci_cloud_mcp_server import server


LANGUAGE = "oci.ai_language.AIServiceLanguageClient"
OPSI = "oci.opsi.OperationsInsightsClient"
RETIRED = {
    LANGUAGE: {
        "detect_dominant_language",
        "detect_language_entities",
        "detect_language_key_phrases",
        "detect_language_sentiments",
        "detect_language_text_classification",
    },
    OPSI: {
        "list_sql_searches",
        "summarize_sql_insights",
        "summarize_sql_plan_insights",
        "summarize_sql_response_time_distributions",
        "summarize_sql_statistics",
        "summarize_sql_statistics_time_series",
        "summarize_sql_statistics_time_series_by_plan",
    },
}


@pytest.mark.parametrize("client", RETIRED)
def test_retired_discovery(client):
    visible = server.list_client_operations(client)["operations"]
    assert RETIRED[client].isdisjoint(entry["name"] for entry in visible)
    all_operations = server.list_client_operations(client, include_retired=True)["operations"]
    retired = {
        entry["name"]: entry
        for entry in all_operations
        if entry.get("lifecycle", {}).get("status") == "retired"
    }
    assert retired.keys() == RETIRED[client]
    for name, entry in retired.items():
        expected = {"status": "retired", "retirement_date": "2025-05-31"}
        if client == LANGUAGE:
            replacement = f"batch_{name}"
            expected.update(retirement_date="2023-10-10", replacement_operation=replacement)
            assert replacement in entry["summary"]
            assert (
                server.find_oci_api(name.replace("_", " "), client, limit=1)["matches"][0]["operation"]
                == replacement
            )
        assert server.describe_oci_operation(client, name)["lifecycle"] == entry["lifecycle"] == expected
        assert name not in {match["operation"] for match in server.find_oci_api(name, client)["matches"]}


def test_deprecation_is_not_retirement(monkeypatch):
    class ExampleClient:
        def list_items(self):
            """**Deprecated**: Use list_current_items instead."""

        def list_current_items(self):
            """List current items."""

        def list_other(self):
            """List records with a deprecated attribute."""

    monkeypatch.setattr(server, "_get_client_class", lambda name: ExampleClient)
    matches = server.find_oci_api("list items", "oci.example.ExampleClient")["matches"]
    assert matches[0]["operation"] == "list_current_items"
    assert matches[1]["lifecycle"] == {"status": "deprecated"}
    assert "lifecycle" not in server.find_oci_api("list other", "oci.example.ExampleClient")["matches"][0]
