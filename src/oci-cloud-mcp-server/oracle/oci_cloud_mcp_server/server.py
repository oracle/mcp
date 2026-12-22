"""
Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import difflib
import inspect
import json
import os
import re
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from itertools import islice
from logging import Logger
from types import ModuleType
from typing import Annotated, Any, Callable, Dict, List, Literal, NamedTuple, Optional, Tuple, get_args, get_origin

import oci
from oracle_mcp_common import IDCSHttpAuth, build_additional_user_agent, build_auth_context, build_idcs_http_auth
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from fastmcp.utilities.auth import parse_scopes

from . import __project__, __version__
from .utils import initAuditLogger

logger = Logger(__name__, level="INFO")
initAuditLogger(logger)

_SERVER_INSTRUCTIONS = inspect.cleandoc(
    """
    Thin MCP wrapper over the OCI Python SDK.
    Think in SDK terms: client_fqn -> operation -> params.
    Prefer direct describe_oci_operation / invoke_oci_api when you already know the call shape.
    If the client family is obvious but the method is fuzzy, use list_client_operations first.
    Use find_oci_api only as a fallback with short resource/action phrases like
    'list regions', 'launch instance', or 'vcn create', not full sentences.
    `oci.core.ComputeClient.list_instances(compartment_id='...')` maps to
    `client_fqn='oci.core.ComputeClient', operation='list_instances', params={'compartment_id': '...'}`.
    invoke_oci_api defaults to compact results for list, summarize, and paginated operations.
    Use result_mode="full" only when needed, and prefer fields=[...] for a few exact top-level fields.
    """
)

mcp = FastMCP(
    name=__project__,
    instructions=_SERVER_INSTRUCTIONS,
)

_MCP_INTEGRATION = os.getenv("OCI_MCP_INTEGRATION")
_http_auth: IDCSHttpAuth | None = None
known_paginated: set = {"get_rr_set"}
_MODEL_SUFFIXES = ("_details", "_config", "_configuration", "_source_details")
_DEFAULT_SUMMARY_ITEMS = 5
_DEFAULT_MODEL_FIELDS = 20
_SEARCH_QUERY_STOPWORDS = {
    "a",
    "an",
    "all",
    "cloud",
    "for",
    "in",
    "infrastructure",
    "oci",
    "of",
    "on",
    "oracle",
    "please",
    "the",
    "to",
    "with",
}
_FALLBACK_CLIENT_PREFERENCES = {
    "compartment": ("oci.identity.IdentityClient",),
    "compartments": ("oci.identity.IdentityClient",),
    "instance": ("oci.core.ComputeClient",),
    "instances": ("oci.core.ComputeClient",),
    "region": ("oci.identity.IdentityClient",),
    "regions": ("oci.identity.IdentityClient",),
    "shape": ("oci.core.ComputeClient",),
    "shapes": ("oci.core.ComputeClient",),
    "subnet": ("oci.core.VirtualNetworkClient",),
    "subnets": ("oci.core.VirtualNetworkClient",),
    "vcn": ("oci.core.VirtualNetworkClient",),
    "vcns": ("oci.core.VirtualNetworkClient",),
}


def _validate_client_fqn(client_fqn: str, *, require_client_class: bool = False) -> None:
    if not isinstance(client_fqn, str) or not client_fqn:
        raise ValueError("client_fqn must be a non-empty string")
    if not client_fqn.startswith("oci."):
        raise ValueError("client_fqn must reference an OCI SDK client under the 'oci.' namespace")
    if require_client_class and not client_fqn.rsplit(".", 1)[-1].endswith("Client"):
        raise ValueError("client_fqn must reference an OCI SDK client class ending in 'Client'")


def _get_oci_client_kwargs(signer=None):
    kwargs = {
        "circuit_breaker_strategy": oci.circuit_breaker.CircuitBreakerStrategy(
            failure_threshold=int(os.getenv("OCI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "10")),
            recovery_timeout=int(os.getenv("OCI_CIRCUIT_BREAKER_RECOVERY_TIMEOUT", "30")),
        ),
        "circuit_breaker_callback": lambda exc: logger.warning(
            "Circuit breaker triggered: %s", exc
        ),
    }
    if signer is not None:
        kwargs["signer"] = signer
    return kwargs


def _details_param_alias_for_operation(operation_name: str) -> Tuple[Optional[str], Optional[str]]:
    if not (operation_name.startswith("create_") or operation_name.startswith("update_")):
        return None, None
    _, _, op_rest = operation_name.partition("_")
    return f"{op_rest}_details", f"{operation_name}_details"


def _normalize_details_param_alias(
    params: Dict[str, Any],
    operation_name: str,
    *,
    accepted_param_names: Optional[set[str]] = None,
) -> Dict[str, Any]:
    src_key, dst_key = _details_param_alias_for_operation(operation_name)
    if not src_key or not dst_key or src_key not in params or dst_key in params:
        return dict(params)
    if accepted_param_names is not None and (dst_key not in accepted_param_names or src_key in accepted_param_names):
        return dict(params)
    normalized = dict(params)
    normalized[dst_key] = normalized.pop(src_key)
    return normalized


def _dedupe_preserve_order(values: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for value in values:
        if value and value not in seen:
            out.append(value)
            seen.add(value)
    return out


def _snake_to_camel(name: str) -> str:
    parts = name.split("_")
    return "".join(part.capitalize() for part in parts if part)


def _candidate_model_class_names(operation_name: str, param_name: str) -> List[str]:
    candidates: List[str] = []
    for suffix in _MODEL_SUFFIXES:
        if not param_name.endswith(suffix):
            continue
        candidates.append(_snake_to_camel(param_name))
        if suffix == "_details":
            src_key, _ = _details_param_alias_for_operation(operation_name)
            if operation_name.startswith("create_") and src_key and param_name == src_key:
                _, _, op_rest = operation_name.partition("_")
                candidates.insert(0, f"Create{_snake_to_camel(op_rest)}Details")
            elif operation_name.startswith("update_") and src_key and param_name == src_key:
                _, _, op_rest = operation_name.partition("_")
                candidates.insert(0, f"Update{_snake_to_camel(op_rest)}Details")
            else:
                base = _snake_to_camel(param_name[: -len(suffix)])
                if operation_name.startswith("create_"):
                    candidates.append(f"Create{base}Details")
                elif operation_name.startswith("update_"):
                    candidates.append(f"Update{base}Details")
        break
    return _dedupe_preserve_order(candidates)


def _get_service_module(service_name: str) -> ModuleType:
    # Only the SDK's own exports may select a service import.
    if service_name.startswith("_") or service_name not in getattr(oci, "__all__", ()):
        raise ValueError("Unknown OCI SDK service")
    service = getattr(oci, service_name)
    if not isinstance(service, ModuleType) or "models" not in vars(service).get("__all__", ()):
        raise ValueError("Expected an OCI SDK service with exported models")
    return service


def _get_client_class(client_fqn: str) -> Any:
    _validate_client_fqn(client_fqn, require_client_class=True)
    parts = client_fqn.split(".")
    if len(parts) not in (3, 4):
        raise ValueError("client_fqn must reference an exported OCI SDK service client")
    service = _get_service_module(parts[1])
    class_name = parts[-1]
    cls = vars(service).get(class_name)
    if class_name not in service.__all__ or not inspect.isclass(cls):
        raise ValueError("client_fqn must reference an exported OCI SDK service client class")
    if not cls.__module__.startswith(f"{service.__name__}.") or client_fqn not in {
        f"{service.__name__}.{class_name}", f"{cls.__module__}.{cls.__name__}",
    }:
        raise ValueError("client_fqn does not match the exported OCI SDK client identity")
    return cls


def _get_public_client_methods(cls: Any) -> List[Tuple[str, Callable[..., Any]]]:
    return [
        (name, member)
        for name, member in inspect.getmembers(cls, predicate=inspect.isfunction)
        if not name.startswith("_")
    ]


class UnknownOperationError(AttributeError):
    def __init__(self, client_fqn: str, operation: str, suggestions: List[str]):
        self.suggestions = suggestions
        message = f"Operation '{operation}' not found or is not public on client '{client_fqn}'"
        if suggestions:
            message += f". Similar operations: {', '.join(suggestions)}"
        super().__init__(message)


def _resolve_public_client_method(target: Any, client_fqn: str, operation_name: str) -> Callable[..., Any]:
    cls = target if inspect.isclass(target) else target.__class__
    public_methods = dict(_get_public_client_methods(cls))
    if operation_name not in public_methods:
        existing_attr = getattr(target, operation_name, None)
        if not operation_name.startswith("_") and existing_attr is not None and not callable(existing_attr):
            raise AttributeError(f"Attribute '{operation_name}' on client '{client_fqn}' is not callable")
        candidates = []
        for name, member in public_methods.items():
            _, doc = _inspect_method(member)
            if _operation_info(cls, name, doc).get("lifecycle", {}).get("status") != "retired":
                candidates.append(name)
        suggestions = difflib.get_close_matches(operation_name, candidates, n=5, cutoff=0.4)
        raise UnknownOperationError(client_fqn, operation_name, suggestions)

    method = getattr(target, operation_name)
    if not callable(method):
        raise AttributeError(f"Attribute '{operation_name}' on client '{client_fqn}' is not callable")
    return method


def _signature_to_display(operation_name: str, signature) -> str:
    if signature is None:
        return f"{operation_name}(...)"
    params = [param.replace(annotation=inspect.Signature.empty) for param in signature.parameters.values()]
    if params and params[0].name == "self":
        params = params[1:]
    display_signature = inspect.Signature(parameters=params)
    return f"{operation_name}{display_signature}"


def _import_models_module_from_client_fqn(client_fqn: str):
    cls = _get_client_class(client_fqn)
    return _get_service_module(cls.__module__.split(".")[1]).models


def _resolve_model_class(models_module: Any, class_name: str):
    if models_module is None or not isinstance(class_name, str):
        return None
    namespace = vars(models_module).get("__name__", "").split(".")
    if len(namespace) != 3 or namespace[0] != "oci" or namespace[2] != "models":
        return None
    cls = vars(models_module).get(f"{namespace[1]}_type_mapping", {}).get(class_name)
    return cls if inspect.isclass(cls) else None


def _get_model_schema_maps(model_class: Any) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    swagger_types = getattr(model_class, "swagger_types", None)
    attribute_map = getattr(model_class, "attribute_map", None)
    if isinstance(swagger_types, dict) and isinstance(attribute_map, dict):
        return swagger_types, attribute_map

    try:
        model_instance = model_class()
    except Exception:
        model_instance = None

    if model_instance is not None:
        if not isinstance(swagger_types, dict):
            swagger_types = getattr(model_instance, "swagger_types", None)
        if not isinstance(attribute_map, dict):
            attribute_map = getattr(model_instance, "attribute_map", None)

    return (
        swagger_types if isinstance(swagger_types, dict) else None,
        attribute_map if isinstance(attribute_map, dict) else None,
    )


def _resolve_model_class_from_fqn(fqn: str) -> Any:
    if not isinstance(fqn, str):
        raise ValueError("__model_fqn must be a fully-qualified OCI SDK model class name")
    parts = fqn.split(".")
    if len(parts) not in (4, 5) or parts[0] != "oci" or parts[2] != "models":
        raise ValueError("__model_fqn must reference an exported OCI SDK model class")
    models = _get_service_module(parts[1]).models
    cls = _resolve_model_class(models, parts[-1])
    if cls is None or fqn not in {f"{models.__name__}.{parts[-1]}", f"{cls.__module__}.{cls.__name__}"}:
        raise ValueError("__model_fqn must reference an exported OCI SDK model class")
    return cls


def _validate_model_hints(value: Any, models_module: Any) -> Any:
    """Resolve all explicit hints before any request model is constructed."""
    selected = None
    if isinstance(value, dict):
        for hint in ("__model_fqn", "__class_fqn", "__model", "__class"):
            if hint not in value:
                continue
            name = value[hint]
            if not isinstance(name, str) or not name:
                raise ValueError("Model hints must be non-empty strings")
            cls = (_resolve_model_class_from_fqn(name) if hint.endswith("_fqn")
                   else _resolve_model_class(models_module, name))
            if cls is None or (selected is not None and selected is not cls):
                raise ValueError("Unknown or conflicting OCI SDK model hints")
            selected = cls
            if hint.endswith("_fqn"):
                models_module = _get_service_module(cls.__module__.split(".")[1]).models
        for key, child in value.items():
            if key not in ("__model_fqn", "__class_fqn", "__model", "__class"):
                _validate_model_hints(child, models_module)
    elif isinstance(value, list):
        for child in value:
            _validate_model_hints(child, models_module)
    return selected


def _resolve_polymorphic_model_class(model_class: Any, mapping: Dict[str, Any], models_module: Any) -> Any:
    subtype_resolver = getattr(model_class, "get_subtype", None)
    if not callable(subtype_resolver):
        return model_class

    _, attribute_map = _get_model_schema_maps(model_class)
    discriminator_payload = dict(mapping)
    if isinstance(attribute_map, dict):
        for snake_name, api_name in attribute_map.items():
            if snake_name in mapping and api_name not in discriminator_payload:
                discriminator_payload[api_name] = mapping[snake_name]

    try:
        subtype_name = subtype_resolver(discriminator_payload)
    except Exception:
        return model_class

    subtype_class = _resolve_model_class(models_module, subtype_name) if models_module else None
    return subtype_class if inspect.isclass(subtype_class) and issubclass(subtype_class, model_class) else model_class


def _extract_expected_kwargs_from_source(method: Callable[..., Any]) -> Optional[set]:
    try:
        src = inspect.getsource(method)
    except Exception:
        return None
    try:
        match = re.search(r"expected_kwargs\s*=\s*\[\s*(.*?)\s*\]", src, re.DOTALL)
        if not match:
            return set()
        body = match.group(1)
        return set(re.findall(r"['\"]([a-zA-Z0-9_]+)['\"]", body))
    except Exception:
        return None


def _supports_pagination(method: Callable[..., Any], operation_name: str) -> bool:
    try:
        param_names = _extract_expected_kwargs_from_source(method) or set()
        try:
            param_names |= set(inspect.signature(method).parameters)
        except (TypeError, ValueError):
            pass
        if "page" in param_names or {"start_index", "count"} <= param_names:
            return True
        if operation_name == "list_objects" and {"start", "limit"} <= param_names:
            return True
    except Exception:
        pass

    return operation_name in known_paginated


def _score_query_match(
    query: str,
    *texts: str,
    query_tokens: Optional[List[str]] = None,
    normalized_query: Optional[str] = None,
) -> int:
    q = query.lower().strip()
    if not q:
        return 1
    tokens = query_tokens or _normalized_query_tokens(q)
    normalized_query = normalized_query or " ".join(tokens) or q
    haystack = " ".join(texts).lower()
    matched_tokens = [token for token in tokens if token in haystack]
    if q not in haystack and len(matched_tokens) < min(2, len(tokens)):
        return 0
    return (
        (100 if q in haystack else 0)
        + (20 * len(matched_tokens))
        + (20 if tokens and len(matched_tokens) == len(tokens) else 0)
        + int(difflib.SequenceMatcher(None, normalized_query, haystack).ratio() * 10)
    )


def _inspect_method(method: Callable[..., Any]) -> Tuple[Optional[inspect.Signature], str]:
    try:
        signature = inspect.signature(method)
    except Exception:
        signature = None
    try:
        doc = inspect.getdoc(method) or ""
    except Exception:
        doc = ""
    return signature, doc


_RETIREMENT_NOTICE = re.compile(
    r"(?:deprecated[.:]? )?this (?:api|operation|method) "
    r"(?:was deprecated(?: [a-z]+ [0-9]{4})? and )?"
    r"(?P<notice>is no longer functional|was retired|has been retired|is retired|will be retired)"
    r"(?: (?:as of |on )?(?P<date>.+))?",
    re.IGNORECASE,
)
_ENGLISH_MONTHS = {
    spelling: number
    for number, month in enumerate(
        "january february march april may june july august september october november december".split(), 1
    )
    for spelling in (month, month[:3])
}


def _parse_retirement_date(text: str) -> datetime:
    # SDK date names are English regardless of the host's LC_TIME setting.
    text = re.sub(r"(?<=[0-9])(?:st|nd|rd|th)\b", "", text.lower())
    hour = minute = second = 0
    if match := re.fullmatch(r"([a-z]+) (\d{1,2}), (\d{4})", text):
        month, day, year = match.groups()
    elif match := re.fullmatch(r"(\d{1,2}) ([a-z]{3}) (\d{4})", text):
        day, month, year = match.groups()
    elif match := re.fullmatch(
        r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday), "
        r"(\d{1,2}) ([a-z]{3}) (\d{4}) (\d{1,2}:\d{1,2}:\d{1,2}) gmt",
        text,
    ):
        day, month, year, clock = match.groups()
        hour, minute, second = map(int, clock.split(":"))
    else:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)

    if month not in _ENGLISH_MONTHS:
        raise ValueError("Unknown month in SDK retirement notice")
    return datetime(int(year), _ENGLISH_MONTHS[month], int(day), hour, minute, second, tzinfo=UTC)


def _retirement_notice(summary: str) -> Dict[str, str]:
    # Only accept a complete operation-level notice, never a mention in parameter docs.
    text = " ".join(summary.replace("*", "").split()).rstrip(".!")
    match = _RETIREMENT_NOTICE.fullmatch(text)
    if not match:
        return {}
    date_text = match["date"]
    if not date_text:
        return {} if match["notice"].lower() == "will be retired" else {"status": "retired"}

    try:
        retirement = _parse_retirement_date(date_text)
    except ValueError:
        return {}
    return {
        "status": "retired" if retirement <= datetime.now(UTC) else "deprecated",
        "retirement_date": retirement.date().isoformat(),
    }


def _operation_info(cls: type, name: str, doc: str) -> Dict[str, Any]:
    summary = doc.strip().partition("\n")[0]
    info: Dict[str, Any] = {"summary": summary}
    lifecycle = _retirement_notice(summary)
    if lifecycle:
        replacement = f"batch_{name}"
        sdk_name = re.escape(_snake_to_camel(replacement))
        # Only suggest a batch method explicitly recommended by the SDK on this client.
        recommendation = (
            rf"(?:we recommend you replace this API with|use) (?:the )?batch API[,:]?\s+`?{sdk_name}\b"
        )
        guidance = " ".join(doc.partition("\n")[2].split())
        if re.match(recommendation, guidance, re.IGNORECASE) and inspect.isfunction(
            inspect.getattr_static(cls, replacement, None)
        ):
            lifecycle["replacement_operation"] = replacement
            info["summary"] = f"{summary} Use {replacement} with its batch request model."
        info["lifecycle"] = lifecycle
    elif re.match(
        r"(?:\*{0,2}deprecated(?:[.:*]|$)|this api (?:was|is|has been) deprecated\b)",
        summary,
        re.IGNORECASE,
    ):
        info["lifecycle"] = {"status": "deprecated"}
    return info


def _split_query_tokens(text: str) -> List[str]:
    return [token for token in re.split(r"[\s._/-]+", text.lower().strip()) if token]


def _normalized_query_tokens(text: str) -> List[str]:
    raw_tokens = _split_query_tokens(text)
    return [token for token in raw_tokens if token not in _SEARCH_QUERY_STOPWORDS] or raw_tokens


def _score_discovery_match(
    query: str,
    client_fqn: str,
    operation_name: str,
    summary: str,
    *,
    query_tokens: Optional[List[str]] = None,
    normalized_query: Optional[str] = None,
) -> int:
    # Reserved for future search tuning if the thin fallback search needs extra help.
    # TODO(rg): Tradeoff note: because fallback search is intentionally thin now, some ambiguous
    # queries may resolve less helpfully than the heavier heuristic version did.
    # Revisit only if translator-first discovery adoption is insufficient or search
    # quality becomes a real user-facing issue.
    # The main discovery flow is translator-first and does not currently rely on this.
    query_tokens = query_tokens if query_tokens is not None else _normalized_query_tokens(query)
    normalized_query = normalized_query if normalized_query is not None else " ".join(query_tokens)
    score = _score_query_match(
        query,
        client_fqn,
        operation_name,
        summary,
        query_tokens=query_tokens,
        normalized_query=normalized_query,
    )
    if score <= 0:
        return 0

    normalized_operation = " ".join(_normalized_query_tokens(operation_name))
    if normalized_query and normalized_query == normalized_operation:
        score += 40

    if any(client_fqn in _FALLBACK_CLIENT_PREFERENCES.get(token, ()) for token in query_tokens):
        score += 12
    return score


@lru_cache(maxsize=1)
def _discover_client_classes() -> List[Tuple[str, Any]]:
    discovered: List[Tuple[str, Any]] = []
    for service_name in getattr(oci, "__all__", ()):
        try:
            service = _get_service_module(service_name)
        except ValueError:
            continue
        for class_name, cls in vars(service).items():
            if class_name in service.__all__ and class_name.endswith("Client") and inspect.isclass(cls):
                client_fqn = f"{service.__name__}.{class_name}"
                discovered.append((client_fqn, _get_client_class(client_fqn)))
    return sorted(discovered, key=lambda item: item[0])


def _get_http_config_and_signer() -> Tuple[Dict[str, Any], Any]:
    """Build caller-specific OCI SDK authentication for an HTTP request."""
    if _http_auth is None:
        raise RuntimeError("HTTP authentication policy has not been initialized.")
    access_token = get_access_token()
    request_auth = _http_auth.context_for(access_token.token if access_token else None)
    return request_auth.config, request_auth.signer


def _get_config_and_signer() -> Tuple[Dict[str, Any], Any]:
    """Resolve outbound OCI SDK authentication for the active transport."""
    if os.getenv("ORACLE_MCP_HOST") and os.getenv("ORACLE_MCP_PORT"):
        return _get_http_config_and_signer()

    auth_context = build_auth_context()
    return auth_context.config, auth_context.signer


def _import_client(client_fqn: str, *, additional_user_agent: str):
    cls = _get_client_class(client_fqn)
    auth_config, signer = _get_config_and_signer()
    config = {**auth_config, "additional_user_agent": additional_user_agent}
    client_kwargs = _get_oci_client_kwargs(signer)
    try:
        init_signature = inspect.signature(cls.__init__)
        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in init_signature.parameters.values()):
            return cls(config, **client_kwargs)
    except (TypeError, ValueError):
        return cls(config, **client_kwargs)

    filtered_kwargs = {key: value for key, value in client_kwargs.items() if key in init_signature.parameters}
    return cls(config, **filtered_kwargs)


def _annotation_to_type_name(annotation: Any) -> Optional[str]:
    if annotation is inspect.Signature.empty:
        return None
    if isinstance(annotation, str):
        return annotation
    origin = get_origin(annotation)
    if origin is list:
        inner = _annotation_to_type_name(get_args(annotation)[0]) or "Any"
        return f"list[{inner}]"
    if origin is dict:
        args = get_args(annotation)
        if len(args) == 2:
            key_type = _annotation_to_type_name(args[0]) or "Any"
            value_type = _annotation_to_type_name(args[1]) or "Any"
            return f"dict({key_type}, {value_type})"
    if origin is not None:
        args = [arg for arg in get_args(annotation) if arg is not type(None)]  # noqa: E721
        if len(args) == 1:
            return _annotation_to_type_name(args[0])
    if isinstance(annotation, type):
        return annotation.__name__
    rendered = str(annotation).replace("typing.", "")
    return rendered if rendered else None


def _coerce_primitive_value(value: Any, type_name: str) -> Any:
    normalized = type_name.strip().lower()
    if normalized in {"int", "integer", "long"}:
        if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
            return int(value.strip())
        if isinstance(value, float) and value.is_integer():
            return int(value)
    if normalized in {"float", "double", "number", "decimal"}:
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return value
    if normalized in {"bool", "boolean"} and isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y"}:
            return True
        if lowered in {"false", "0", "no", "n"}:
            return False
    if normalized in {"str", "string"} and isinstance(value, (int, float, bool)):
        return str(value)
    return value


def _resolve_model_class_from_type_name(type_name: str, models_module: Any) -> Any:
    if not type_name:
        return None
    model_class = _resolve_model_class(models_module, type_name) if models_module else None
    if inspect.isclass(model_class):
        return model_class
    if "." in type_name:
        try:
            return _resolve_model_class_from_fqn(type_name)
        except ValueError:
            return None
    return None


def _coerce_value_to_type(value: Any, type_name: Optional[str], models_module: Any) -> Any:
    if value is None or not type_name:
        return value

    coerced_primitive = _coerce_primitive_value(value, type_name)
    if coerced_primitive is not value:
        return coerced_primitive

    compact_type = type_name.replace(" ", "")
    list_match = re.fullmatch(r"list\[(.+)\]", compact_type)
    if list_match and isinstance(value, list):
        inner_type = list_match.group(1)
        return [_coerce_value_to_type(item, inner_type, models_module) for item in value]

    dict_match = re.fullmatch(r"dict\(([^,]+),(.+)\)", compact_type)
    if dict_match and isinstance(value, dict):
        value_type = dict_match.group(2)
        return {key: _coerce_value_to_type(item, value_type, models_module) for key, item in value.items()}

    if isinstance(value, dict):
        model_class = _resolve_model_class_from_type_name(type_name, models_module)
        if inspect.isclass(model_class):
            return _construct_model_from_mapping(
                value,
                models_module,
                [getattr(model_class, "__name__", type_name)],
            )

    return value


def _coerce_mapping_for_model_class(mapping: Dict[str, Any], models_module: Any, model_class: Any) -> Dict[str, Any]:
    swagger_types, _ = _get_model_schema_maps(model_class)
    if not isinstance(swagger_types, dict):
        return mapping
    return {
        key: _coerce_value_to_type(value, swagger_types.get(key), models_module)
        for key, value in mapping.items()
    }


def _coerce_params_to_method_types(client_fqn: str, method: Callable[..., Any], params: Dict[str, Any]) -> Dict[str, Any]:
    if not params:
        return {}
    models_module = _import_models_module_from_client_fqn(client_fqn)
    signature, doc = _inspect_method(method)
    doc_param_types = {
        name: type_name
        for type_name, name in re.findall(r":param\s+([^\s:]+)\s+([A-Za-z0-9_]+)\s*:", doc)
    }
    coerced: Dict[str, Any] = {}
    for key, value in params.items():
        type_name = doc_param_types.get(key)
        if signature and key in signature.parameters:
            annotation_type = _annotation_to_type_name(signature.parameters[key].annotation)
            if annotation_type and annotation_type != "Any":
                type_name = annotation_type
        coerced[key] = _coerce_value_to_type(value, type_name, models_module)
    return coerced


def _coerce_mapping_values(
    mapping: Dict[str, Any], models_module: Any, parent_prefix: Optional[str] = None
) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, val in mapping.items():
        if isinstance(val, dict):
            candidates: List[str] = []
            for suffix in _MODEL_SUFFIXES:
                if key.endswith(suffix):
                    base_camel = _snake_to_camel(key)
                    candidates.append(base_camel)
                    if parent_prefix:
                        candidates.append(f"{parent_prefix}{base_camel}Details")
                        candidates.append(f"{parent_prefix}{base_camel}")
                    break
            out[key] = _construct_model_from_mapping(val, models_module, candidates)
        elif isinstance(val, list):
            new_list = []
            for item in val:
                if isinstance(item, dict):
                    new_list.append(_construct_model_from_mapping(item, models_module, []))
                else:
                    new_list.append(item)
            out[key] = new_list
        else:
            out[key] = val
    return out


def _construct_model_from_mapping(
    mapping: Dict[str, Any], models_module: Any, candidate_classnames: List[str]
):
    hinted_cls = _validate_model_hints(mapping, models_module)
    if hinted_cls is not None and any(hint in mapping for hint in ("__model_fqn", "__class_fqn")):
        models_module = _get_service_module(hinted_cls.__module__.split(".")[1]).models
    clean = {k: v for k, v in mapping.items() if not k.startswith("__")}
    parent_prefix_hint: Optional[str] = None
    for cand in candidate_classnames:
        if isinstance(cand, str) and cand:
            if cand.endswith("Details"):
                parent_prefix_hint = cand[: -len("Details")]
                break
            if parent_prefix_hint is None:
                parent_prefix_hint = cand
    clean = _coerce_mapping_values(clean, models_module, parent_prefix_hint)
    if hinted_cls is not None:
        cls = hinted_cls
        cls = _resolve_polymorphic_model_class(cls, clean, models_module)
        if not any(hint in mapping for hint in ("__model_fqn", "__class_fqn")):
            swagger_types, _ = _get_model_schema_maps(cls)
            if isinstance(swagger_types, dict):
                clean = {key: value for key, value in clean.items() if key in swagger_types}
        coerced_clean = _coerce_mapping_for_model_class(clean, models_module, cls)
        try:
            return oci.util.from_dict(cls, coerced_clean)
        except Exception:
            try:
                return cls(**coerced_clean)
            except Exception:
                return mapping
    if models_module:
        for candidate in candidate_classnames:
            cls = _resolve_model_class(models_module, candidate)
            if inspect.isclass(cls):
                cls = _resolve_polymorphic_model_class(cls, clean, models_module)
                filtered_clean = clean
                swagger_types, _ = _get_model_schema_maps(cls)
                if isinstance(swagger_types, dict):
                    filtered_clean = {k: v for k, v in clean.items() if k in swagger_types}
                filtered_clean = _coerce_mapping_for_model_class(filtered_clean, models_module, cls)
                try:
                    return oci.util.from_dict(cls, filtered_clean)
                except Exception:
                    try:
                        return cls(**filtered_clean)
                    except Exception:
                        continue
    return mapping


def _coerce_params_to_oci_models(client_fqn: str, operation: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if not params:
        return {}
    models_module = _import_models_module_from_client_fqn(client_fqn)
    normalized_params = _normalize_details_param_alias(params, operation)
    out: Dict[str, Any] = {}
    for key, val in normalized_params.items():
        if isinstance(val, dict):
            candidates = _candidate_model_class_names(operation, key)
            out[key] = _construct_model_from_mapping(val, models_module, candidates)
        elif isinstance(val, list):
            new_list = []
            for item in val:
                if isinstance(item, dict):
                    if any(hint in item for hint in ("__model_fqn", "__model", "__class_fqn", "__class")):
                        new_list.append(_construct_model_from_mapping(item, models_module, []))
                    else:
                        new_list.append(item)
                else:
                    new_list.append(item)
            out[key] = new_list
        else:
            out[key] = val
    return out


def _describe_model_class(model_class: Any, max_fields: int = _DEFAULT_MODEL_FIELDS) -> Dict[str, Any]:
    swagger_types, _ = _get_model_schema_maps(model_class)
    fields = list(swagger_types.keys()) if isinstance(swagger_types, dict) else []

    return {
        "name": getattr(model_class, "__name__", str(model_class)),
        "field_count": len(fields),
        "fields": fields[:max_fields],
        "fields_truncated": len(fields) > max_fields,
    }


def _describe_operation(
    client_fqn: str, operation_name: str, *, max_model_fields: int = _DEFAULT_MODEL_FIELDS
) -> Dict[str, Any]:
    cls = _get_client_class(client_fqn)
    method = _resolve_public_client_method(cls, client_fqn, operation_name)

    signature, doc = _inspect_method(method)
    signature_display = _signature_to_display(operation_name, signature)
    expected_kwargs = sorted(_extract_expected_kwargs_from_source(method) or [])
    required_params: List[Dict[str, Any]] = []
    optional_params: List[Dict[str, Any]] = []
    request_models: List[Dict[str, Any]] = []
    param_aliases: List[Dict[str, str]] = []
    models_module = _import_models_module_from_client_fqn(client_fqn)

    src_key, dst_key = _details_param_alias_for_operation(operation_name)
    if src_key and dst_key:
        param_aliases.append({"from": src_key, "to": dst_key})

    if signature is not None:
        for param in signature.parameters.values():
            if param.name == "self":
                continue
            if param.kind == inspect.Parameter.VAR_KEYWORD:
                continue

            info: Dict[str, Any] = {
                "name": param.name,
                "kind": param.kind.name.lower(),
                "type": _annotation_to_type_name(param.annotation) or "Any",
            }
            if param.default is inspect.Signature.empty:
                required_params.append(info)
            else:
                info["default"] = "None" if param.default is None else repr(param.default)
                optional_params.append(info)

            if not models_module:
                continue
            candidate_names = _candidate_model_class_names(operation_name, param.name)
            if not candidate_names:
                continue
            model_class = None
            for candidate_name in candidate_names:
                model_class = _resolve_model_class(models_module, candidate_name)
                if inspect.isclass(model_class):
                    break
            if inspect.isclass(model_class):
                request_models.append(
                    {
                        "param": param.name,
                        "candidates": candidate_names,
                        "model": _describe_model_class(model_class, max_model_fields),
                    }
                )

    return {
        "client": client_fqn,
        "operation": operation_name,
        **_operation_info(cls, operation_name, doc),
        "signature": signature_display,
        "supports_pagination": _supports_pagination(method, operation_name),
        "required_params": required_params,
        "optional_params": optional_params,
        "accepted_kwargs": expected_kwargs,
        "request_models": request_models,
        "parameter_aliases": param_aliases,
    }


def _extract_paginated_items(response_data: Any) -> Tuple[Any, Optional[str], Any]:
    if isinstance(response_data, oci.dns.models.RecordCollection) or isinstance(response_data, oci.dns.models.RRSet):
        return response_data.items or [], "dns", response_data.__class__
    if isinstance(response_data, oci.object_storage.models.ListObjects):
        return response_data.objects or [], "object_storage", None
    if isinstance(response_data, list):
        return response_data, None, None
    schema = getattr(response_data, "swagger_types", {})
    # SDK arrays may be unset on an empty page. Keep their collection identity
    # so a valid continuation is followed and the legacy output shape is stable.
    results = getattr(response_data, "results", None)
    if results is not None or schema.get("results", "").startswith("list["):
        return results if results is not None else [], None, None
    items = getattr(response_data, "items", None)
    if (items is not None and not callable(items)) or schema.get("items", "").startswith("list["):
        return items if items is not None else [], None, None

    # Native envelopes declare their record arrays in the SDK model schema.
    # Do not guess among multiple arrays (e.g. schemas is SCIM metadata).
    fields = [name for name, kind in schema.items() if kind.startswith("list[") and name != "schemas"]
    if "resources" in fields:
        fields = ["resources"]
    if len(fields) == 1:
        field = fields[0]
        return getattr(response_data, field) or [], field, response_data
    return None, None, None


def _summarize_serialized_data(data: Any, sample_size: int) -> Dict[str, Any]:
    if isinstance(data, list):
        sample = data[:sample_size]
        keys = []
        for item in sample:
            if isinstance(item, dict):
                keys.extend(item.keys())
        return {
            "kind": "list",
            "item_count": len(data),
            "sample": sample,
            "sample_count": len(sample),
            "sample_truncated": len(data) > len(sample),
            "sample_item_keys": sorted(set(keys)),
        }
    if isinstance(data, dict):
        keys = list(data.keys())
        sample: Dict[str, Any] = {}
        for key in keys[:sample_size]:
            value = data[key]
            if isinstance(value, list):
                sample[key] = {"kind": "list", "item_count": len(value)}
            elif isinstance(value, dict):
                sample[key] = {"kind": "object", "keys": list(value.keys())[:sample_size]}
            else:
                sample[key] = value
        return {
            "kind": "object",
            "keys": keys,
            "sample": sample,
            "sample_truncated": len(keys) > len(sample),
        }
    return {"kind": type(data).__name__, "value": data}


def _serialize_oci_data(data: Any) -> Any:
    def ensure_jsonable(obj: Any) -> Any:
        if obj is None or isinstance(obj, (str, int, float, bool)):
            return obj
        if isinstance(obj, (list, tuple)):
            return [ensure_jsonable(x) for x in obj]
        if isinstance(obj, dict):
            return {k: ensure_jsonable(v) for k, v in obj.items()}
        try:
            json.dumps(obj)
            return obj
        except Exception:
            return str(obj)

    try:
        converted = oci.util.to_dict(data)
    except Exception:
        converted = data
    return ensure_jsonable(converted)


class FieldProjectionError(ValueError):
    def __init__(self, message: str, requested_fields: List[str], available_fields: List[str]):
        super().__init__(message)
        self.requested_fields = requested_fields
        self.available_fields = available_fields


def _project_top_level_fields(
    serialized_data: Any, fields: Optional[List[str]]
) -> Tuple[Any, List[str], List[str], List[str]]:
    if fields is None:
        return serialized_data, [], [], []

    if isinstance(serialized_data, dict):
        available_fields = sorted(serialized_data)
        is_list = False
    elif isinstance(serialized_data, list):
        if not serialized_data:
            return [], fields, [], []
        available_fields = sorted({key for item in serialized_data if isinstance(item, dict) for key in item})
        is_list = True
    else:
        raise ValueError("fields can only be used with object responses or lists of objects")

    matched_fields = [field for field in fields if field in available_fields]
    if not matched_fields:
        raise FieldProjectionError(
            "None of the requested fields matched top-level response fields. "
            f"Requested: {fields}. Available: {available_fields[:20]}",
            requested_fields=fields,
            available_fields=available_fields,
        )
    unmatched_fields = [field for field in fields if field not in available_fields]
    if is_list:
        projected_data = [
            {field: item[field] for field in matched_fields if field in item} if isinstance(item, dict) else item
            for item in serialized_data
        ]
    else:
        projected_data = {field: serialized_data[field] for field in matched_fields}
    return projected_data, matched_fields, unmatched_fields, available_fields


def _align_params_to_signature(
    method: Callable[..., Any], operation_name: str, params: Dict[str, Any]
) -> Dict[str, Any]:
    try:
        sig = inspect.signature(method)
        param_names = set(sig.parameters.keys())
    except Exception:
        return params

    return _normalize_details_param_alias(params, operation_name, accepted_param_names=param_names)


@dataclass
class _ResponseMetadata:
    request_id: Optional[str] = None
    receipt: Optional[Dict[str, Any]] = None
    pagination: Dict[str, Any] = field(default_factory=dict)

    def record(self, response: Any) -> None:
        self.request_id = None
        self.receipt = {}
        status = getattr(response, "status", None)
        if type(status) is int:
            self.receipt["http_status"] = status
        headers = getattr(response, "headers", None)
        if not isinstance(headers, Mapping):
            return
        for key, value in headers.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
                continue
            name = key.lower()
            if name == "opc-request-id":
                self.request_id = value
            elif name in {"opc-work-request-id", "location", "retry-after"}:
                self.receipt[name.replace("-", "_")] = value


def _call_with_pagination_if_applicable(
    method: Callable[..., Any],
    params: Dict[str, Any],
    operation_name: str,
    max_results: Optional[int] = None,
    uses_pagination: Optional[bool] = None,
    response_metadata: Optional[_ResponseMetadata] = None,
) -> Tuple[Any, Optional[str], bool]:
    if response_metadata is None:
        response_metadata = _ResponseMetadata()
    if uses_pagination is None:
        uses_pagination = _supports_pagination(method, operation_name)
    if uses_pagination:
        logger.info(f"Using paginator for operation {operation_name}")
        call_params = dict(params)
        requested_limit = call_params.get("limit")
        remaining_items = max_results
        aggregated_results: List[Any] = []
        is_dns_record_collection = False
        dns_record_collection_class = None
        is_list_objects_response = False
        list_objects_prefixes = set()
        more_results_available = False
        native_field = None
        native_envelope = None
        visited = {(name, params[name]) for name in ("page", "start", "start_index") if name in params}
        page_metadata = []
        collection_seen = False

        while remaining_items is None or remaining_items > 0:
            if remaining_items is not None:
                if isinstance(requested_limit, int) and requested_limit > 0:
                    call_params["limit"] = min(requested_limit, remaining_items)
                else:
                    call_params.pop("limit", None)
                if isinstance(params.get("count"), int) and params["count"] > 0:
                    call_params["count"] = min(params["count"], remaining_items)

            # A failed request must not inherit the previous page's receipt.
            response_metadata.receipt = None
            call_result = oci.retry.DEFAULT_RETRY_STRATEGY.make_retrying_call(method, **call_params)
            response_metadata.record(call_result)
            response_data = call_result.data if hasattr(call_result, "data") else call_result
            available_slots = remaining_items

            current_items, collection_kind, collection_class = _extract_paginated_items(response_data)
            if current_items is None:
                if collection_seen:
                    raise ValueError("Pagination response changed from a collection to a non-collection")
                # A page/limit argument does not imply a collection response.
                # Keep aggregate/scalar payloads intact and expose any continuation.
                response_metadata.pagination["collection_paginated"] = False
                if getattr(call_result, "next_page", None):
                    response_metadata.pagination["next_page"] = call_result.next_page
                return (
                    response_data,
                    response_metadata.request_id,
                    bool(getattr(call_result, "has_next_page", False)),
                )
            collection_seen = True
            if getattr(response_data, "swagger_types", None):
                record_field = (
                    "objects" if collection_kind == "object_storage" else
                    "items" if collection_kind == "dns" else
                    collection_kind or ("results" if hasattr(response_data, "results") else "items")
                )
                page_metadata.append({
                    key: value for key, value in _serialize_oci_data(response_data).items() if key != record_field
                })
            if collection_kind == "dns":
                is_dns_record_collection = True
                dns_record_collection_class = collection_class
            elif collection_kind == "object_storage":
                is_list_objects_response = True
                if response_data.prefixes:
                    list_objects_prefixes.update(response_data.prefixes)
            elif collection_kind:
                native_field = collection_kind
                if native_envelope is None:
                    native_envelope = copy(collection_class)

            if not hasattr(current_items, "__len__") or not hasattr(current_items, "__getitem__"):
                current_items = list(current_items)
            current_count = len(current_items)
            aggregated_results.extend(islice(current_items, available_slots))
            if available_slots is not None and current_count > available_slots:
                more_results_available = True
            if remaining_items is not None:
                remaining_items -= current_count

            if native_field == "resources" and params.get("count") == 0:
                # SCIM count=0 requests only the total, not traversal of resources.
                more_results_available = bool(getattr(response_data, "total_results", 0))
                break

            next_param = "page"
            next_value = getattr(call_result, "next_page", None)
            if is_list_objects_response:
                next_param = "start"
                next_value = getattr(response_data, "next_start_with", None)
            elif native_field == "resources" and (
                "start_index" in params or "count" in params or next_value is None
            ):
                start_index = getattr(response_data, "start_index", None)
                total_results = getattr(response_data, "total_results", None)
                if isinstance(start_index, int) and isinstance(total_results, int):
                    accepted_params = _extract_expected_kwargs_from_source(method) or set()
                    accepted_params |= set(inspect.signature(method).parameters)
                    if "start_index" not in accepted_params:
                        # Search offsets belong in request models, not SDK kwargs.
                        # Preserve this page for manual continuation in that contract.
                        more_results_available = more_results_available or start_index + current_count <= total_results
                        break
                    next_param = "start_index"
                    next_value = start_index + current_count
                    if next_value > total_results:
                        next_value = None
                    elif current_count == 0:
                        raise ValueError("SCIM pagination made no progress before total_results was reached")
            elif getattr(call_result, "has_next_page", False) and next_value is None:
                raise ValueError("Paginated response has no usable next-page token")

            if remaining_items is not None and remaining_items <= 0:
                more_results_available = more_results_available or next_value is not None
                # A backend token cannot resume records discarded within a page.
                if next_value is not None and current_count <= available_slots:
                    response_metadata.pagination[next_param] = next_value
                break
            if next_value is None:
                break
            continuation = (next_param, next_value)
            if continuation in visited or call_params.get(next_param) == next_value:
                raise ValueError("Pagination returned a repeated continuation")
            visited.add(continuation)
            call_params[next_param] = next_value
            if next_param == "start_index":
                call_params.pop("page", None)

        if is_dns_record_collection:
            data = dns_record_collection_class(items=aggregated_results)
        elif is_list_objects_response:
            data = oci.object_storage.models.ListObjects(
                objects=aggregated_results,
                prefixes=list(list_objects_prefixes),
            )
        elif native_envelope is not None:
            setattr(native_envelope, native_field, aggregated_results)
            if native_field == "resources":
                native_envelope.items_per_page = len(aggregated_results)
            data = native_envelope
        else:
            data = aggregated_results
        if page_metadata:
            response_metadata.pagination["page_metadata"] = page_metadata
        return data, response_metadata.request_id, more_results_available

    call_params = _normalize_details_param_alias(params, operation_name)

    try:
        logger.debug(f"_call_with_pagination_if_applicable call_params keys: {list(call_params.keys())}")
        logger.debug(f"op: {operation_name}")
        response = method(**call_params)
    except TypeError as exc:
        msg = str(exc)
        if "unexpected keyword argument" in msg and (
            operation_name.startswith("create_") or operation_name.startswith("update_")
        ):
            try:
                bad_kw = msg.split("'")[1]
                expected_src, alt_key = _details_param_alias_for_operation(operation_name)
                if expected_src and alt_key and bad_kw == expected_src and expected_src in call_params:
                    new_params = dict(call_params)
                    new_params.pop(expected_src, None)
                    response = method(**new_params)
                else:
                    raise
            except Exception:
                raise
        else:
            raise

    response_metadata.record(response)
    data = response.data if hasattr(response, "data") else response
    return data, response_metadata.request_id, False


def _build_param_error_hints(
    method: Callable[..., Any], operation_name: str, params: Dict[str, Any], error_text: str
) -> Dict[str, Any]:
    signature, _ = _inspect_method(method)
    expected_param_names = (
        [
            param.name
            for param in signature.parameters.values()
            if param.name != "self" and param.kind != inspect.Parameter.VAR_KEYWORD
        ]
        if signature is not None
        else []
    )

    accepted_kwargs = sorted(_extract_expected_kwargs_from_source(method) or [])
    hints: Dict[str, Any] = {"signature": _signature_to_display(operation_name, signature)}
    bad_kw_match = re.search(r"unexpected keyword argument '([^']+)'", error_text)
    if bad_kw_match:
        bad_kw = bad_kw_match.group(1)
        suggestions = difflib.get_close_matches(
            bad_kw,
            expected_param_names + accepted_kwargs,
            n=5,
            cutoff=0.4,
        )
        hints["invalid_param"] = bad_kw
        if suggestions:
            hints["parameter_suggestions"] = suggestions

    if expected_param_names:
        hints["expected_params"] = expected_param_names
    if accepted_kwargs:
        hints["accepted_kwargs"] = accepted_kwargs

    src_key, dst_key = _details_param_alias_for_operation(operation_name)
    if src_key and dst_key and (src_key in params or dst_key in expected_param_names):
        hints["parameter_aliases"] = [{"from": src_key, "to": dst_key}]

    return hints


class _OperationMatch(NamedTuple):
    score: int
    client: str
    name: str
    info: Dict[str, Any]
    signature: Optional[inspect.Signature]


def _search_operations(
    clients: List[Tuple[str, Any]], query: str, *, include_retired: bool = False
) -> Tuple[List[_OperationMatch], Optional[Dict[str, str]]]:
    tokens = _normalized_query_tokens(query)
    normalized = " ".join(tokens)
    # Match a full SDK name without dropping stopwords from resource names.
    literal = query.strip().lower()
    requested = "_".join(_split_query_tokens(query))
    matches = []
    retirement = None
    replacement = None
    for client, cls in clients:
        for name, member in _get_public_client_methods(cls):
            signature, doc = _inspect_method(member)
            info = _operation_info(cls, name, doc)
            lifecycle = info.get("lifecycle", {})
            if not include_retired and lifecycle.get("status") == "retired":
                if name == requested:
                    retirement = lifecycle
                    replacement = (client, lifecycle.get("replacement_operation"))
                continue
            score = _score_discovery_match(
                query, client, name, info["summary"], query_tokens=tokens, normalized_query=normalized
            )
            if score > 0:
                matches.append(_OperationMatch(score, client, name, info, signature))

    matches.sort(key=lambda m: (m.name != literal, -m.score, m.client, m.name))
    # An exact visible match on another client takes precedence over a retirement.
    if retirement and not any(m.name == requested for m in matches):
        return [m for m in matches if (m.client, m.name) == replacement], retirement
    return matches, None


@mcp.tool(
    description=(
        "Thin keyword/resource-action fallback search across OCI Python SDK client methods. "
        "For a retired name, check the top-level lifecycle and use only the documented replacement if present. "
        "Use this only when you cannot infer a plausible client class or method well enough to call "
        "list_client_operations or describe_oci_operation first."
    )
)
def find_oci_api(
    query: Annotated[
        str,
        "Short SDK-oriented resource/action query such as 'list regions', 'launch instance', or 'vcn create'. "
        "Reduce requests to concise search terms; do not pass full sentences. This is an escape hatch, not the "
        "normal first step.",
    ],
    client_fqn: Annotated[
        Optional[str],
        "Optional fully-qualified client class to narrow the search, e.g. 'oci.core.ComputeClient'.",
    ] = None,
    limit: Annotated[int, "Maximum matches to return. Keep this small (3-5) for initial discovery."] = 5,
    include_params: Annotated[bool, "Include compact signatures for each match."] = False,
) -> dict:
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if not query or not query.strip():
        raise ValueError("query must be non-empty")
    if client_fqn:
        _validate_client_fqn(client_fqn, require_client_class=True)
        client_entries = [(client_fqn, _get_client_class(client_fqn))]
    else:
        client_entries = _discover_client_classes()

    matches, retirement = _search_operations(client_entries, query)
    limited_matches = [
        {
            "client_fqn": match.client,
            "operation": match.name,
            **match.info,
            **({"params": _signature_to_display(match.name, match.signature)} if include_params else {}),
        }
        for match in matches[:limit]
    ]
    logger.info(f"find_oci_api query='{query}' returned {len(limited_matches)} matches")
    return {
        "query": query,
        "client_filter": client_fqn,
        "total_matches": len(matches),
        "matches": limited_matches,
        **({"lifecycle": retirement} if retirement else {}),
    }


@mcp.tool(
    description=(
        "Describe a specific OCI Python SDK client method, including required params, "
        "optional params, pagination behavior, aliases, and request model hints."
    )
)
def describe_oci_operation(
    client_fqn: Annotated[str, "Fully-qualified client class, e.g. 'oci.core.VirtualNetworkClient'"],
    operation: Annotated[str, "Operation name, e.g. 'create_vcn' or 'list_instances'"],
    max_model_fields: Annotated[int, "Maximum number of model fields to include per request model hint."] = (
        _DEFAULT_MODEL_FIELDS
    ),
) -> dict:
    if max_model_fields < 1:
        raise ValueError("max_model_fields must be >= 1")
    _validate_client_fqn(client_fqn, require_client_class=True)
    return _describe_operation(client_fqn, operation, max_model_fields=max_model_fields)


@mcp.tool(
    description=(
        "Invoke an OCI Python SDK client method by fully-qualified client class and operation name. "
        "Lifecycle warnings in result_meta.lifecycle never block or redirect explicit calls. Equivalent Python "
        "`oci.core.ComputeClient.list_instances(compartment_id='...')` maps to "
        "`client_fqn='oci.core.ComputeClient', operation='list_instances', "
        "params={'compartment_id': '...'}`. The default result_mode='auto' keeps list, summarize, and paginated results compact."
    )
)
def invoke_oci_api(
    client_fqn: Annotated[str, "Fully-qualified client class, e.g. 'oci.core.ComputeClient'"],
    operation: Annotated[str, "Client method/operation name, e.g. 'list_instances' or 'get_instance'"],
    params: Annotated[
        Optional[Dict[str, Any]],
        "Keyword arguments for the SDK method (JSON object). These are the snake_case kwargs you would pass in Python.",
    ] = None,
    fields: Annotated[
        Optional[List[str]],
        "Optional top-level response fields to project after serialization, e.g. "
        "['id', 'display_name', 'lifecycle_state']. This shapes the returned payload only; "
        "it does not change the SDK call contract.",
    ] = None,
    max_results: Annotated[
        Optional[int],
        "Optionally limit returned records for paginated operations, or trim top-level lists after serialization.",
    ] = None,
    result_mode: Annotated[
        Literal["auto", "full", "summary"],
        "Use 'auto' for compact defaults, 'summary' for a compact structural summary, or 'full' for the full payload.",
    ] = "auto",
) -> dict:
    validated_method = None
    lifecycle = None
    response_metadata = _ResponseMetadata()
    try:
        if max_results is not None and max_results < 1:
            raise ValueError("max_results must be >= 1")
        if fields is not None:
            if not isinstance(fields, list) or not all(isinstance(field, str) and field.strip() for field in fields):
                raise ValueError("fields must contain only non-empty strings")
            normalized_fields = list(dict.fromkeys(field.strip() for field in fields))
            if not normalized_fields:
                raise ValueError("fields must contain at least one non-empty string")
        else:
            normalized_fields = None
        _validate_client_fqn(client_fqn, require_client_class=True)
        validated_class = _get_client_class(client_fqn)
        validated_method = _resolve_public_client_method(validated_class, client_fqn, operation)

        _, doc = _inspect_method(validated_method)
        lifecycle = _operation_info(validated_class, operation, doc).get("lifecycle")
        if lifecycle:
            lifecycle["warning"] = f"The SDK marks {operation} as {lifecycle['status']}."
            if replacement := lifecycle.get("replacement_operation"):
                lifecycle["warning"] += f" See describe_oci_operation for {replacement}."

        input_params = params or {}
        _validate_model_hints(input_params, _import_models_module_from_client_fqn(client_fqn))
        typed_params = _coerce_params_to_method_types(client_fqn, validated_method, input_params)
        final_params = _align_params_to_signature(
            validated_method,
            operation,
            _coerce_params_to_oci_models(client_fqn, operation, typed_params),
        )

        additional_user_agent = build_additional_user_agent(
            __project__,
            __version__,
            tool_name="invoke_oci_api",
            integration=_MCP_INTEGRATION,
        )
        client = _import_client(client_fqn, additional_user_agent=additional_user_agent)
        method = _resolve_public_client_method(client, client_fqn, operation)
        uses_pagination = _supports_pagination(method, operation)
        logger.debug(f"invoke_oci_api final_params keys: {list(final_params.keys())}")
        logger.debug(f"op: {operation}")
        data, opc_request_id, has_more_results = _call_with_pagination_if_applicable(
            method,
            final_params,
            operation,
            max_results,
            uses_pagination=uses_pagination,
            response_metadata=response_metadata,
        )
        if response_metadata.pagination.pop("collection_paginated", True) is False:
            uses_pagination = False

        serialized_data = _serialize_oci_data(data)
        projected_data, matched_fields, unmatched_fields, available_fields = _project_top_level_fields(
            serialized_data, normalized_fields
        )

        effective_result_mode = result_mode
        if result_mode == "auto":
            effective_result_mode = (
                "summary"
                if uses_pagination or operation.startswith("list_") or operation.startswith("summarize_")
                else "full"
            )

        if max_results is not None and isinstance(projected_data, list):
            has_more_results = has_more_results or len(projected_data) > max_results

        result_meta: Dict[str, Any] = {
            "result_mode": effective_result_mode,
            "pagination_used": uses_pagination,
            "has_more_results": has_more_results,
            "truncated": has_more_results,
            **(response_metadata.receipt or {}),
            **response_metadata.pagination,
            **({"lifecycle": lifecycle} if lifecycle else {}),
        }
        if max_results is not None:
            result_meta["max_results"] = max_results
        if normalized_fields is not None:
            result_meta["fields"] = matched_fields
            if unmatched_fields:
                result_meta["unmatched_fields"] = unmatched_fields
                result_meta["available_fields"] = available_fields

        if effective_result_mode == "summary":
            rendered_data = _summarize_serialized_data(projected_data, max_results or _DEFAULT_SUMMARY_ITEMS)
        else:
            trim_limit = None if uses_pagination else max_results
            if trim_limit is not None and isinstance(projected_data, list):
                rendered_data = projected_data[:trim_limit]
            else:
                rendered_data = projected_data
            if isinstance(projected_data, list):
                result_meta["returned_items"] = len(rendered_data)
                if not (uses_pagination and has_more_results):
                    result_meta["total_items"] = len(projected_data)

        result = {
            "client": client_fqn,
            "operation": operation,
            "params": input_params,
            "opc_request_id": opc_request_id,
            "data": rendered_data,
            "result_meta": result_meta,
        }
        logger.info(f"invoke_oci_api success: client={client_fqn} op={operation} opc_request_id={opc_request_id}")
        return result
    except Exception as exc:
        logger.error(f"Error invoking OCI API {client_fqn}.{operation}: {exc}")
        error_result = {
            "client": client_fqn,
            "operation": operation,
            "params": params or {},
            "error": str(exc),
        }
        if response_metadata.receipt is not None:
            error_result["opc_request_id"] = response_metadata.request_id
            error_result["result_meta"] = {**response_metadata.receipt, "response_shaping_failed": True}
            error_result["error"] = f"OCI returned a response, but local response shaping failed. {exc}"
        if lifecycle:
            error_result.setdefault("result_meta", {})["lifecycle"] = lifecycle
        if isinstance(exc, FieldProjectionError):
            error_result["requested_fields"] = exc.requested_fields
            error_result["available_fields"] = exc.available_fields
        error_text = str(exc)
        needs_param_hints = any(clue in error_text for clue in ("unexpected keyword argument", "required positional argument"))
        if isinstance(exc, UnknownOperationError) and exc.suggestions:
            error_result["suggested_operations"] = exc.suggestions
        elif validated_method is not None and needs_param_hints and response_metadata.receipt is None:
            error_result.update(_build_param_error_hints(validated_method, operation, params or {}, error_text))
        return error_result


@mcp.tool(
    description=(
        "List public callable OCI Python SDK methods for a given client class. Prefer this over find_oci_api when "
        "you already know the likely client family. Retired methods are hidden unless include_retired is true."
    )
)
def list_client_operations(
    client_fqn: Annotated[str, "Fully-qualified client class, e.g. 'oci.core.ComputeClient'"],
    query: Annotated[
        Optional[str],
        "Optional keyword/resource filter to keep the result compact, e.g. 'instance' or 'launch'.",
    ] = None,
    limit: Annotated[Optional[int], "Optional maximum number of operations to return."] = None,
    include_params: Annotated[bool, "Include compact method signatures in the response."] = True,
    include_retired: Annotated[bool, "Include retired operations for migration guidance."] = False,
) -> dict:
    if limit is not None and limit < 1:
        raise ValueError("limit must be >= 1")

    _validate_client_fqn(client_fqn, require_client_class=True)
    cls = _get_client_class(client_fqn)
    matches, retirement = _search_operations([(client_fqn, cls)], query or "", include_retired=include_retired)
    operations = [
        {
            "name": match.name,
            **match.info,
            **({"params": _signature_to_display(match.name, match.signature)} if include_params else {}),
        }
        for match in matches[:limit]
    ]

    logger.info(f"Found {len(operations)} operations on {client_fqn}")
    return {
        "client": client_fqn,
        "operations": operations,
        **({"lifecycle": retirement} if retirement else {}),
    }


@mcp.tool(
    description=(
        "List OCI Python SDK client classes discoverable in the current environment. "
        "Prefer direct SDK-shaped calls or find_oci_api for task-oriented requests; use this for capability "
        "discovery or debugging."
    )
)
def list_oci_clients() -> dict:
    clients = [
        {
            "client_fqn": client_fqn,
            "module": client_fqn.rsplit(".", 1)[0],
            "class": getattr(cls, "__name__", client_fqn.rsplit(".", 1)[-1]),
        }
        for client_fqn, cls in _discover_client_classes()
    ]
    return {"count": len(clients), "clients": clients}


def main():
    global _http_auth

    host = os.getenv("ORACLE_MCP_HOST")
    port = os.getenv("ORACLE_MCP_PORT")

    if not (host and port):
        mcp.run()
        return
    required_scopes = parse_scopes(os.getenv("IDCS_REQUIRED_SCOPES")) or (
        f"openid profile email oci_mcp.{__project__.removeprefix('oracle.oci-').removesuffix('-mcp-server').replace('-', '_')}.invoke".split()
    )
    _http_auth = build_idcs_http_auth(required_scopes)
    mcp.auth = _http_auth.provider
    mcp.run(transport="http", host=host, port=int(port))


if __name__ == "__main__":
    main()
