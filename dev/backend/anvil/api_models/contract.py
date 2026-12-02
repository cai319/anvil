"""``ContractRouter`` attaches documented response models."""
from __future__ import annotations

from fastapi import APIRouter

from .registry import RESPONSE_MODELS


def _resolve_response_class(name: str):
    from fastapi import Response

    return {"Response": Response}[name]


class ContractRouter(APIRouter):
    """APIRouter that attaches documented response models without filtering.

    The schema is registered under the route's success status code (200 unless
    ``status_code`` is set). Routes that already use ``response_model`` are not
    in the registry, so their behaviour is untouched.
    """

    def add_api_route(self, path, endpoint, **kwargs):  # type: ignore[override]
        spec = RESPONSE_MODELS.get(
            f"{endpoint.__module__}.{endpoint.__name__}")
        if spec is not None:
            status_code = kwargs.get("status_code") or 200
            responses = dict(kwargs.get("responses") or {})
            entry = dict(responses.get(status_code) or {})
            if isinstance(spec, dict):
                if spec.get("response_class"):
                    kwargs["response_class"] = _resolve_response_class(
                        str(spec["response_class"]))
                if spec.get("content"):
                    entry["content"] = spec["content"]
            else:
                entry.setdefault("model", spec)
            responses[status_code] = entry
            kwargs["responses"] = responses
        return super().add_api_route(path, endpoint, **kwargs)
