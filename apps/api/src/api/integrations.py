import json
import logging
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from src.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter()

DUMMY_USER_ID = "00000000-0000-0000-0000-000000000000"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/userinfo.email",
]


def _supabase_headers(settings) -> dict[str, str]:
    return {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }


def _get_redirect_uri(request: Request) -> str:
    """Build callback URL matching the current host (localhost or Render)."""
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/integrations/google/callback"


async def get_stored_google_oauth() -> dict | None:
    """Fetch stored Google OAuth {email, refresh_token} from Supabase if present."""
    settings = get_settings()
    if not settings.SUPABASE_URL or not settings.SUPABASE_SERVICE_ROLE_KEY:
        return None
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(
                f"{settings.SUPABASE_URL}/rest/v1/user_preferences"
                f"?user_id=eq.{DUMMY_USER_ID}&category=eq.integration&key=eq.google_oauth&select=value",
                headers=_supabase_headers(settings),
            )
            if resp.status_code == 200 and resp.json():
                raw_val = resp.json()[0].get("value", "")
                data = json.loads(raw_val)
                if isinstance(data, dict) and data.get("refresh_token"):
                    return data
    except Exception as e:
        logger.warning(f"Failed to read stored Google OAuth from Supabase: {e}")
    return None


@router.get("/google/status")
async def google_status():
    """Return whether a Google account is connected for Gmail & Calendar."""
    settings = get_settings()
    stored = await get_stored_google_oauth()
    if stored:
        return {
            "connected": True,
            "email": stored.get("email"),
            "source": "oauth",
            "oauth_configured": bool(settings.GMAIL_CLIENT_ID and settings.GMAIL_CLIENT_SECRET),
        }
    if settings.GMAIL_REFRESH_TOKEN:
        return {
            "connected": True,
            "email": "Server default (.env)",
            "source": "env",
            "oauth_configured": bool(settings.GMAIL_CLIENT_ID and settings.GMAIL_CLIENT_SECRET),
        }
    return {
        "connected": False,
        "email": None,
        "source": None,
        "oauth_configured": bool(settings.GMAIL_CLIENT_ID and settings.GMAIL_CLIENT_SECRET),
    }


@router.get("/google/connect")
async def google_connect(request: Request):
    """Redirect the user to Google's OAuth consent screen for Gmail & Calendar."""
    settings = get_settings()
    if not settings.GMAIL_CLIENT_ID or not settings.GMAIL_CLIENT_SECRET:
        raise HTTPException(
            status_code=500,
            detail="Google OAuth client (GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET) is not configured on the server.",
        )

    redirect_uri = _get_redirect_uri(request)
    params = {
        "client_id": settings.GMAIL_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(GOOGLE_SCOPES),
        "access_type": "offline",
        "prompt": "consent select_account",
    }
    auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    return RedirectResponse(url=auth_url)


@router.get("/google/callback")
async def google_callback(request: Request, code: str | None = None, error: str | None = None):
    """Handle Google OAuth callback, save refresh_token & email in Supabase, redirect to UI."""
    settings = get_settings()
    frontend_base = settings.FRONTEND_URL.rstrip("/")

    if error or not code:
        return RedirectResponse(url=f"{frontend_base}/dashboard?tab=agents&google=error")

    redirect_uri = _get_redirect_uri(request)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": settings.GMAIL_CLIENT_ID,
                    "client_secret": settings.GMAIL_CLIENT_SECRET,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
            access_token = token_data.get("access_token", "")
            refresh_token = token_data.get("refresh_token", "")

            if not refresh_token:
                # Preserve existing refresh_token if Google omitted it
                existing = await get_stored_google_oauth()
                refresh_token = existing.get("refresh_token", "") if existing else ""

            if not refresh_token:
                return RedirectResponse(url=f"{frontend_base}/dashboard?tab=agents&google=no_refresh_token")

            user_email = "Connected Google Account"
            if access_token:
                info_resp = await client.get(
                    "https://www.googleapis.com/oauth2/v2/userinfo",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if info_resp.status_code == 200:
                    user_email = info_resp.json().get("email", user_email)

            if settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY:
                headers = _supabase_headers(settings)
                # Remove previous integration entry so switching accounts replaces cleanly
                await client.delete(
                    f"{settings.SUPABASE_URL}/rest/v1/user_preferences"
                    f"?user_id=eq.{DUMMY_USER_ID}&category=eq.integration&key=eq.google_oauth",
                    headers=headers,
                )
                import uuid

                await client.post(
                    f"{settings.SUPABASE_URL}/rest/v1/user_preferences",
                    headers=headers,
                    json={
                        "id": str(uuid.uuid4()),
                        "user_id": DUMMY_USER_ID,
                        "category": "integration",
                        "key": "google_oauth",
                        "value": json.dumps({"email": user_email, "refresh_token": refresh_token}),
                        "confidence": 1.0,
                    },
                )

        return RedirectResponse(url=f"{frontend_base}/dashboard?tab=agents&google=connected")
    except Exception as e:
        logger.error(f"Google OAuth callback failed: {e}", exc_info=True)
        return RedirectResponse(url=f"{frontend_base}/dashboard?tab=agents&google=error")


@router.delete("/google/disconnect")
async def google_disconnect():
    """Disconnect the stored Google OAuth account."""
    settings = get_settings()
    if settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.delete(
                    f"{settings.SUPABASE_URL}/rest/v1/user_preferences"
                    f"?user_id=eq.{DUMMY_USER_ID}&category=eq.integration&key=eq.google_oauth",
                    headers=_supabase_headers(settings),
                )
        except Exception as e:
            logger.warning(f"Failed to disconnect Google OAuth: {e}")
    return {"connected": False}
