"""Authentication endpoints: register, login, refresh, logout."""
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import (
    consume_refresh_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_token_payload,
    hash_password,
    revoke_access_token,
    verify_password,
)
from ..database import get_db
from ..errors import AppError
from ..models import Organization, User
from ..schemas import LoginRequest, RefreshRequest, RegisterRequest

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", status_code=201)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    # Retry once to handle organization-name races cleanly.
    for _ in range(2):
        try:
            db.execute(text("BEGIN IMMEDIATE"))

            org = db.query(Organization).filter(Organization.name == payload.org_name).first()
            role = "member"
            if org is None:
                org = Organization(name=payload.org_name)
                db.add(org)
                db.flush()
                role = "admin"

            existing = (
                db.query(User)
                .filter(User.org_id == org.id, User.username == payload.username)
                .first()
            )
            if existing is not None:
                raise AppError(409, "USERNAME_TAKEN", "Username already taken")

            user = User(
                org_id=org.id,
                username=payload.username,
                hashed_password=hash_password(payload.password),
                role=role,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            return {
                "user_id": user.id,
                "org_id": org.id,
                "username": user.username,
                "role": user.role,
            }
        except AppError:
            db.rollback()
            raise
        except IntegrityError:
            db.rollback()

    # If the race persists, map to contract-specific duplicate username response.
    raise AppError(409, "USERNAME_TAKEN", "Username already taken")


@router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    org = db.query(Organization).filter(Organization.name == payload.org_name).first()
    user = None
    if org is not None:
        user = (
            db.query(User)
            .filter(User.org_id == org.id, User.username == payload.username)
            .first()
        )
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid username or password")
    return {
        "access_token": create_access_token(user),
        "refresh_token": create_refresh_token(user),
        "token_type": "bearer",
    }


@router.post("/refresh")
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)):
    data = decode_token(payload.refresh_token)
    consume_refresh_token(data, db)
    user = db.query(User).filter(User.id == int(data["sub"])).first()
    if user is None:
        raise AppError(401, "INVALID_CREDENTIALS", "Unknown user")
    return {
        "access_token": create_access_token(user),
        "refresh_token": create_refresh_token(user),
        "token_type": "bearer",
    }


@router.post("/logout")
def logout(payload: dict = Depends(get_token_payload), db: Session = Depends(get_db)):
    revoke_access_token(payload, db)
    return {"status": "ok"}
