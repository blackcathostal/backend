from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.contact_groups import ContactGroups
from app.models.contacts import Contacts
from app.models.users import Users
from app.schemas.contacts import (
    ContactsBulkImportError,
    ContactsBulkImportOut,
    ContactsCreate,
    ContactsOut,
    ContactsUpdate,
)
from app.services.contact_bulk_import import (
    build_contacts_bulk_template,
    parse_contacts_bulk_workbook,
)

router = APIRouter(prefix="/contacts", tags=["contacts"])


def _validate_group(db: Session, group_id: int | None) -> None:
    if group_id is None:
        return
    group = db.query(ContactGroups).filter(ContactGroups.id == group_id).first()
    if not group:
        raise HTTPException(status_code=400, detail="El grupo seleccionado no existe")


def _groups_by_name(db: Session) -> dict[str, ContactGroups]:
    rows = db.query(ContactGroups).all()
    return {str(row.name or "").strip().lower(): row for row in rows if str(row.name or "").strip()}


@router.get("/", response_model=list[ContactsOut])
def list_contacts(
    active_only: bool = False,
    group_id: int | None = None,
    ungrouped: bool = False,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> list[Contacts]:
    query = db.query(Contacts).options(joinedload(Contacts.group)).outerjoin(ContactGroups)
    if active_only:
        query = query.filter(Contacts.is_active.is_(True))
    if ungrouped:
        query = query.filter(Contacts.group_id.is_(None))
    elif group_id is not None:
        query = query.filter(Contacts.group_id == group_id)
    return query.order_by(
        ContactGroups.name.asc(),
        Contacts.full_name.asc(),
        Contacts.id.asc(),
    ).all()


@router.get("/bulk-template")
def download_contacts_bulk_template(
    _: Users = Depends(get_current_user),
) -> Response:
    content = build_contacts_bulk_template()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="destinatarios_ejemplo.xlsx"'
        },
    )


@router.post("/bulk-import", response_model=ContactsBulkImportOut)
async def bulk_import_contacts(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> ContactsBulkImportOut:
    filename = str(file.filename or "").lower()
    if not filename.endswith((".xlsx", ".xlsm")):
        raise HTTPException(
            status_code=400,
            detail="Sube un Excel .xlsx (usa el archivo de ejemplo)",
        )
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="El archivo está vacío")

    try:
        rows = parse_contacts_bulk_workbook(content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not rows:
        raise HTTPException(status_code=400, detail="No hay filas de destinatarios en el Excel")

    groups = _groups_by_name(db)
    existing = {
        str(row.email or "").lower(): row
        for row in db.query(Contacts).all()
        if str(row.email or "").strip()
    }

    created = 0
    updated = 0
    skipped = 0
    errors: list[ContactsBulkImportError] = []
    seen_emails: set[str] = set()

    for item in rows:
        row_number = int(item.get("row_number") or 0)
        email = str(item.get("email") or "").strip().lower()
        if item.get("error"):
            errors.append(
                ContactsBulkImportError(
                    row_number=row_number,
                    email=email,
                    detail=str(item.get("error")),
                )
            )
            skipped += 1
            continue
        if email in seen_emails:
            errors.append(
                ContactsBulkImportError(
                    row_number=row_number,
                    email=email,
                    detail="Correo duplicado en el Excel",
                )
            )
            skipped += 1
            continue
        seen_emails.add(email)

        group_id = None
        group_label = str(item.get("group_name") or "").strip()
        if group_label:
            group = groups.get(group_label.lower())
            if group is None:
                errors.append(
                    ContactsBulkImportError(
                        row_number=row_number,
                        email=email,
                        detail=f'Grupo "{group_label}" no existe',
                    )
                )
                skipped += 1
                continue
            group_id = int(group.id)

        full_name = str(item.get("full_name") or "").strip()[:160]
        is_active = bool(item.get("is_active", True))
        contact = existing.get(email)
        if contact is None:
            contact = Contacts(
                full_name=full_name,
                email=email,
                is_active=is_active,
                group_id=group_id,
            )
            db.add(contact)
            existing[email] = contact
            created += 1
        else:
            contact.full_name = full_name
            contact.is_active = is_active
            contact.group_id = group_id
            updated += 1

    db.commit()
    return ContactsBulkImportOut(
        created=created,
        updated=updated,
        skipped=skipped,
        errors=errors[:50],
    )


@router.get("/{contact_id}", response_model=ContactsOut)
def get_contact(
    contact_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> Contacts:
    contact = (
        db.query(Contacts)
        .options(joinedload(Contacts.group))
        .filter(Contacts.id == contact_id)
        .first()
    )
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    return contact


@router.post("/", response_model=ContactsOut, status_code=status.HTTP_201_CREATED)
def create_contact(
    payload: ContactsCreate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> Contacts:
    email = payload.email.lower().strip()
    exists = db.query(Contacts).filter(Contacts.email == email).first()
    if exists:
        raise HTTPException(status_code=400, detail="Email already exists")

    _validate_group(db, payload.group_id)

    contact = Contacts(
        full_name=payload.full_name.strip(),
        email=email,
        is_active=payload.is_active,
        group_id=payload.group_id,
    )
    db.add(contact)
    db.commit()
    contact = (
        db.query(Contacts)
        .options(joinedload(Contacts.group))
        .filter(Contacts.id == contact.id)
        .first()
    )
    return contact


@router.put("/{contact_id}", response_model=ContactsOut)
def update_contact(
    contact_id: int,
    payload: ContactsUpdate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> Contacts:
    contact = db.query(Contacts).filter(Contacts.id == contact_id).first()
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")

    data = payload.model_dump(exclude_unset=True)
    if "email" in data and data["email"]:
        email = str(data["email"]).lower().strip()
        exists = (
            db.query(Contacts)
            .filter(Contacts.email == email, Contacts.id != contact_id)
            .first()
        )
        if exists:
            raise HTTPException(status_code=400, detail="Email already exists")
        data["email"] = email
    if "full_name" in data and data["full_name"]:
        data["full_name"] = data["full_name"].strip()
    if "group_id" in data:
        _validate_group(db, data["group_id"])

    for key, value in data.items():
        setattr(contact, key, value)

    db.commit()
    contact = (
        db.query(Contacts)
        .options(joinedload(Contacts.group))
        .filter(Contacts.id == contact_id)
        .first()
    )
    return contact


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_contact(
    contact_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> None:
    contact = db.query(Contacts).filter(Contacts.id == contact_id).first()
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    db.delete(contact)
    db.commit()
