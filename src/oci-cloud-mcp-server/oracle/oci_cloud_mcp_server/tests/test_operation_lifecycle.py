"""Exercise Cloud discovery against the pinned SDK without contacting OCI."""

import inspect
from unittest.mock import Mock

import oci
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
@pytest.mark.parametrize("non_english_locale", [False, True])
def test_retired_discovery(client, non_english_locale, monkeypatch):
    if non_english_locale:
        # Simulate LC_TIME rejecting English names without changing the process locale.
        class LocalizedDatetime(server.datetime):
            @classmethod
            def strptime(cls, date_string, format):
                if any(token in format for token in ("%A", "%a", "%B", "%b")):
                    raise ValueError("English date names unavailable")
                return super().strptime(date_string, format)

        monkeypatch.setattr(server, "datetime", LocalizedDatetime)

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
        search = server.find_oci_api(name, client)
        filtered = server.list_client_operations(client, query=name, limit=1)
        assert search["lifecycle"] == filtered["lifecycle"] == expected
        replacements = [expected["replacement_operation"]] if client == LANGUAGE else []
        assert [match["operation"] for match in search["matches"]] == replacements
        assert [op["name"] for op in filtered["operations"]] == replacements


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
    monkeypatch.setattr(server, "_import_client", lambda name, *, additional_user_agent: ExampleClient())
    monkeypatch.setattr(server, "_import_models_module_from_client_fqn", lambda name: None)
    result = server.invoke_oci_api("oci.example.ExampleClient", "list_items", result_mode="full")
    assert result["data"] == ["item"]
    assert result["result_meta"]["lifecycle"]["status"] == "deprecated"
    assert "deprecated" in result["result_meta"]["lifecycle"]["warning"]
    matches = server.find_oci_api("list items", "oci.example.ExampleClient")["matches"]
    assert matches[0]["operation"] == "list_items"
    assert matches[0]["lifecycle"] == {"status": "deprecated"}
    assert "lifecycle" not in server.find_oci_api("list other", "oci.example.ExampleClient")["matches"][0]


def mock_sdk_transport(monkeypatch, client):
    # Run the real SDK methods without loading credentials or contacting OCI.
    sdk = object.__new__(server._get_client_class(client))
    sdk.base_client = Mock()
    sdk.base_client.get_preferred_retry_strategy.return_value = oci.retry.NoneRetryStrategy()
    sdk.retry_strategy = sdk.circuit_breaker_callback = None
    monkeypatch.setattr(server, "_import_client", lambda fqn, *, additional_user_agent: sdk)
    return sdk.base_client.call_api


@pytest.mark.parametrize("client", RETIRED)
@pytest.mark.parametrize("wording", ["original", "punctuation", "reworded", "unknown", "missing"])
def test_lifecycle_never_blocks_or_redirects_sdk_calls(client, wording, monkeypatch):
    transport = mock_sdk_transport(monkeypatch, client)
    cls = server._get_client_class(client)
    for name in sorted(RETIRED[client]):
        method = getattr(cls, name)
        if wording == "punctuation":
            monkeypatch.setattr(method, "__doc__", inspect.getdoc(method).replace(".\n", "!\n", 1))
        elif wording == "reworded":
            notice = "This operation was retired on 2025-05-31."
            if client == LANGUAGE:
                notice = f"This API was retired on October 10, 2023.\nUse the batch API: Batch{server._snake_to_camel(name)}."
            monkeypatch.setattr(method, "__doc__", notice)
        elif wording in ("unknown", "missing"):
            monkeypatch.setattr(method, "__doc__", "Documentation changed." if wording == "unknown" else None)
        params = {
            key: {"text": "example"} if key.endswith("_details") else "example"
            for key, param in inspect.signature(method).parameters.items()
            if key != "self" and param.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD
        }
        transport.reset_mock()
        transport.return_value = oci.response.Response(200, {"opc-request-id": "req"}, {"value": 1}, None)
        result = server.invoke_oci_api(client, name, params, result_mode="full")
        transport.assert_called_once()
        assert transport.call_args.kwargs["operation_name"] == name
        assert result["data"] == {"value": 1}
        assert result["opc_request_id"] == "req"
        if wording in ("unknown", "missing"):
            assert "lifecycle" not in result["result_meta"]
            continue
        lifecycle = result["result_meta"]["lifecycle"]
        assert lifecycle["status"] == "retired"
        assert "retired" in lifecycle["warning"]
        assert lifecycle["retirement_date"] == ("2023-10-10" if client == LANGUAGE else "2025-05-31")
        if client == LANGUAGE:
            assert lifecycle["replacement_operation"] == f"batch_{name}"


@pytest.mark.parametrize("sdk_failure", [True, False])
def test_advisory_preserves_sdk_and_projection_errors(monkeypatch, sdk_failure):
    transport = mock_sdk_transport(monkeypatch, LANGUAGE)
    if sdk_failure:
        transport.side_effect = RuntimeError("service unavailable")
    else:
        transport.return_value = oci.response.Response(202, {"Location": "/status"}, None, None)
    result = server.invoke_oci_api(
        LANGUAGE,
        "detect_language_entities",
        {"detect_language_entities_details": {"text": "example"}},
        fields=["id"],
    )
    transport.assert_called_once()
    meta = result["result_meta"]
    assert meta["lifecycle"]["replacement_operation"] == "batch_detect_language_entities"
    if sdk_failure:
        assert result["error"] == "service unavailable"
        assert "response_shaping_failed" not in meta
    else:
        assert "local response shaping failed" in result["error"]
        assert meta["response_shaping_failed"] and meta["location"] == "/status"


@pytest.mark.parametrize(
    ("doc", "status"),
    [
        ("This API is no longer functional.", "retired"),
        ("This operation was retired on 2023-10-10.", "retired"),
        ("This API will be retired on October 10, 2023.", "retired"),
        ("This API was retired on Feb 29th, 2024.", "retired"),
        ("This API was retired on 29 FEB 2024.", "retired"),
        ("This API was retired on Tuesday, 10 Oct 2999 00:00:00 GMT.", "deprecated"),
        ("This API was retired on February 29, 2023.", None),
        ("This API was retired on Mayhem 31, 2025.", None),
        ("This API was retired on Tuesday, 10 Oct 2023 25:00:00 GMT.", None),
        ("This API will be retired on 2999-10-10.", "deprecated"),
        ("This API will be retired on 2023-02-31.", None),
        ("This API may be retired.", None),
        ("This API is no longer functional in one region.", None),
        ("Returns records. This API was retired on 2023-10-10.", None),
        ("The optional parameter was retired on 2023-10-10.", None),
    ],
)
def test_only_explicit_operation_notices_affect_discovery(doc, status):
    info = server._operation_info(object, "get_example", doc)
    assert info.get("lifecycle", {}).get("status") == status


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


def test_replacement_requires_recommendation_and_existing_method():
    class ExampleClient:
        def batch_detect_entities(self):
            pass

    notice = "This API is retired.\n"
    unrelated = notice + "Do not use the batch API, BatchDetectEntities."
    missing = notice + "Use the batch API, BatchDetectEntities."
    for cls, doc in [(ExampleClient, unrelated), (object, missing)]:
        assert server._operation_info(cls, "detect_entities", doc)["lifecycle"] == {"status": "retired"}
