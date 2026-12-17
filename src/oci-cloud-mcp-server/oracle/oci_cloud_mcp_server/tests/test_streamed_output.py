"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from io import BytesIO
from unittest.mock import Mock

import oci
import pytest
from fastmcp import Client
from oci._vendor.requests import Response as SDKStreamResponse
from oci.fleet_software_update import FleetSoftwareUpdateClient, models

from oracle.oci_cloud_mcp_server import server

FSU_CLIENT = "oci.fleet_software_update.FleetSoftwareUpdateClient"
PRECHECK_ACTION_ID = "<precheck-action-ocid>"
FAILED_JOB_ID = "<failed-job-ocid>"
STREAM_LIMIT = 16 * 1024


@pytest.fixture
def fsu_transport(monkeypatch):
    # Exercise the real SDK operations without configuring credentials or sending requests.
    sdk_client = FleetSoftwareUpdateClient.__new__(FleetSoftwareUpdateClient)
    sdk_client.retry_strategy = None
    sdk_client.base_client = Mock()
    sdk_client.base_client.get_preferred_retry_strategy.return_value = oci.retry.NoneRetryStrategy()
    monkeypatch.setattr(server, "_import_client", lambda _: sdk_client)
    return sdk_client.base_client.call_api


def sdk_response(data):
    return oci.response.Response(200, {"opc-request-id": "example-request"}, data, None)


def sdk_stream(payload):
    stream = SDKStreamResponse()
    stream.status_code = 200
    stream.headers["Content-Type"] = "application/x-yaml"
    stream.raw = BytesIO(payload)
    stream.raw.read = Mock(wraps=stream.raw.read)
    stream.close = Mock(wraps=stream.close)
    return stream


async def invoke(client, operation, params, **options):
    result = await client.call_tool("invoke_oci_api", {
        "client_fqn": FSU_CLIENT,
        "operation": operation,
        "params": params,
        **options,
    })
    return result.data


@pytest.mark.asyncio
async def test_failed_precheck_example(fsu_transport):
    action = models.PrecheckAction(id=PRECHECK_ACTION_ID, lifecycle_state="FAILED")
    job = models.FsuJobSummary(id=FAILED_JOB_ID, display_name="example precheck", lifecycle_state="FAILED")
    stream = sdk_stream(b"message: simulated precheck failure\n")
    fsu_transport.side_effect = [
        sdk_response(action),
        sdk_response(models.FsuJobCollection(items=[job])),
        sdk_response(stream),
    ]

    async with Client(server.mcp) as client:
        action_result = await invoke(
            client, "get_fsu_action", {"fsu_action_id": PRECHECK_ACTION_ID},
            fields=["id", "type", "lifecycle_state"],
        )
        assert action_result["data"] == {"id": PRECHECK_ACTION_ID, "type": "PRECHECK", "lifecycle_state": "FAILED"}
        jobs_result = await invoke(
            client, "list_fsu_jobs",
            {"fsu_action_id": action_result["data"]["id"], "lifecycle_state": "FAILED", "limit": 10},
            fields=["id", "display_name", "lifecycle_state"], max_results=10, result_mode="full",
        )
        assert jobs_result["data"] == [
            {"id": FAILED_JOB_ID, "display_name": "example precheck", "lifecycle_state": "FAILED"},
        ]
        output = await invoke(
            client, "get_fsu_job_output_content",
            {"fsu_job_id": jobs_result["data"][0]["id"]}, result_mode="full",
        )

    assert output["data"] == {"text": "message: simulated precheck failure\n", "content_type": "application/x-yaml"}
    assert output["opc_request_id"] == "example-request"
    assert output["result_meta"]["truncated"] is False
    action_call, jobs_call, output_call = (call.kwargs for call in fsu_transport.call_args_list)
    assert [call["method"] for call in (action_call, jobs_call, output_call)] == ["GET", "GET", "GET"]
    assert action_call["path_params"]["fsuActionId"] == PRECHECK_ACTION_ID
    assert jobs_call["query_params"]["fsuActionId"] == PRECHECK_ACTION_ID
    assert jobs_call["query_params"]["lifecycleState"] == "FAILED"
    assert output_call["path_params"]["fsuJobId"] == FAILED_JOB_ID
    assert output_call["response_type"] == "stream"
    stream.close.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "expected", "mode", "truncated"), [
    (b"", "", "auto", False),
    (b"a" * STREAM_LIMIT, "a" * STREAM_LIMIT, "full", False),
    (b"a" * (3 * STREAM_LIMIT), "a" * STREAM_LIMIT, "summary", True),
    (b"a" * (STREAM_LIMIT - 1) + "é".encode(), "a" * (STREAM_LIMIT - 1), "auto", True),
], ids=["empty", "exact-cap", "oversized", "split-utf8"])
async def test_action_output_stream_preview(fsu_transport, payload, expected, mode, truncated):
    stream = sdk_stream(payload)
    fsu_transport.return_value = sdk_response(stream)

    async with Client(server.mcp) as client:
        result = await invoke(
            client, "get_fsu_action_output_content", {"fsu_action_id": PRECHECK_ACTION_ID}, result_mode=mode,
        )

    data = result["data"]["sample"] if mode == "summary" else result["data"]
    assert data["text"] == expected
    meta = result["result_meta"]
    assert meta["has_more_results"] is truncated
    assert meta["truncated"] is truncated
    assert meta["pagination_used"] is False
    assert "next_page" not in meta
    stream.close.assert_called_once_with()
    if truncated:
        assert stream.raw.closed
    if len(payload) > 2 * STREAM_LIMIT:
        assert sum(call.args[0] for call in stream.raw.read.call_args_list) < len(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(("payload", "read_error", "expected_error"), [
    (b"\xff", None, "OCI SDK stream does not contain a UTF-8 text preview."),
    (b"binary\x00content", None, "OCI SDK stream does not contain a UTF-8 text preview."),
    (b"", OSError("simulated stream read failure"), "simulated stream read failure"),
], ids=["invalid-utf8", "binary", "read-failure"])
async def test_output_stream_errors_close_response(fsu_transport, payload, read_error, expected_error):
    stream = sdk_stream(payload)
    stream.raw.read.side_effect = read_error
    fsu_transport.return_value = sdk_response(stream)

    async with Client(server.mcp) as client:
        result = await invoke(client, "get_fsu_job_output_content", {"fsu_job_id": FAILED_JOB_ID})

    assert result["error"] == expected_error
    assert "data" not in result
    stream.close.assert_called_once_with()
