"""
Admin Service Panel routes.
Route prefix: /admin-service
Auth: same JWT cookie pattern as admin_routes.py
"""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jose import JWTError, jwt

from database import supabase
import os

router = APIRouter(prefix="/admin-service")
templates = Jinja2Templates(directory="templates")
templates.env.auto_reload = True

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"

# ─── auth helper ──────────────────────────────────────────────────────────────

def _check_admin(request: Request) -> None:
    token = request.cookies.get("admin_token")
    if not token:
        raise HTTPException(status_code=401)
    try:
        jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=401)


# ─── audit helper ─────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_missing_project_reviews_error(exc: Exception) -> bool:
    err_text = str(exc)
    return "PGRST205" in err_text and "project_reviews" in err_text


def _is_project_reviews_rls_error(exc: Exception) -> bool:
    err_text = str(exc)
    return "42501" in err_text and "project_reviews" in err_text


def _write_audit(
    entity_type: str,
    entity_id: str,
    action_type: str,
    changed_by: str,
    old_value: dict | None,
    new_value: dict | None,
) -> None:
    try:
        supabase.table("audit_logs").insert({
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action_type": action_type,
            "changed_by": changed_by,
            "old_value": old_value,
            "new_value": new_value,
            "timestamp": _now_iso(),
        }).execute()
    except Exception as exc:
        print(f"[AUDIT] Failed to write audit log: {exc}")


def _admin_email(request: Request) -> str:
    token = request.cookies.get("admin_token")
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload.get("sub", "admin")
    except Exception:
        return "admin"


# ─── GET /admin-service/requests ──────────────────────────────────────────────

@router.get("/requests", response_class=HTMLResponse)
async def list_requests(request: Request, status: str = ""):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    query = supabase.table("service_requests").select("*").order("created_at", desc=True)
    if status:
        query = query.eq("status", status)
    result = query.execute()
    requests_list = result.data or []

    return templates.TemplateResponse("admin_service_list.html", {
        "request": request,
        "requests": requests_list,
        "filter_status": status,
    })


# ─── GET /admin-service/request/{id} ──────────────────────────────────────────

@router.get("/request/{request_id}", response_class=HTMLResponse)
async def view_request(request: Request, request_id: str):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")

    proposals = supabase.table("proposals").select("*").eq("request_id", request_id).order("created_at").execute()
    agreements = supabase.table("agreements").select("*").eq("request_id", request_id).execute()
    payments = supabase.table("payments").select("*").eq("request_id", request_id).execute()
    updates = supabase.table("project_updates").select("*").eq("request_id", request_id).order("created_at").execute()
    deliveries = supabase.table("deliveries").select("*").eq("request_id", request_id).execute()
    audit = supabase.table("audit_logs").select("*").eq("entity_id", request_id).order("timestamp", desc=True).execute()

    try:
        review_res = supabase.table("project_reviews").select("*").eq("request_id", request_id).execute()
        review_data = (review_res.data or [None])[0]
    except Exception as exc:
        if not _is_missing_project_reviews_error(exc):
            print(f"[DB] project_reviews query failed: {exc}")
        review_data = None

    return templates.TemplateResponse("admin_service_detail.html", {
        "request": request,
        "service_request": sr_res.data[0],
        "proposals": proposals.data or [],
        "agreement": (agreements.data or [None])[0],
        "payment": (payments.data or [None])[0],
        "updates": updates.data or [],
        "delivery": (deliveries.data or [None])[0],
        "audit_logs": audit.data or [],
        "review": review_data,
    })


# ─── POST /admin-service/proposal/create ──────────────────────────────────────

