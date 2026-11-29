"""Authenticated evaluation endpoints with owner-scoped service operations."""

from collections.abc import Callable
from typing import Any, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Request

from api.auth.dependencies import auth_service, current_user
from api.auth.service import AuthService, Principal
from api.files.dependencies import file_service
from api.files.service import FileService
from api.middleware.errors import ApiError, ErrorCode
from api.models import (
    EvaluationCreateRequest,
    EvaluationReusePreviewRequest,
    EvaluationUpdateRequest,
    EvaluationVersionCreateRequest,
)
from api.routes.evaluation_options import evaluation_options_service
from api.schemas import ApiResponse, EvaluationResponse, PaginatedData, ProgressInfo
from api.services import EvaluationService
from api.services.evaluation_options_service import EvaluationOptionsService
from api.services.evaluation_reuse import build_plan, public_preview
from src.task_manager import EvaluationConcurrencyLimitExceeded

router = APIRouter(prefix="/api/v1", tags=["evaluations"])
T = TypeVar("T")


def evaluation_service(request: Request) -> EvaluationService:
    return cast(EvaluationService, request.app.state.evaluations)


def call(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except EvaluationConcurrencyLimitExceeded as exc:
        raise ApiError(str(exc), ErrorCode.QUOTA_EXCEEDED, 429) from None
    except ValueError as exc:
        # Service errors contain task state/IDs only, never provider credentials.
        raise HTTPException(404 if "not found" in str(exc).lower() else 400, str(exc)) from None


def _create_evaluation(
    request: EvaluationCreateRequest,
    principal: Principal,
    auth: AuthService,
    service: EvaluationService,
    files: FileService,
    options: EvaluationOptionsService | None = None,
    *,
    dataset_version_id: str | None = None,
) -> ApiResponse[EvaluationResponse]:
    auth.owned_key(request.api_key_id, principal.user_id)
    if dataset_version_id is not None:
        _, dataset = files.store.dataset_version(principal.user_id, dataset_version_id)
        if not set(request.problem_ids).issubset(problem["problem_id"] for problem in dataset):
            raise HTTPException(400, "Selected problems must belong to the dataset version")
    elif options is not None:
        options.selected_problems(principal.user_id, request.problem_ids, require_all=True)
    creation_options: dict[str, Any] = {"auth": auth} if request.reuse_history else {}
    if dataset_version_id is None:
        result = call(
            lambda: service.create_evaluation(request, principal.user_id, **creation_options)
        )
    else:
        result = call(
            lambda: service.create_evaluation(
                request,
                principal.user_id,
                dataset_version_id=dataset_version_id,
                **creation_options,
            )
        )
    try:
        files.store.register_run(result.evaluation_id, principal.user_id)
    except Exception:
        service.delete_evaluation(result.evaluation_id, principal.user_id)
        raise
    auth.audit("evaluation_create", principal.user_id, result.evaluation_id)
    return ApiResponse(success=True, data=result, message="Evaluation created successfully")


@router.post("/evaluations", status_code=201)
def create_evaluation(
    request: EvaluationCreateRequest,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
    files: FileService = Depends(file_service),
) -> ApiResponse[EvaluationResponse]:
    return _create_evaluation(request, principal, auth, service, files)


@router.post("/evaluations/reuse-preview")
def preview_evaluation_reuse(
    request: EvaluationReusePreviewRequest,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[dict]:
    from api.db.models import Evaluation

    auth.owned_key(request.api_key_id, principal.user_id)
    draft = Evaluation(
        id="preview",
        user_id=principal.user_id,
        problem_ids=list(request.problem_ids),
        strategy_names=list(request.strategy_names),
        model=request.model,
        api_key_id=request.api_key_id,
        generation_timeout_seconds=request.generation_timeout_seconds,
        enable_quality_analysis=request.enable_quality_analysis,
        budget_cap_usd=request.budget_cap_usd,
        dataset_version_id=getattr(request, "dataset_version_id", None),
    )
    if request.reuse_history:
        preview = call(
            lambda: public_preview(build_plan(draft, service._session_factory, auth=auth))
        )
    else:
        total = len(request.problem_ids) * len(request.strategy_names)
        preview = {"total_units": total, "reused_units": 0, "new_units": total, "units": []}
    return ApiResponse(success=True, data=preview, message="Reuse preview computed")


@router.post("/evaluations/with-selection", status_code=201)
def create_evaluation_with_selection(
    request: EvaluationCreateRequest,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
    files: FileService = Depends(file_service),
    options: EvaluationOptionsService = Depends(evaluation_options_service),
) -> ApiResponse[EvaluationResponse]:
    return _create_evaluation(request, principal, auth, service, files, options)


@router.post("/evaluations/with-dataset-version", status_code=201)
def create_evaluation_with_dataset_version(
    request: EvaluationVersionCreateRequest,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
    files: FileService = Depends(file_service),
) -> ApiResponse[EvaluationResponse]:
    return _create_evaluation(
        request, principal, auth, service, files, dataset_version_id=request.dataset_version_id
    )


@router.get("/evaluations")
def list_evaluations(
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
    principal: Principal = Depends(current_user),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[PaginatedData[EvaluationResponse]]:
    limit = limit if 1 <= limit <= 100 else 20
    offset = max(0, offset)
    results, total = service.list_evaluations(
        principal.user_id, status=status, limit=limit, offset=offset
    )
    data = PaginatedData(
        items=results, total=total, limit=limit, offset=offset, has_more=offset + limit < total
    )
    return ApiResponse(success=True, data=data, message="Evaluations retrieved successfully")


@router.get("/evaluations/{evaluation_id}")
def get_evaluation(
    evaluation_id: str,
    principal: Principal = Depends(current_user),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[EvaluationResponse]:
    result = call(lambda: service.get_evaluation(evaluation_id, principal.user_id))
    return ApiResponse(success=True, data=result, message="Evaluation retrieved successfully")


@router.patch("/evaluations/{evaluation_id}")
def update_evaluation(
    evaluation_id: str,
    request: EvaluationUpdateRequest,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[EvaluationResponse]:
    result = call(lambda: service.update_evaluation(evaluation_id, request, principal.user_id))
    auth.audit("evaluation_update", principal.user_id, evaluation_id)
    return ApiResponse(success=True, data=result, message="Evaluation updated successfully")


@router.delete("/evaluations/{evaluation_id}", status_code=204)
def delete_evaluation(
    evaluation_id: str,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
    files: FileService = Depends(file_service),
) -> None:
    call(
        lambda: service.delete_evaluation(
            evaluation_id,
            principal.user_id,
            lambda: files.delete_run(evaluation_id, principal.user_id),
        )
    )
    auth.audit("evaluation_delete", principal.user_id, evaluation_id)


def start_owned_evaluation(
    evaluation_id: str,
    principal: Principal,
    auth: AuthService,
    service: EvaluationService,
) -> EvaluationResponse:
    """Apply the same credential, admission and audit rules to both HTTP entry points."""
    key_id = call(lambda: service.credential_id(evaluation_id, principal.user_id))
    auth.owned_key(key_id, principal.user_id)
    result = call(lambda: service.start_evaluation(evaluation_id, principal.user_id))
    auth.audit("evaluation_start", principal.user_id, evaluation_id)
    return result


@router.post("/evaluations/{evaluation_id}/start", status_code=202)
def start_evaluation(
    evaluation_id: str,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[EvaluationResponse]:
    result = start_owned_evaluation(evaluation_id, principal, auth, service)
    return ApiResponse(success=True, data=result, message="Evaluation started successfully")


@router.get("/evaluations/{evaluation_id}/progress")
def get_evaluation_progress(
    evaluation_id: str,
    principal: Principal = Depends(current_user),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[ProgressInfo]:
    progress = call(lambda: service.get_progress(evaluation_id, principal.user_id))
    return ApiResponse(success=True, data=progress, message="Progress retrieved successfully")


@router.post("/evaluations/{evaluation_id}/cancel")
def cancel_evaluation(
    evaluation_id: str,
    principal: Principal = Depends(current_user),
    auth: AuthService = Depends(auth_service),
    service: EvaluationService = Depends(evaluation_service),
) -> ApiResponse[EvaluationResponse]:
    result = call(lambda: service.cancel_evaluation(evaluation_id, principal.user_id))
    auth.audit("evaluation_cancel", principal.user_id, evaluation_id)
    return ApiResponse(success=True, data=result, message="Evaluation cancelled successfully")
