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
            return ["item"]

        def list_current_items(self):
            """List current items."""

        def list_other(self):
            """List records with a deprecated attribute."""

    monkeypatch.setattr(server, "_get_client_class", lambda name: ExampleClient)
    monkeypatch.setattr(server, "_import_client", lambda name: ExampleClient())
    monkeypatch.setattr(server, "_import_models_module_from_client_fqn", lambda name: None)
    assert server.invoke_oci_api("oci.example.ExampleClient", "list_items", result_mode="full")["data"] == [
        "item"
    ]
    matches = server.find_oci_api("list items", "oci.example.ExampleClient")["matches"]
    assert matches[0]["operation"] == "list_items"
    assert matches[0]["lifecycle"] == {"status": "deprecated"}
    assert "lifecycle" not in server.find_oci_api("list other", "oci.example.ExampleClient")["matches"][0]


@pytest.mark.parametrize("client", RETIRED)
def test_retired_invocation_stops_before_client_creation(client, monkeypatch):
    monkeypatch.setattr(server, "_import_client", lambda name: pytest.fail("constructed a client"))
    for name in RETIRED[client]:
        result = server.invoke_oci_api(client, name)
        assert "retired" in result["error"]
        assert result["lifecycle"]["status"] == "retired"
        if client == LANGUAGE:
            assert f"batch_{name}" in result["error"]


@pytest.mark.parametrize(
    "notice",
    [
        "DEPRECATED",
        "**Deprecated** Use list_current_items.",
        "Deprecated. Use list_current_items.",
        "*Deprecated.* Use list_current_items.",
        "**Deprecated.** Use list_current_items.",
        "**Deprecated. Use list_current_items instead.**",
        "This API has been deprecated so it won't return data.",
    ],
)
def test_deprecation_notice_preserves_relevance(monkeypatch, notice):
    class ExampleClient:
        def list_items(self):
            pass

        def list_current_items(self):
            """List current items."""

    ExampleClient.list_items.__doc__ = notice
    monkeypatch.setattr(server, "_get_client_class", lambda name: ExampleClient)
    client = "oci.example.ExampleClient"
    matches = server.find_oci_api("list items", client)["matches"]
    assert matches[0]["operation"] == "list_items"
    assert matches[0]["lifecycle"] == {"status": "deprecated"}
    assert (
        server.list_client_operations(client, query="list items", limit=1)["operations"][0]["name"]
        == "list_items"
    )


def test_typo_suggestions_exclude_retired_methods():
    typo = "detect_language_entitie"
    result = server.invoke_oci_api(LANGUAGE, typo)
    suggestions = result["suggested_operations"]
    assert "batch_detect_language_entities" in suggestions
    assert RETIRED[LANGUAGE].isdisjoint(suggestions)
    with pytest.raises(AttributeError) as error:
        server.describe_oci_operation(LANGUAGE, typo)
    for message in (str(error.value), result["error"]):
        assert message.split("Similar operations: ")[1].split(", ") == suggestions


def test_exact_deprecated_operation_keeps_its_replacement_guidance():
    client = "oci.database.DatabaseClient"
    name = "terminate_autonomous_exadata_infrastructure"
    match = server.find_oci_api(name, client, limit=1)["matches"][0]
    listed = server.list_client_operations(client, query=name, limit=1)["operations"][0]
    assert match["operation"] == listed["name"] == name
    for entry in (match, listed):
        assert entry["lifecycle"] == {"status": "deprecated"}
        assert "delete_cloud_exadata_infrastructure" in entry["summary"]


@pytest.mark.parametrize("client", RETIRED)
def test_exact_retirement_never_substitutes_unrelated_operations(client):
    for name in RETIRED[client]:
        found = server.find_oci_api(name, client)
        listed = server.list_client_operations(client, query=name)
        expected = [f"batch_{name}"] if client == LANGUAGE else []
        assert [m["operation"] for m in found["matches"]] == expected
        assert found["total_matches"] == len(expected)
        assert [m["name"] for m in listed["operations"]] == expected
        assert (
            found["lifecycle"]
            == listed["lifecycle"]
            == server.describe_oci_operation(client, name)["lifecycle"]
        )
        visible = server.list_client_operations(client, query=name, include_retired=True, limit=1)
        assert visible["operations"][0]["name"] == name


def test_unscoped_search_preserves_exact_match_on_another_client(monkeypatch):
    class OtherClient:
        def summarize_sql_statistics(self):
            """An active method with the same name."""

    clients = [(OPSI, server._get_client_class(OPSI)), ("oci.other.OtherClient", OtherClient)]
    monkeypatch.setattr(server, "_discover_client_classes", lambda: clients)
    result = server.find_oci_api("summarize_sql_statistics", limit=1)
    assert result["matches"][0]["client_fqn"] == "oci.other.OtherClient"
    assert "lifecycle" not in result


def test_keyword_search_does_not_assume_batch_is_a_replacement(monkeypatch):
    class ExampleClient:
        def detect_text_entities(self):
            """Deprecated. Detects entities in text."""

        def batch_detect_entities(self):
            """Detects objects in images."""

    monkeypatch.setattr(server, "_get_client_class", lambda name: ExampleClient)
    client = "oci.example.ExampleClient"

    # Isolate the ranking policy from difflib's sensitivity to the SDK wording.
    def relevance(query, client, name, summary, **kwargs):
        return {"detect_text_entities": 70, "batch_detect_entities": 60}[name]

    monkeypatch.setattr(server, "_score_query_match", relevance)
    query = "detect entities"
    matches = server.find_oci_api(query, client)["matches"]
    listed = server.list_client_operations(client, query=query)["operations"]
    assert [m["operation"] for m in matches] == [m["name"] for m in listed]
    assert matches[0]["operation"] == "detect_text_entities"
    assert matches[0]["lifecycle"] == {"status": "deprecated"}


@pytest.mark.parametrize("separator", ["-", ".", "/", " ", "_", " -/ "])
def test_retirement_guidance_uses_search_separators(separator):
    for client, name in [(LANGUAGE, "detect_language_entities"), (OPSI, "summarize_sql_statistics")]:
        query = name.replace("_", separator)
        found = server.find_oci_api(query, client, limit=1)
        listed = server.list_client_operations(client, query=query, limit=1)
        expected = ["batch_detect_language_entities"] if client == LANGUAGE else []
        assert [m["operation"] for m in found["matches"]] == expected
        assert [m["name"] for m in listed["operations"]] == expected
        assert (
            found["lifecycle"]
            == listed["lifecycle"]
            == server.describe_oci_operation(client, name)["lifecycle"]
        )


def test_retirement_lookup_does_not_discard_words_in_a_query():
    query = "detect-cloud-language-entities"
    assert "lifecycle" not in server.find_oci_api(query, LANGUAGE, limit=1)
    assert "lifecycle" not in server.list_client_operations(LANGUAGE, query=query, limit=1)