@router.post("/proposal/create")
async def create_proposal(
    request: Request,
    request_id: str = Form(...),
    price: str = Form(...),
    scope: str = Form(...),
    timeline: str = Form(...),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    payload = {
        "request_id": request_id,
        "price": float(price),
        "scope": scope,
        "timeline": timeline,
        "status": "PENDING",
        "created_at": _now_iso(),
    }
    result = supabase.table("proposals").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create proposal")

    record = result.data[0]

    # Advance service request status
    sr_res2 = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res2.data:
        old_sr = dict(sr_res2.data[0])
        supabase.table("service_requests").update({
            "status": "PROPOSAL_SENT",
            "updated_at": _now_iso(),
        }).eq("id", request_id).execute()
        _write_audit("ServiceRequest", request_id, "UPDATE", _admin_email(request), old_sr, {**old_sr, "status": "PROPOSAL_SENT"})

    _write_audit("Proposal", record["id"], "CREATE", _admin_email(request), None, record)
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/proposal/update-amount ───────────────────────────────

@router.post("/proposal/update-amount")
async def update_proposal_amount(
    request: Request,
    proposal_id: str = Form(...),
    price: str = Form(...),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    res = supabase.table("proposals").select("*").eq("id", proposal_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Proposal not found")
    proposal = res.data[0]
    old = dict(proposal)
    new_price = float(price)

    proposal_update = {
        "price": new_price,
        "status": "PENDING",
    }
    supabase.table("proposals").update(proposal_update).eq("id", proposal_id).execute()

    request_id = proposal["request_id"]
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        sr_update = {
            "status": "PROPOSAL_SENT",
            "updated_at": _now_iso(),
        }
        supabase.table("service_requests").update(sr_update).eq("id", request_id).execute()
        _write_audit("ServiceRequest", request_id, "UPDATE", _admin_email(request), old_sr, {**old_sr, **sr_update})

    _write_audit("Proposal", proposal_id, "UPDATE", _admin_email(request), old, {**old, **proposal_update})
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/status/update ────────────────────────────────────────

@router.post("/status/update")
async def update_status(
    request: Request,
    request_id: str = Form(...),
    new_status: str = Form(...),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    allowed = {
        "REQUEST_SUBMITTED", "PROPOSAL_SENT", "APPROVED",
        "PAYMENT_PENDING", "IN_PROGRESS", "DELIVERED",
        "COMPLETED", "REJECTED",
    }
    if new_status not in allowed:
        raise HTTPException(status_code=400, detail="Invalid status value")

    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")

    old = dict(sr_res.data[0])
    supabase.table("service_requests").update({
        "status": new_status,
        "updated_at": _now_iso(),
    }).eq("id", request_id).execute()

    _write_audit("ServiceRequest", request_id, "UPDATE", _admin_email(request), old, {**old, "status": new_status})
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/project/update ───────────────────────────────────────

@router.post("/project/update")
async def add_project_update(
    request: Request,
    request_id: str = Form(...),
    message: str = Form(...),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)
    payload = {
        "request_id": request_id,
        "message": message,
        "created_by": admin,
        "created_at": _now_iso(),
    }
    result = supabase.table("project_updates").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to add project update")

    _write_audit("ProjectUpdate", result.data[0]["id"], "CREATE", admin, None, result.data[0])
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/delivery/create ──────────────────────────────────────

@router.post("/delivery/create")
async def create_delivery(
    request: Request,
    request_id: str = Form(...),
    delivery_note: str = Form(...),
    file_url: str = Form(""),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)
    payload = {
        "request_id": request_id,
        "delivery_note": delivery_note,
        "file_url": file_url or None,
        "client_approved": False,
    }
    result = supabase.table("deliveries").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create delivery")

    record = result.data[0]

    # Advance status to DELIVERED
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        supabase.table("service_requests").update({
            "status": "DELIVERED",
            "updated_at": _now_iso(),
        }).eq("id", request_id).execute()
        _write_audit("ServiceRequest", request_id, "UPDATE", admin, old_sr, {**old_sr, "status": "DELIVERED"})

    _write_audit("Delivery", record["id"], "CREATE", admin, None, record)
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/agreement/create ─────────────────────────────────────

@router.post("/agreement/create")
async def create_agreement(
    request: Request,
    request_id: str = Form(...),
    terms_text: str = Form(...),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)
    payload = {
        "request_id": request_id,
        "terms_text": terms_text,
        "client_approved": False,
    }
    result = supabase.table("agreements").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create agreement")

    _write_audit("Agreement", result.data[0]["id"], "CREATE", admin, None, result.data[0])
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/payment/create ───────────────────────────────────────

@router.post("/payment/create")
async def create_payment(
    request: Request,
    request_id: str = Form(...),
    amount: str = Form(...),
    qr_url: str = Form(""),
    payment_link: str = Form(""),
    bank_name: str = Form(""),
    account_number: str = Form(""),
    account_name: str = Form(""),
    ifsc_swift: str = Form(""),
):
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)

    # Build optional payment options
    options = {}
    if qr_url.strip():        options["qr_url"] = qr_url.strip()
    if payment_link.strip():  options["payment_link"] = payment_link.strip()
    if any([bank_name.strip(), account_number.strip(), account_name.strip(), ifsc_swift.strip()]):
        options["bank_details"] = {
            "bank_name":      bank_name.strip() or None,
            "account_number": account_number.strip() or None,
            "account_name":   account_name.strip() or None,
            "ifsc_swift":     ifsc_swift.strip() or None,
        }

    payload = {
        "request_id": request_id,
        "amount": float(amount),
        "status": "PENDING",
        "payment_options": options if options else None,
        "client_approved": False,
        "updated_at": _now_iso(),
    }
    result = supabase.table("payments").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create payment record")

    record = result.data[0]

    # Set service request to PAYMENT_PENDING
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        supabase.table("service_requests").update({
            "status": "PAYMENT_PENDING",
            "updated_at": _now_iso(),
        }).eq("id", request_id).execute()
        _write_audit("Payment Pending", request_id, "UPDATE", admin, old_sr, {**old_sr, "status": "PAYMENT_PENDING"})

    _write_audit("Payment Created", record["id"], "CREATE", admin, None, record)
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/payment/approve ──────────────────────────────────────

@router.post("/payment/approve")
async def approve_payment(
    request: Request,
    payment_id: str = Form(...),
    receipt_url: str = Form(""),
    receipt_expiry_note: str = Form(""),
):
    """Admin confirms payment received, uploads receipt link."""
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)
    res = supabase.table("payments").select("*").eq("id", payment_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Payment not found")
    payment = res.data[0]
    old = dict(payment)
    now = _now_iso()

    supabase.table("payments").update({
        "status": "PAID",
        "receipt_url": receipt_url or None,
        "receipt_expiry_note": receipt_expiry_note or None,
        "updated_at": now,
    }).eq("id", payment_id).execute()

    request_id = payment["request_id"]
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        supabase.table("service_requests").update({
            "status": "IN_PROGRESS",
            "updated_at": now,
        }).eq("id", request_id).execute()
        _write_audit("Payment Approved", request_id, "UPDATE", admin, old_sr, {**old_sr, "status": "IN_PROGRESS"})

    _write_audit("Payment Approved", payment_id, "UPDATE", admin, old, {**old, "status": "PAID"})
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/client/settings ──────────────────────────────────────

@router.post("/client/settings")
async def update_client_settings(
    request: Request,
    request_id: str = Form(...),
    client_can_reject: str = Form("off"),
    refund_enabled: str = Form("off"),
    refund_amount: str = Form(""),
    refund_completed: str = Form("off"),
):
    """Admin enables/disables client reject and refund options."""
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    admin = _admin_email(request)
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")
    old = dict(sr_res.data[0])

    update_payload = {
        "client_can_reject": client_can_reject == "on",
        "refund_enabled": refund_enabled == "on",
        "refund_completed": refund_completed == "on",
        "updated_at": _now_iso(),
    }
    if refund_enabled == "on" and refund_amount.strip():
        try:
            update_payload["refund_amount"] = float(refund_amount.strip())
        except ValueError:
            pass
    else:
        update_payload["refund_amount"] = None

    try:
        supabase.table("service_requests").update(update_payload).eq("id", request_id).execute()
    except Exception as exc:
        err = str(exc)
        missing_cols = [c for c in ("refund_amount", "refund_completed") if c in err]
        if missing_cols:
            print(f"[DB] Saving without missing columns {missing_cols} — run SQL migrations: {exc}")
            # Try progressively stripping only the missing columns one by one
            payload_attempt = {k: v for k, v in update_payload.items() if k not in missing_cols}
            try:
                supabase.table("service_requests").update(payload_attempt).eq("id", request_id).execute()
            except Exception as exc2:
                # Last resort: strip all new columns
                safe_payload = {k: v for k, v in update_payload.items()
                                if k not in ("refund_amount", "refund_completed")}
                supabase.table("service_requests").update(safe_payload).eq("id", request_id).execute()
        else:
            raise

    _write_audit("Client Settings", request_id, "UPDATE", admin, old, {**old, **update_payload})
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)


# ─── POST /admin-service/review/reply ─────────────────────────────────────────

@router.post("/review/reply")
async def reply_to_review(
    request: Request,
    review_id: str = Form(...),
    admin_reply: str = Form(...),
):
    """Admin posts a reply to a client review."""
    try:
        _check_admin(request)
    except HTTPException:
        return RedirectResponse(url="/admin/login", status_code=302)

    try:
        res = supabase.table("project_reviews").select("request_id").eq("id", review_id).execute()
    except Exception as exc:
        if _is_missing_project_reviews_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is not available until the database migration is applied")
        print(f"[DB] project_reviews lookup failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    if not res.data:
        raise HTTPException(status_code=404, detail="Review not found")

    try:
        supabase.table("project_reviews").update({
            "admin_reply": admin_reply,
            "updated_at": _now_iso(),
        }).eq("id", review_id).execute()
    except Exception as exc:
        if _is_missing_project_reviews_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is not available until the database migration is applied")
        if _is_project_reviews_rls_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is blocked by Supabase policy configuration. Set SUPABASE_SERVICE_ROLE_KEY or apply the review write policy migration")
        print(f"[DB] project_reviews update failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    request_id = res.data[0]["request_id"]
    return RedirectResponse(url=f"/admin-service/request/{request_id}", status_code=303)
