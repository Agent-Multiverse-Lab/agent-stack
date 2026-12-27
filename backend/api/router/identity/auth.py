from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.services.memory import MemoryConflict, account_memory, manage_memory
from backend.api.dependencies.auth import AuthenticatedUser
from backend.database import get_db
from backend.database.repositories import UserRepository
from backend.utils import logger
from backend.utils.auth import (
    create_access_token,
    hash_password,
    is_admin_user,
    verify_password,
)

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
            "is_admin": is_admin_user(user),
            "created_at": user.created_at,
        }
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(payload: RegisterRequest, session: AsyncSession = Depends(get_db)):
    email = str(payload.email).lower()
    logger.info("Registration requested: email=%s.", email)
    user_repository = UserRepository(session)
    existing_user = await user_repository.get_by_email(email)
    if existing_user is not None:
        logger.warning(
            "Registration rejected; email already exists: %s.",
            email,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already exists.",
        )

    user = await user_repository.create(
        email=email,
        password_hash=hash_password(payload.password),
    )
    await session.commit()
    await session.refresh(user)
    logger.info("User registered: user_id=%s.", user.id)
    return _user_response(user)


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, session: AsyncSession = Depends(get_db)):
    email = str(payload.email).lower()
    logger.info("Login requested: email=%s.", email)
    user_repository = UserRepository(session)
    user = await user_repository.get_by_email(email)
    if user is None or not verify_password(payload.password, user.password_hash):
        logger.warning("Login failed: email=%s.", email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user.is_active:
        logger.warning("Login rejected; user is disabled: user_id=%s.", user.id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled.",
        )

    token = create_access_token(
        user_id=user.id,
        uid=user.uid,
        email=user.email,
        password_hash=user.password_hash,
        is_active=user.is_active,
    )
    logger.info("Login succeeded: user_id=%s.", user.id)
    return TokenResponse(
        access_token=token,
        user=_user_response(user),
    )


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
    current = payload.current_password.get_secret_value()
    new = payload.new_password.get_secret_value()
    if not verify_password(current, current_user.password_hash):
        raise HTTPException(400, "Incorrect current password.")
    if not new.strip() or new == current:
        raise HTTPException(422, "Choose a different, non-blank password.")

    changed = await UserRepository(session).replace_password(
        user_id=current_user.id,
        uid=current_user.uid,
        previous_hash=current_user.password_hash,
        password_hash=hash_password(new),
    )
    if not changed:
        raise HTTPException(409, "Account credentials changed. Sign in again.")
    await session.commit()
