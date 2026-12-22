"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import asyncio
import json
import subprocess
import sys

import httpx
import pytest

from oracle.oci_pricing_mcp_server import server


def test_optional_enrichment_cannot_swallow_the_offline_guard(monkeypatch):
    monkeypatch.setattr(server, "ALT_CCY", "EUR")

    async def enrich():
        async with httpx.AsyncClient() as client:
            await server._enrich_with_alt_currency_if_zero(client, {"value": None}, "B123", "JPY")

    with pytest.raises(pytest.fail.Exception, match="Live HTTP is forbidden"):
        asyncio.run(enrich())


def test_environment_defaults_are_read_in_a_fresh_process(monkeypatch, tmp_path):
    for name, value in {
        "OCI_PRICING_DEFAULT_CCY": " jpy ",
        "OCI_PRICING_MAX_PAGES": "3",
        "OCI_PRICING_HTTP_TIMEOUT": "7.5",
        "OCI_PRICING_RETRIES": "4",
        "OCI_PRICING_BACKOFF": "0.25",
        "OCI_PRICING_ALT_CCY": " eur ",
    }.items():
        monkeypatch.setenv(name, value)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from oracle.oci_pricing_mcp_server import server as s; "
            "print(json.dumps([s.DEFAULT_CCY, s.DEFAULT_MAX_PAGES, s.DEFAULT_TIMEOUT, "
            "s._RETRIES, s._BACKOFF_BASE, s.ALT_CCY]))",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == ["JPY", 3, 7.5, 4, 0.25, "EUR"]


@pytest.mark.parametrize("currency", [None, " jPy "])
def test_sku_uses_default_or_normalized_currency_at_http_boundary(monkeypatch, currency):
    monkeypatch.setattr(server, "DEFAULT_CCY", "JPY")
    monkeypatch.setattr(server, "ALT_CCY", None)

    async def get(client, url, *, params, headers):
        assert url == "https://apexapps.oracle.com/pls/apex/cetools/api/v1/products/"
        assert params == {"partNumber": "B123", "currencyCode": "JPY"}
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "partNumber": "B123",
                        "prices": [
                            {"currencyCode": "JPY", "prices": [{"model": "PAYG", "value": 200}]}
                        ],
                    }
                ]
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    result = asyncio.run(server.pricing_get_sku(" B123 ", currency=currency))
    assert result == {
        "kind": "sku",
        "partNumber": "B123",
        "displayName": None,
        "metricName": None,
        "serviceCategory": None,
        "currencyCode": "JPY",
        "model": "PAYG",
        "value": 200,
    }


