"""
Client-facing routes for the Service Request + Project Tracking System.
Routes: /request, /request/{id}, /proposal/{id}/accept|reject,
        /agreement/approve, /payment/confirm, /delivery/approve
"""
import json
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from database import supabase
from routes.pages import resolve_auth_from_cookies

router = APIRouter()
templates = Jinja2Templates(directory="templates")
templates.env.auto_reload = True


def _require_auth(request: Request):
    """Return (user, email) or raise a redirect to login."""
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        raise HTTPException(status_code=307, headers={"Location": "/?login=required"})
    email = getattr(user, "email", None) or (user.get("email") if isinstance(user, dict) else None)
    if not email:
        raise HTTPException(status_code=307, headers={"Location": "/?login=required"})
    return user, email


# ─── GET /client-dashboard (new request form + request list) ──────────────────

@router.get("/client-dashboard", response_class=HTMLResponse)
async def client_dashboard_home(request: Request):
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)
    email = getattr(user, "email", None) or (user.get("email") if isinstance(user, dict) else None)
    if not email:
        return RedirectResponse(url="/?login=required", status_code=302)

    # Fetch all requests for this user
    my_requests_res = supabase.table("service_requests").select(
        "id,service_type,status,created_at,description"
    ).eq("email", email).order("created_at", desc=True).execute()
    my_requests = my_requests_res.data or []

    return templates.TemplateResponse("client_dashboard_home.html", {
        "request": request,
        "user_email": email,
        "my_requests": my_requests,
    })

# ─── helpers ──────────────────────────────────────────────────────────────────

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


def _get_request_bundle(request_id: str) -> dict:
    """Return all data related to a service request."""
    try:
        sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    except Exception as exc:
        print(f"[DB] service_requests query failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")

    try:
        proposals = supabase.table("proposals").select("*").eq("request_id", request_id).order("created_at").execute()
        agreements = supabase.table("agreements").select("*").eq("request_id", request_id).execute()
        payments = supabase.table("payments").select("*").eq("request_id", request_id).execute()
        updates = supabase.table("project_updates").select("*").eq("request_id", request_id).order("created_at").execute()
        deliveries = supabase.table("deliveries").select("*").eq("request_id", request_id).execute()
    except Exception as exc:
        print(f"[DB] related tables query failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    try:
        review_res = supabase.table("project_reviews").select("*").eq("request_id", request_id).execute()
        review_data = (review_res.data or [None])[0]
    except Exception as exc:
        if not _is_missing_project_reviews_error(exc):
            print(f"[DB] project_reviews query failed: {exc}")
        review_data = None

    return {
        "service_request": sr_res.data[0],
        "proposals": proposals.data or [],
        "agreement": (agreements.data or [None])[0],
        "payment": (payments.data or [None])[0],
        "updates": updates.data or [],
        "delivery": (deliveries.data or [None])[0],
        "review": review_data,
    }


# ─── POST /request ─────────────────────────────────────────────────────────────

@router.post("/request")
async def submit_request(
    request: Request,
    client_name: str = Form(...),
    company: str = Form(""),
    service_type: str = Form(...),
    description: str = Form(...),
):
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)
    email = getattr(user, "email", None) or (user.get("email") if isinstance(user, dict) else None)
    if not email:
        return RedirectResponse(url="/?login=required", status_code=302)

    payload = {
        "client_name": client_name,
        "email": email,
        "company": company or None,
        "service_type": service_type,
        "description": description,
        "status": "REQUEST_SUBMITTED",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    result = supabase.table("service_requests").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create service request")

    record = result.data[0]
    _write_audit(
        entity_type="ServiceRequest",
        entity_id=record["id"],
        action_type="CREATE",
        changed_by=email,
        old_value=None,
        new_value=record,
    )
    return RedirectResponse(url=f"/request/{record['id']}", status_code=303)


# ─── GET /request/{id} ─────────────────────────────────────────────────────────

@router.get("/request/{request_id}", response_class=HTMLResponse)
async def client_dashboard(request: Request, request_id: str):
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)
    email = getattr(user, "email", None) or (user.get("email") if isinstance(user, dict) else None)

    bundle = _get_request_bundle(request_id)
    # Ensure this request belongs to the logged-in user
    if email and bundle["service_request"].get("email") != email:
        raise HTTPException(status_code=403, detail="Access denied")
    return templates.TemplateResponse("client_dashboard.html", {"request": request, **bundle})


