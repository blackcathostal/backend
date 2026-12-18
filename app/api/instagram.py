"""Instagram admin + webhook API."""

from __future__ import annotations

import re
import time
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.users import Users
from app.services import instagram as ig
from app.services import instagram_knowledge as knowledge
from app.services import room_rates as rates
from app.services.deepseek_instagram import (
    DeepSeekConfigError,
    DeepSeekError,
    generate_test_chat,
)
from app.services.hostel_directions import (
    google_static_maps_health,
    set_google_maps_api_key,
)

router = APIRouter(prefix="/instagram", tags=["instagram"])


class ReplyBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    map_image_url: str = ""
    maps_url: str = ""


class GoogleMapsKeyBody(BaseModel):
    key: str = Field(default="", max_length=200)


class TestChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class TestChatBody(BaseModel):
    channel: Literal["instagram", "facebook"] = "instagram"
    messages: list[TestChatTurn] = Field(min_length=1, max_length=20)


class RoomRatesBody(BaseModel):
    currency: str = "CLP"
    note: str = ""
    includes: list[str] = Field(default_factory=list)
    contact: dict[str, str] = Field(default_factory=dict)
    rooms: list[dict[str, Any]]


@router.get("/status")
def instagram_status(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    return ig.connection_status()


@router.post("/test-chat")
async def instagram_test_chat(
    body: TestChatBody,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await generate_test_chat(
            db=db,
            channel=body.channel,
            history=[turn.model_dump() for turn in body.messages],
        )
    except DeepSeekConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DeepSeekError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/auth-url")
def instagram_auth_url(_: Users = Depends(get_current_user)) -> dict[str, str]:
    try:
        return {"url": ig.build_auth_url()}
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/callback")
async def instagram_callback(
    code: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    admin = (
        (settings.instagram_admin_redirect or "").rstrip("/")
        or "http://localhost:5174/settings/instagram-knowledge"
    )
    if error:
        qs = urlencode({"connected": "0", "error": error_description or error})
        return RedirectResponse(f"{admin}?{qs}")
    if not code:
        qs = urlencode({"connected": "0", "error": "missing_code"})
        return RedirectResponse(f"{admin}?{qs}")
    try:
        await ig.exchange_code_and_connect(code)
        qs = urlencode({"connected": "1"})
        return RedirectResponse(f"{admin}?{qs}")
    except (ig.InstagramConfigError, ig.InstagramError) as exc:
        qs = urlencode({"connected": "0", "error": str(exc)[:300]})
        return RedirectResponse(f"{admin}?{qs}")


@router.delete("/disconnect")
def instagram_disconnect(_: Users = Depends(get_current_user)) -> dict[str, bool]:
    ig.clear_connection()
    return {"ok": True}


class AutoReplyBody(BaseModel):
    enabled: bool


class InboxTextBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.put("/auto-reply")
def update_auto_reply(
    body: AutoReplyBody,
    _: Users = Depends(get_current_user),
) -> dict[str, bool]:
    enabled = ig.set_auto_reply_enabled(body.enabled)
    return {"enabled": enabled}


@router.get("/maps/health")
def maps_health(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    """Whether Google Static Maps works on this server (needed for Instagram map images)."""
    return google_static_maps_health()


@router.put("/maps/google-key")
def maps_google_key(
    body: GoogleMapsKeyBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    """Set a Maps Static–capable Google key used only for map images / directions."""
    return set_google_maps_api_key(body.key)


@router.post("/maps/test-upload")
async def maps_test_upload(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    """Upload a sample Google map image to Meta (no guest DM)."""
    try:
        return await ig.test_map_image_upload()
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/inbox")
def get_inbox(
    type: str | None = Query(default=None, alias="type"),
    status: str | None = None,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    items = ig.list_inbox_page(item_type=type, status=status)
    return {"items": items, "count": len(items)}


@router.get("/inbox/thread/{peer_id}")
def get_inbox_thread(peer_id: str, _: Users = Depends(get_current_user)) -> dict[str, Any]:
    """Open one DM conversation by guest id (stable chat, not one row per bubble)."""
    item = ig.get_dm_thread_by_peer(peer_id)
    if not item:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")
    payload = dict(item)
    payload["conversation"] = ig.conversation_turns(item)
    payload["peer_id"] = peer_id
    return payload


@router.delete("/inbox/thread/{peer_id}")
def remove_inbox_thread(peer_id: str, _: Users = Depends(get_current_user)) -> dict[str, Any]:
    """Delete one DM thread from the admin inbox only (does not call Instagram)."""
    try:
        return ig.delete_dm_thread_local(peer_id=peer_id)
    except ig.InstagramError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/inbox/{item_id}")
def get_inbox_item(item_id: str, _: Users = Depends(get_current_user)) -> dict[str, Any]:
    item = ig.get_inbox_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="No encontrado")
    payload = dict(item)
    payload["conversation"] = ig.conversation_turns(item)
    return payload


@router.put("/inbox/{item_id}")
def edit_inbox_item(
    item_id: str,
    body: InboxTextBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return ig.update_inbox_message(item_id, body.text)
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/inbox/{item_id}")
async def remove_inbox_item(
    item_id: str,
    local_only: bool = Query(default=False),
    _: Users = Depends(get_current_user),
) -> dict[str, bool]:
    try:
        await ig.delete_inbox_item(item_id, local_only=local_only)
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.put("/inbox/{item_id}/replies/{reply_index}")
async def edit_inbox_reply(
    item_id: str,
    reply_index: int,
    body: InboxTextBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ig.update_inbox_reply(item_id, reply_index, body.text)
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/inbox/{item_id}/replies/{reply_index}")
async def remove_inbox_reply(
    item_id: str,
    reply_index: int,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ig.delete_inbox_reply(item_id, reply_index)
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/inbox/{item_id}/reply")
async def reply_inbox_item(
    item_id: str,
    body: ReplyBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ig.send_inbox_reply(
            item_id,
            body.message,
            source="human",
            map_image_url=body.map_image_url or "",
            maps_url=body.maps_url or "",
        )
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/inbox/{item_id}/suggest")
async def suggest_inbox_item(
    item_id: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ig.suggest_reply(item_id)
    except DeepSeekConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DeepSeekError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/inbox/{item_id}/auto-reply")
async def auto_reply_inbox_item(
    item_id: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ig.run_auto_reply(item_id)
    except DeepSeekConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DeepSeekError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sync-comments")
async def sync_comments(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    warning = None
    # Collab + tagged first (UGC / «y N personas más»). Own grid last — heavy and
    # used to make this endpoint time out before collab ever ran.
    comments: list = []
    collab: list = []
    tagged: list = []
    try:
        collab = await ig.sync_collaborative_media_comments(auto_reply=True)
        tagged = await ig.sync_tagged_media_comments(auto_reply=True)
        comments = await ig.sync_recent_comments(
            limit_media=ig.COMMENT_POLL_MEDIA_LIMIT,
            auto_reply=True,
            fetch_budget=ig.COMMENT_FETCH_BUDGET,
            rotate_offset=0,
        )
        await ig.schedule_pending_public_replies()
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    subscription = await ig.subscribe_instagram_webhooks()
    if not subscription.get("ok"):
        warning = subscription.get("error")
    all_new = list(collab) + list(tagged) + list(comments)
    fresh_preview = [
        {
            "author": c.get("author_username"),
            "text": (c.get("text") or "")[:120],
            "created_at": c.get("created_at"),
            "status": c.get("status"),
            "type": c.get("type"),
            "collaborative": bool(c.get("collaborative")),
        }
        for c in all_new[:10]
    ]
    debug = {
        "own": getattr(ig.sync_recent_comments, "last_debug", {}) or {},
        "collaborative": getattr(ig.sync_collaborative_media_comments, "last_debug", {})
        or {},
        "tagged": getattr(ig.sync_tagged_media_comments, "last_debug", {}) or {},
    }
    return {
        "synced": len(all_new),
        "comments": len(comments),
        "collaborative": len(collab),
        "tagged_mentions": len(tagged),
        "messages": 0,
        "warning": warning,
        "comment_poller": ig.connection_status().get("comment_poller"),
        "preview": fresh_preview,
        "debug": debug,
    }


@router.get("/room-rates")
def get_room_rates(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    return rates.rates_public_payload()


@router.put("/room-rates")
def put_room_rates(
    body: RoomRatesBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return rates.save_room_rates(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class HostelInfoBody(BaseModel):
    check_in_time: str = "15:00"
    check_out_time: str = "12:00"
    breakfast_hours: str = "08:00-10:00"
    has_parking: bool = False
    parking_notes: str = ""
    whatsapp_url: str = "https://wa.me/56949105984"
    address: str = ""
    email: str = "reservas@blackcathostal.com"
    website: str = "https://blackcathostal.com"
    extra_notes: str = ""


class CommonAnswerBody(BaseModel):
    topic: str = "general"
    keywords: str = ""
    question: str = Field(min_length=1, max_length=255)
    answer_guide: str = Field(min_length=1)
    sort_order: int = 0
    is_active: bool = True


@router.get("/hostel-info")
def get_hostel_info(
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    return knowledge.hostel_info_dict(db)


@router.put("/hostel-info")
def put_hostel_info(
    body: HostelInfoBody,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    return knowledge.update_hostel_info(db, body.model_dump())


@router.get("/common-answers")
def get_common_answers(
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    items = knowledge.list_common_answers_admin(db)
    return {"items": items, "count": len(items)}


@router.post("/common-answers")
def create_common_answer(
    body: CommonAnswerBody,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return knowledge.upsert_common_answer(db, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/common-answers/{answer_id}")
def update_common_answer(
    answer_id: int,
    body: CommonAnswerBody,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return knowledge.upsert_common_answer(db, body.model_dump(), answer_id=answer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/common-answers/{answer_id}")
def remove_common_answer(
    answer_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, bool]:
    try:
        knowledge.delete_common_answer(db, answer_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class DeepSeekPromptBody(BaseModel):
    prompt: str = Field(min_length=20, max_length=12000)


@router.get("/deepseek-prompt")
def get_deepseek_prompt(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.deepseek_instagram import prompt_payload

    return prompt_payload()


@router.put("/deepseek-prompt")
def put_deepseek_prompt(
    body: DeepSeekPromptBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.deepseek_instagram import prompt_payload, save_system_prompt

    try:
        save_system_prompt(body.prompt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return prompt_payload()


@router.delete("/deepseek-prompt")
def restore_deepseek_prompt(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.deepseek_instagram import prompt_payload, reset_system_prompt

    reset_system_prompt()
    return prompt_payload()


@router.get("/media/{filename}")
def instagram_hosted_media(filename: str) -> FileResponse:
    if not re.fullmatch(r"[a-f0-9]{32}\.jpg", filename):
        raise HTTPException(status_code=404, detail="No encontrado")
    path = settings.uploads_dir / "instagram-posts" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No encontrado")
    return FileResponse(path, media_type="image/jpeg")


class CaptionBody(BaseModel):
    caption: str = Field(min_length=1, max_length=2200)


@router.get("/posts")
async def list_instagram_admin_posts(
    limit: int = Query(default=50, ge=1, le=100),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.instagram_posts import list_admin_posts

    try:
        items = await list_admin_posts(limit=limit)
        return {"items": items, "count": len(items)}
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/posts/generate")
async def generate_instagram_post(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.instagram_posts import create_instagram_post

    try:
        return await create_instagram_post()
    except DeepSeekConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DeepSeekError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/posts/from-photo")
async def generate_instagram_post_from_photo(
    photos: list[UploadFile] = File(...),
    note: str = Form(""),
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.instagram_posts import create_instagram_post_from_photos

    contents = [await item.read() for item in photos]
    try:
        return await create_instagram_post_from_photos(contents, note)
    except DeepSeekConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DeepSeekError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/posts/{media_id}")
async def update_instagram_post(
    media_id: str,
    body: CaptionBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.instagram_posts import update_media_caption

    try:
        return await update_media_caption(media_id, body.caption)
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/posts/{media_id}")
async def delete_instagram_post(
    media_id: str,
    _: Users = Depends(get_current_user),
) -> dict[str, bool]:
    from app.services.instagram_posts import delete_media

    try:
        return await delete_media(media_id)
    except ig.InstagramConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ig.InstagramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/webhook")
def verify_webhook(request: Request) -> Any:
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")
    expected = (settings.meta_webhook_verify_token or "").strip()
    if mode == "subscribe" and token and expected and token == expected and challenge is not None:
        return PlainTextResponse(content=str(challenge))
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@router.post("/webhook")
async def receive_webhook(payload: dict[str, Any]) -> dict[str, bool]:
    try:
        from app.services import whatsapp_bot as wa_bot

        if wa_bot.is_whatsapp_webhook(payload):
            await wa_bot.process_whatsapp_webhook(payload)
            return {"ok": True}

        await ig.process_webhook_payload(payload)
        if payload.get("object") == "page":
            from app.services import facebook as fb

            fb.ingest_messenger_webhook(payload)
    except Exception:
        pass
    return {"ok": True}