def test_page_limit_stops_a_continuing_listing(monkeypatch):
    calls = []

    async def get(client, url, *, params, headers):
        calls.append(url)
        return httpx.Response(
            200,
            json={
                "items": [{"partNumber": f"P{len(calls)}"}],
                "links": [{"rel": "next", "href": f"?offset={len(calls)}"}],
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    async def collect():
        async with httpx.AsyncClient() as client:
            return [item async for item in server.iter_all(client, "USD", 2)]

    assert asyncio.run(collect()) == [{"partNumber": "P1"}, {"partNumber": "P2"}]
    assert len(calls) == 2


@pytest.mark.parametrize("currency,limit,expected", [(None, 100, 20), (" jpy ", 0, 1)])
def test_search_normalizes_currency_and_clamps_result_count(monkeypatch, currency, limit, expected):
    monkeypatch.setattr(server, "DEFAULT_CCY", "JPY")
    monkeypatch.setattr(server, "ALT_CCY", None)
    items = [
        {
            "partNumber": f"P{index:02}",
            "displayName": f"Compute Shape {index}",
            "prices": [{"currencyCode": "JPY", "prices": [{"model": "PAYG", "value": 200}]}],
        }
        for index in range(25)
    ]

    async def get(client, url, *, params, headers):
        assert params["currencyCode"] == "JPY"
        found = items
        if "partNumber" in params:
            found = [item for item in items if item["partNumber"] == params["partNumber"]]
        return httpx.Response(200, json={"items": found}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    result = asyncio.run(server.pricing_search_name("Compute", currency=currency, limit=limit))
    assert result["kind"] == "search"
    assert result["currency"] == "JPY"
    assert result["returned"] == expected
    assert [item["partNumber"] for item in result["items"]] == [
        f"P{index:02}" for index in range(expected)
    ]
    assert all(item["currencyCode"] == "JPY" and item["value"] == 200 for item in result["items"])


def _priced_listing(prices):
    """Listing items P00, P01, ... with the given (currency, value) price each."""
    return [
        {
            "partNumber": f"P{index:02}",
            "displayName": f"Compute Shape {index}",
            "prices": [{"currencyCode": currency, "prices": [{"model": "PAYG", "value": value}]}],
        }
        for index, (currency, value) in enumerate(prices)
    ]


def _serve_listing(monkeypatch, items, fail_part_number=None, empty_details=False, details=None):
    """Answer listing and SKU requests from `items` (or `details` by part number);
    return the SKU lookups made."""
    monkeypatch.setattr(server, "DEFAULT_CCY", "USD")
    monkeypatch.setattr(server, "ALT_CCY", None)
    monkeypatch.setattr(server, "_RETRIES", 0)
    detail_lookups: list[str] = []

    async def get(client, url, *, params, headers):
        found = items
        if "partNumber" in params:
            detail_lookups.append(params["partNumber"])
            if params["partNumber"] == fail_part_number:
                raise httpx.ConnectError("connection refused", request=httpx.Request("GET", url))
            found = [item for item in items if item["partNumber"] == params["partNumber"]]
            if details is not None:
                found = details.get(params["partNumber"], [])
            if empty_details:
                found = []
        return httpx.Response(200, json={"items": found}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return detail_lookups


def _search(limit=5):
    return asyncio.run(
        server.pricing_search_name("Compute", currency="USD", limit=limit, require_priced=True)
    )


def test_search_require_priced_fills_the_limit_past_unpriced_hits(monkeypatch):
    unpriced = 3
    items = _priced_listing([("USD", 0 if index < unpriced else 10) for index in range(25)])
    detail_lookups = _serve_listing(monkeypatch, items)

    result = _search()

    assert result["returned"] == 5
    assert [item["partNumber"] for item in result["items"]] == [
        f"P{index:02}" for index in range(unpriced, unpriced + 5)
    ]
    assert "incomplete" not in result
    # Only the candidates needed to fill the limit are looked up, not the whole listing.
    assert detail_lookups == [f"P{index:02}" for index in range(unpriced + 5)]


def test_search_require_priced_ignores_prices_in_another_currency(monkeypatch):
    # P00 and P01 only have a EUR price; asking for USD must not count them as priced.
    items = _priced_listing([("EUR", 10), ("EUR", 10)] + [("USD", 10)] * 5)
    _serve_listing(monkeypatch, items)

    result = _search(limit=3)

    assert [item["partNumber"] for item in result["items"]] == ["P02", "P03", "P04"]
    assert all(item["currencyCode"] == "USD" for item in result["items"])


def test_search_require_priced_caps_sku_lookups_and_flags_incomplete(monkeypatch):
    # 100 zero-priced matches before the priced ones: stop after 3 lookups per requested item.
    items = _priced_listing([("USD", 0)] * 100 + [("USD", 10)] * 5)
    detail_lookups = _serve_listing(monkeypatch, items)

    result = _search(limit=5)

    assert len(detail_lookups) == 5 * server.REQUIRE_PRICED_LOOKUP_FACTOR
    assert result["returned"] == 0
    assert result["incomplete"] is True
    assert result["incompleteReason"] == "lookup-budget-exhausted"


def test_search_require_priced_ignores_prices_without_a_currency(monkeypatch):
    # P00 has a positive price with no currencyCode: simplify() labels it USD for display,
    # but it must not take a result slot before the explicitly priced P01.
    items = _priced_listing([(None, 10), ("USD", 10)])
    detail_lookups = _serve_listing(monkeypatch, items)

    result = _search(limit=1)

    assert [item["partNumber"] for item in result["items"]] == ["P01"]
    assert detail_lookups == ["P00", "P01"]


def test_search_require_priced_reads_matches_only_as_far_as_needed(monkeypatch):
    # A huge listing must not be deduplicated/simplified in full before the SKU lookups.
    items = _priced_listing([("USD", 10)] * 5000)
    _serve_listing(monkeypatch, items)
    simplified: list[str] = []
    original = server.simplify

    def simplify(x, prefer_currency=None):
        simplified.append(x.get("partNumber"))
        return original(x, prefer_currency)

    monkeypatch.setattr(server, "simplify", simplify)

    result = _search(limit=1)

    assert result["returned"] == 1
    assert "incomplete" not in result
    # The first match from the listing, then the same SKU again from its detail response
    assert simplified == ["P00", "P00"]


def test_search_require_priced_keeps_a_labelled_price_next_to_an_unlabelled_copy(monkeypatch):
    # Same SKU, name and value twice: first without a currency label, then labelled USD.
    # simplify() shows both as USD, so deduplication must not drop the labelled one.
    unlabelled, labelled = _priced_listing([("USD", 5), ("USD", 5)])
    unlabelled["prices"][0].pop("currencyCode")
    labelled["partNumber"] = unlabelled["partNumber"]
    labelled["displayName"] = unlabelled["displayName"]
    _serve_listing(monkeypatch, [unlabelled, labelled], empty_details=True)

    result = _search(limit=1)

    assert [(item["currencyCode"], item["value"]) for item in result["items"]] == [("USD", 5)]
    assert "incomplete" not in result


def test_search_require_priced_does_not_count_matches_without_a_sku(monkeypatch):
    # Rows without a SKU never cause a SKU request, so they must not use up the lookup budget.
    items = _priced_listing([("USD", 0)] * 3 + [("USD", 10)])
    for item in items[:3]:
        item["partNumber"] = None
    detail_lookups = _serve_listing(monkeypatch, items)

    result = _search(limit=1)

    assert [item["partNumber"] for item in result["items"]] == ["P03"]
    assert detail_lookups == ["P03"]
    assert "incomplete" not in result


def test_search_require_priced_flags_the_budget_only_when_a_lookup_was_needed(monkeypatch):
    # Budget spent on 3 unpriced SKUs: the 4th SKU would need a 4th request, so the
    # result says the search stopped early. Without a 4th match it is simply complete.
    items = _priced_listing([("USD", 0)] * 3 + [("USD", 10)])
    detail_lookups = _serve_listing(monkeypatch, items)

    stopped = _search(limit=1)

    assert detail_lookups == ["P00", "P01", "P02"]
    assert stopped["returned"] == 0
    assert stopped["incompleteReason"] == "lookup-budget-exhausted"

    _serve_listing(monkeypatch, items[:3])
    assert "incomplete" not in _search(limit=1)


@pytest.mark.parametrize("missing", [{}, {"partNumber": None}, {"partNumber": ""}])
def test_search_require_priced_checks_each_row_without_a_sku_on_its_own(monkeypatch, missing):
    # Rows without a SKU share the same (missing) key: the Storage price must not make the
    # zero-priced Compute row look priced, nor the zero-priced Storage row hide a real price.
    free, priced, unrelated, unrelated_free = _priced_listing(
        [("USD", 0), ("USD", 7), ("USD", 9), ("USD", 0)]
    )
    unrelated["displayName"] = unrelated_free["displayName"] = "Storage"
    items = [free, priced, unrelated, unrelated_free]
    for item in items:
        del item["partNumber"]
        item.update(missing)
    detail_lookups = _serve_listing(monkeypatch, items)

    result = _search()

    assert [(item["displayName"], item["value"]) for item in result["items"]] == [
        ("Compute Shape 1", 7)
    ]
    assert detail_lookups == []


@pytest.mark.parametrize("failure", [{"empty_details": True}, {"fail_part_number": "P00"}])
@pytest.mark.parametrize(
    ("matched", "other", "expected"),
    [("EUR", "USD", []), ("USD", "EUR", [("USD", 1)])],
)
def test_search_require_priced_checks_the_matched_row_of_a_duplicate_sku(
    monkeypatch, matched, other, expected, failure
):
    # Same SKU on two listing rows and no SKU detail: the price shown and the price checked
    # must both come from the row that matched the query.
    items = _priced_listing([(matched, 1), (other, 2)])
    items[1].update(partNumber="P00", displayName="Storage")
    _serve_listing(monkeypatch, items, **failure)

    result = _search()

    assert [(item["currencyCode"], item["value"]) for item in result["items"]] == expected


def test_search_counts_identical_enriched_results_once(monkeypatch):
    # Two listing rows for SKU A (one price unlabeled, one labeled USD) become the same item
    # once the SKU detail is applied; with limit=2 the result must be [A, B], not [A, A].
    unlabeled_a = _priced_listing([(None, 10)])[0]
    labeled_a, b = _priced_listing([("USD", 10), ("USD", 20)])
    labeled_a["partNumber"] = unlabeled_a["partNumber"] = "A"
    b["partNumber"] = "B"
    # SKU detail answers with the labeled row for A
    detail_lookups = _serve_listing(
        monkeypatch, [unlabeled_a, labeled_a, b], details={"A": [labeled_a], "B": [b]}
    )

    result = _search(limit=2)

    assert [item["partNumber"] for item in result["items"]] == ["A", "B"]
    assert "incomplete" not in result
    # The detail of A is fetched once and shared by both listing rows.
    assert detail_lookups == ["A", "B"]


@pytest.mark.parametrize(("limit", "expected"), [(2, ["A", "A"]), (3, ["A", "A", "B"])])
def test_search_default_mode_returns_one_result_per_listing_match(monkeypatch, limit, expected):
    # Without require_priced the tool returns the first `limit` listing matches, each enriched
    # via its SKU detail, as before: two distinct listing rows for SKU A that the SKU detail
    # turns into the same item stay two results, and the result is not cut short of `limit`.
    a_first, a_second, b = _priced_listing([("USD", 10), ("USD", 15), ("USD", 20)])
    a_first["partNumber"] = a_second["partNumber"] = "A"
    b["partNumber"] = "B"
    _serve_listing(monkeypatch, [a_first, a_second, b], details={"A": [a_first], "B": [b]})

    result = asyncio.run(
        server.pricing_search_name("Compute", currency="USD", limit=limit, require_priced=False)
    )

    assert [item["partNumber"] for item in result["items"]] == expected
    assert result["returned"] == limit
    assert "incomplete" not in result


@pytest.mark.parametrize("require_priced", [True, False])
def test_search_skips_a_malformed_price_instead_of_failing(monkeypatch, require_priced):
    # A non-scalar price value must not abort the search in either mode.
    items = _priced_listing([("USD", {"amount": 5}), ("USD", 10)])
    _serve_listing(monkeypatch, items)

    result = asyncio.run(
        server.pricing_search_name(
            "Compute", currency="USD", limit=1, require_priced=require_priced
        )
    )

    assert result["kind"] == "search"
    expected = ["P01"] if require_priced else ["P00"]
    assert [item["partNumber"] for item in result["items"]] == expected


def test_search_keeps_collected_prices_when_a_sku_lookup_fails(monkeypatch):
    items = _priced_listing([("USD", 10)] * 6)
    detail_lookups = _serve_listing(monkeypatch, items, fail_part_number="P02")

    result = _search(limit=5)

    assert result["kind"] == "search"
    assert [item["partNumber"] for item in result["items"]] == ["P00", "P01", "P02", "P03", "P04"]
    assert all(item["value"] == 10 for item in result["items"])
    assert result["incomplete"] is True
    assert result["incompleteReason"] == "sku-lookup-failed"
    # No more SKU lookups after the failure: the rest keep their listing price.
    assert detail_lookups == ["P00", "P01", "P02"]


@pytest.mark.parametrize(
    "href",
    [
        "http://apexapps.oracle.com/next",
        "https://evil.example/next",
        "//evil.example/next",
        "https://apexapps.oracle.com:444/next",
        "https://user@apexapps.oracle.com/next",
    ],
)
def test_continuation_rejects_untrusted_destinations(href):
    assert server._safe_next_url(href, server.API) is None
