"""Profile and address API routes scoped strictly to the authenticated user."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.errors import AppError
from app.models.identity import Address, User, UserAllergen, UserProfile
from app.profile.schemas import (
    AddressCreateRequest,
    AddressResponse,
    ProfileResponse,
    ProfileUpsertRequest,
)

router = APIRouter(prefix="/api/me", tags=["profile"])


def _to_profile_response(profile: UserProfile, allergens: list[str]) -> ProfileResponse:
    return ProfileResponse(
        diet=profile.diet,
        allergens=sorted(allergens),
        city=profile.city,
        budget=(profile.budget_paise // 100) if profile.budget_paise is not None else None,
    )


@router.get("/profile", response_model=ProfileResponse)
def get_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    """Return the authenticated user's profile and allergen list."""
    profile = db.get(UserProfile, current_user.id)
    if profile is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="profile_not_found",
            message="Profile not found",
        )
    allergens = list(
        db.scalars(
            select(UserAllergen.allergen)
            .where(UserAllergen.user_id == current_user.id)
            .order_by(UserAllergen.allergen)
        ).all()
    )
    return _to_profile_response(profile, allergens)


@router.put("/profile", response_model=ProfileResponse)
def put_profile(
    payload: ProfileUpsertRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    """Upsert the user's profile and replace their allergen list in one transaction."""
    budget_paise = payload.budget * 100 if payload.budget is not None else None
    try:
        profile = db.get(UserProfile, current_user.id)
        if profile is None:
            profile = UserProfile(
                user_id=current_user.id,
                diet=payload.diet,
                budget_paise=budget_paise,
                city=payload.city,
            )
            db.add(profile)
        else:
            profile.diet = payload.diet
            profile.budget_paise = budget_paise
            profile.city = payload.city

        db.execute(
            delete(UserAllergen).where(UserAllergen.user_id == current_user.id)
        )
        for code in payload.allergens:
            db.add(UserAllergen(user_id=current_user.id, allergen=code))

        response = _to_profile_response(profile, payload.allergens)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return response


@router.get("/addresses", response_model=list[AddressResponse])
def list_addresses(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AddressResponse]:
    """List only the authenticated user's saved addresses."""
    rows = db.scalars(
        select(Address)
        .where(Address.user_id == current_user.id)
        .order_by(Address.is_default.desc(), Address.id.asc())
    ).all()
    return [AddressResponse.model_validate(row) for row in rows]


@router.post(
    "/addresses",
    response_model=AddressResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_address(
    payload: AddressCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AddressResponse:
    """Create a saved address for the authenticated user, keeping at most one default."""
    try:
        # Lock the owning user row so concurrent default updates cannot race.
        db.execute(
            select(User.id).where(User.id == current_user.id).with_for_update()
        )
        if payload.is_default:
            db.execute(
                update(Address)
                .where(
                    Address.user_id == current_user.id,
                    Address.is_default.is_(True),
                )
                .values(is_default=False)
            )

        address = Address(
            id=uuid.uuid4(),
            user_id=current_user.id,
            city=payload.city,
            lat=payload.lat,
            lng=payload.lng,
            is_default=payload.is_default,
        )
        db.add(address)
        response = AddressResponse.model_validate(address)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return response


@router.delete("/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_address(
    address_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Delete an address owned by the authenticated user; 404 otherwise."""
    address = db.scalar(
        select(Address).where(
            Address.id == address_id,
            Address.user_id == current_user.id,
        )
    )
    if address is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="address_not_found",
            message="Address not found",
        )
    db.delete(address)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
