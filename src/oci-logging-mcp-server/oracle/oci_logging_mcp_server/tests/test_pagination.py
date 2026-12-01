"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from unittest.mock import MagicMock, patch

import oci
import oracle.oci_logging_mcp_server.server as server
import pytest
from fastmcp import Client

SEARCH_ARGS = {
    "time_start": "2025-01-01T00:00:00Z",
    "time_end": "2025-01-01T01:00:00Z",
    "search_query": "search *",
}


def search_page(events, next_page=None):
    """A real SDK response; the service sends the next page token in the opc-next-page header."""
    data = oci.loggingsearch.models.SearchResponse(
        results=[oci.loggingsearch.models.SearchResult(data={"event": event}) for event in events],
        summary=oci.loggingsearch.models.SearchResultSummary(result_count=len(events)),
    )
    headers = {"opc-next-page": next_page} if next_page else {}
    return oci.response.Response(200, headers, data, None)


@pytest.mark.asyncio
async def test_search_logs_next_page_reaches_last_page():
    mock_client = MagicMock()
    mock_client.search_logs.side_effect = [
        search_page(["first"], "page-2"),
        search_page(["second"], "page-3"),
        search_page(["third"]),
    ]
    with patch.object(server, "get_logging_search_client", return_value=mock_client):
        async with Client(server.mcp) as client:
            page = None
            for expected_event, expected_next_page in [
                ("first", "page-2"),
                ("second", "page-3"),
                ("third", None),
            ]:
                result = (
                    await client.call_tool("search_logs", {**SEARCH_ARGS, "limit": 1, "page": page})
                ).structured_content
                assert [r["data"]["event"] for r in result["results"]] == [expected_event]
                assert result["next_page"] == expected_next_page
                page = result["next_page"]

    calls = mock_client.search_logs.call_args_list
    assert [call.kwargs["page"] for call in calls] == [None, "page-2", "page-3"]
    for call in calls:
        details = call.kwargs["search_logs_details"]
        assert details.time_start == SEARCH_ARGS["time_start"]
        assert details.time_end == SEARCH_ARGS["time_end"]
        assert details.search_query == SEARCH_ARGS["search_query"]
        assert call.kwargs["limit"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("next_page", ["page-3", None])
async def test_search_logs_empty_page_returns_next_page(next_page):
    mock_client = MagicMock()
    mock_client.search_logs.return_value = search_page([], next_page)
    with patch.object(server, "get_logging_search_client", return_value=mock_client):
        async with Client(server.mcp) as client:
            result = (
                await client.call_tool("search_logs", {**SEARCH_ARGS, "page": "page-2"})
            ).structured_content

    assert result["results"] == []
    assert result["summary"]["result_count"] == 0
    assert result["next_page"] == next_page
    assert mock_client.search_logs.call_args.kwargs["page"] == "page-2"
