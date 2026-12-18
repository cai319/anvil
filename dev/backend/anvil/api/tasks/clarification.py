"""Task brief clarification lifecycle (thin adapters, #486)."""
from __future__ import annotations

from fastapi import Depends, Request, Response

from ...deps import Auth, get_auth, get_db, require_human
from ...schemas import (
    ClarificationAcceptQuestionsIn, ClarificationBriefEditIn,
    ClarificationConfirmIn, ClarificationDraftIn, ClarificationImportIn,
    ClarificationResolveQuestionIn, ClarificationSkipIn,
    ClarificationStartIn,
)
from ...services.use_cases import clarification as clarification_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.get("/{tid}/clarification")
def get_clarification(tid: str, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    return clarification_use_cases.get_state(conn, principal_of(auth), tid)


@router.get("/{tid}/clarification/ledger")
def get_clarification_ledger(tid: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return clarification_use_cases.read_ledger(conn, principal_of(auth), tid)


@router.post("/{tid}/clarification/start", status_code=201)
def start_clarification(tid: str, request: Request, response: Response,
                        body: ClarificationStartIn | None = None,
                        conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return clarification_use_cases.start_clarification(
        conn, principal_of(auth), tid, body, hooks=hooks)


@router.put("/{tid}/clarification/draft")
def save_clarification_draft(tid: str, body: ClarificationDraftIn,
                             request: Request, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return clarification_use_cases.save_draft(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/clarification/draft/validate")
def validate_clarification_draft(tid: str, body: ClarificationDraftIn,
                                 conn=Depends(get_db),
                                 auth: Auth = Depends(get_auth)):
    return clarification_use_cases.validate_draft(
        conn, principal_of(auth), tid, body)


@router.post("/{tid}/clarification/questions/accept")
def accept_clarification_questions(
        tid: str, request: Request,
        body: ClarificationAcceptQuestionsIn | None = None,
        conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return clarification_use_cases.accept_open_questions(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/clarification/questions/resolve")
def resolve_clarification_question(tid: str,
                                   body: ClarificationResolveQuestionIn,
                                   request: Request, conn=Depends(get_db),
                                   auth: Auth = Depends(get_auth)):
    return clarification_use_cases.resolve_question(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/clarification/confirm")
def confirm_clarification(tid: str, body: ClarificationConfirmIn,
                          request: Request, response: Response,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return clarification_use_cases.confirm(
        conn, principal_of(auth), tid, body, hooks=hooks)


@router.post("/{tid}/clarification/skip")
def skip_clarification(tid: str, request: Request, response: Response,
                       body: ClarificationSkipIn | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return clarification_use_cases.skip(
        conn, principal_of(auth), tid, body, hooks=hooks)


@router.put("/{tid}/clarification/brief")
def edit_clarification_brief(tid: str, body: ClarificationBriefEditIn,
                             request: Request, response: Response,
                             conn=Depends(get_db),
                             auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return clarification_use_cases.edit_brief(
        conn, principal_of(auth), tid, body, hooks=hooks)


@router.get("/{tid}/clarification/workspace-brief")
def preview_workspace_brief(tid: str, conn=Depends(get_db),
                            auth: Auth = Depends(require_human)):
    return clarification_use_cases.preview_workspace_brief(
        conn, principal_of(auth), tid)


@router.post("/{tid}/clarification/import")
def import_workspace_brief(tid: str, body: ClarificationImportIn,
                           request: Request, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    return clarification_use_cases.import_workspace_brief(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/{tid}/clarification/versions")
def clarification_versions(tid: str, conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    return clarification_use_cases.versions(conn, principal_of(auth), tid)
