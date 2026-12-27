from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.infrastructure.observability import logger
from backend.services import identity_service
from backend.services.agent_service.memory import MemoryConflict, account_memory, manage_memory

from .activity import router as activity_router
from .schemas import (
    ChangePasswordRequest,
    LoginRequest,
    MemoryResponse,
    MemoryUpdate,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)


class AuthRoute(APIRoute):
    """避免 FastAPI 默认的校验错误回显密码或完整请求体。"""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid authentication request.") from None

        return handle


router = APIRouter(prefix="/auth", tags=["auth"], route_class=AuthRoute)
router.include_router(activity_router)


def _user_response(user) -> UserResponse:
    return UserResponse.model_validate(
        {
            "id": user.id,
            "uid": user.uid,
            "email": user.email,
            "is_active": user.is_active,
            "is_admin": identity_service.is_admin_user(user),
            "created_at": user.created_at,
        }
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(payload: RegisterRequest, session: AsyncSession = Depends(get_db)):
    try:
        user = await identity_service.register_user(session, email=str(payload.email), password=payload.password)
    except identity_service.EmailAlreadyRegistered as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _user_response(user)


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, session: AsyncSession = Depends(get_db)):
    try:
        user, token = await identity_service.login_user(session, email=str(payload.email), password=payload.password)
    except identity_service.InvalidCredentials as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except identity_service.AccountDisabled as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return TokenResponse(access_token=token, user=_user_response(user))


@router.get("/me", response_model=UserResponse)
async def me(current_user: AuthenticatedUser):
    logger.info("Current user requested: user_id=%s.", current_user.id)
    return _user_response(current_user)


@router.get("/me/memory", response_model=MemoryResponse)
async def get_memory(response: Response, current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await account_memory(session, current_user.uid)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None


@router.post("/me/memory", response_model=MemoryResponse)
async def save_memory(
    payload: MemoryUpdate, response: Response, current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        memory = await manage_memory(session, current_user.uid, **payload.model_dump())
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except MemoryConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    result = MemoryResponse.model_validate(memory)
    await session.commit()
    return result


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    current_user: AuthenticatedUser,
    session: AsyncSession = Depends(get_db),
):
    try:
        await identity_service.change_password(
            session, current_user, payload.current_password.get_secret_value(), payload.new_password.get_secret_value(),
        )
    except identity_service.InvalidCredentials as exc:
        raise HTTPException(400, str(exc)) from exc
    except identity_service.InvalidNewPassword as exc:
        raise HTTPException(422, str(exc)) from exc
    except identity_service.CredentialsChanged as exc:
        raise HTTPException(409, str(exc)) from exc