# ─── POST /proposal/{id}/accept ────────────────────────────────────────────────

@router.post("/proposal/{proposal_id}/accept")
async def accept_proposal(request: Request, proposal_id: str):
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)

    res = supabase.table("proposals").select("*").eq("id", proposal_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Proposal not found")
    proposal = res.data[0]

    old = dict(proposal)
    supabase.table("proposals").update({"status": "ACCEPTED"}).eq("id", proposal_id).execute()

    request_id = proposal["request_id"]
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        client_name = old_sr.get("client_name", "client")
        supabase.table("service_requests").update({
            "status": "APPROVED",
            "updated_at": _now_iso(),
        }).eq("id", request_id).execute()
        _write_audit("Proposal Accepted", request_id, "UPDATE", client_name, old_sr, {**old_sr, "status": "APPROVED"})

    _write_audit("Proposal Accepted", proposal_id, "UPDATE", sr_res.data[0].get("client_name", "client") if sr_res.data else "client", old, {**old, "status": "ACCEPTED"})
    return RedirectResponse(url=f"/request/{request_id}", status_code=303)


# ─── POST /proposal/{id}/reject ────────────────────────────────────────────────

@router.post("/proposal/{proposal_id}/reject")
async def reject_proposal(request: Request, proposal_id: str):
    res = supabase.table("proposals").select("*").eq("id", proposal_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Proposal not found")
    proposal = res.data[0]

    old = dict(proposal)
    supabase.table("proposals").update({"status": "REJECTED"}).eq("id", proposal_id).execute()
    _write_audit("Proposal", proposal_id, "UPDATE", "client", old, {**old, "status": "REJECTED"})
    return RedirectResponse(url=f"/request/{proposal['request_id']}", status_code=303)


# ─── POST /agreement/approve ───────────────────────────────────────────────────

@router.post("/agreement/approve")
async def approve_agreement(
    request: Request,
    agreement_id: str = Form(...),
    client_name_signature: str = Form(...),
):
    res = supabase.table("agreements").select("*").eq("id", agreement_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Agreement not found")
    agreement = res.data[0]

    old = dict(agreement)
    now = _now_iso()
    supabase.table("agreements").update({
        "client_approved": True,
        "client_name_signature": client_name_signature,
        "approved_at": now,
    }).eq("id", agreement_id).execute()

    _write_audit("Agreement", agreement_id, "UPDATE", "client", old, {
        **old,
        "client_approved": True,
        "client_name_signature": client_name_signature,
        "approved_at": now,
    })
    return RedirectResponse(url=f"/request/{agreement['request_id']}", status_code=303)


# ─── POST /payment/submit-proof ──────────────────────────────────────────────

@router.post("/payment/submit-proof")
async def submit_payment_proof(
    request: Request,
    payment_id: str = Form(...),
    proof_url: str = Form(...),
):
    """Client uploads proof of payment (URL to document/screenshot)."""
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)

    res = supabase.table("payments").select("*").eq("id", payment_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Payment not found")
    payment = res.data[0]

    old = dict(payment)
    now = _now_iso()
    supabase.table("payments").update({
        "proof_url": proof_url,
        "client_approved": True,
        "updated_at": now,
    }).eq("id", payment_id).execute()

    request_id = payment["request_id"]
    _write_audit("Payment", payment_id, "UPDATE", "client", old, {**old, "proof_url": proof_url, "client_approved": True})
    return RedirectResponse(url=f"/request/{request_id}", status_code=303)


# ─── POST /delivery/out-of-scope ──────────────────────────────────────────────

@router.post("/delivery/out-of-scope")
async def delivery_out_of_scope(
    request: Request,
    delivery_id: str = Form(...),
    reason: str = Form(""),
):
    """Client flags delivery as out of scope."""
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)

    res = supabase.table("deliveries").select("*").eq("id", delivery_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Delivery not found")
    delivery = res.data[0]

    old = dict(delivery)
    supabase.table("deliveries").update({
        "out_of_scope": True,
        "out_of_scope_reason": reason or None,
    }).eq("id", delivery_id).execute()

    _write_audit("Delivery", delivery_id, "UPDATE", "client", old, {**old, "out_of_scope": True, "out_of_scope_reason": reason})
    return RedirectResponse(url=f"/request/{delivery['request_id']}", status_code=303)


# ─── POST /project/reject ─────────────────────────────────────────────────────

@router.post("/project/reject")
async def reject_project(
    request: Request,
    request_id: str = Form(...),
):
    """Client rejects entire project (only available when admin enables it)."""
    auth = resolve_auth_from_cookies(request)
    user = auth.get("user")
    if not user:
        return RedirectResponse(url="/?login=required", status_code=302)

    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")
    sr = sr_res.data[0]

    if not sr.get("client_can_reject"):
        raise HTTPException(status_code=403, detail="Reject not enabled for this project")

    old = dict(sr)
    supabase.table("service_requests").update({
        "status": "REJECTED",
        "updated_at": _now_iso(),
    }).eq("id", request_id).execute()

    _write_audit("ServiceRequest", request_id, "UPDATE", "client", old, {**old, "status": "REJECTED"})
    return RedirectResponse(url=f"/request/{request_id}", status_code=303)


# ─── POST /delivery/approve ────────────────────────────────────────────────────

@router.post("/delivery/approve")
async def approve_delivery(
    request: Request,
    delivery_id: str = Form(...),
):
    res = supabase.table("deliveries").select("*").eq("id", delivery_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Delivery not found")
    delivery = res.data[0]

    old = dict(delivery)
    now = _now_iso()
    supabase.table("deliveries").update({
        "client_approved": True,
        "approved_at": now,
    }).eq("id", delivery_id).execute()

    request_id = delivery["request_id"]
    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if sr_res.data:
        old_sr = dict(sr_res.data[0])
        supabase.table("service_requests").update({
            "status": "COMPLETED",
            "updated_at": now,
        }).eq("id", request_id).execute()
        _write_audit("ServiceRequest", request_id, "UPDATE", "client", old_sr, {**old_sr, "status": "COMPLETED"})

    _write_audit("Delivery", delivery_id, "UPDATE", "client", old, {**old, "client_approved": True, "approved_at": now})
    return RedirectResponse(url=f"/request/{request_id}", status_code=303)


# ─── POST /review/submit ──────────────────────────────────────────────────────

@router.post("/review/submit")
async def submit_review(
    request: Request,
    request_id: str = Form(...),
    star_rating: int = Form(...),
    remark: str = Form(...),
):
    """Client submits a star rating and remark after project completion."""
    user, email = _require_auth(request)

    if not (1 <= star_rating <= 5):
        raise HTTPException(status_code=400, detail="Rating must be between 1 and 5")

    sr_res = supabase.table("service_requests").select("*").eq("id", request_id).execute()
    if not sr_res.data:
        raise HTTPException(status_code=404, detail="Request not found")
    sr = sr_res.data[0]

    if sr.get("email") != email:
        raise HTTPException(status_code=403, detail="Access denied")

    if sr.get("status") != "COMPLETED":
        raise HTTPException(status_code=400, detail="Reviews can only be submitted for completed projects")

    # Prevent duplicate reviews
    try:
        existing = supabase.table("project_reviews").select("id").eq("request_id", request_id).execute()
    except Exception as exc:
        if _is_missing_project_reviews_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is not available until the database migration is applied")
        print(f"[DB] project_reviews lookup failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    if existing.data:
        raise HTTPException(status_code=400, detail="Review already submitted")

    payload = {
        "request_id": request_id,
        "email": email,
        "service_type": sr.get("service_type", ""),
        "client_name": sr.get("client_name", ""),
        "star_rating": star_rating,
        "remark": remark.strip(),
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    try:
        supabase.table("project_reviews").insert(payload).execute()
    except Exception as exc:
        if _is_missing_project_reviews_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is not available until the database migration is applied")
        if _is_project_reviews_rls_error(exc):
            raise HTTPException(status_code=503, detail="Review feature is blocked by Supabase policy configuration. Set SUPABASE_SERVICE_ROLE_KEY or apply the review write policy migration")
        print(f"[DB] project_reviews insert failed: {exc}")
        raise HTTPException(status_code=500, detail="Database error")

    return RedirectResponse(url=f"/request/{request_id}", status_code=303)
