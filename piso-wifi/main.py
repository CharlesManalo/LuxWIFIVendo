"""
main.py - Piso Wi-Fi FastAPI Backend
Core application with all API endpoints, WebSocket support, admin auth, and static file serving.
Compatible with: Python 3.10+, FastAPI 0.109+
"""

import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Depends, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

# Add project directory to path
PROJECT_DIR = Path(__file__).parent
sys.path.insert(0, str(PROJECT_DIR))

from database import Database, DatabaseError, get_db
from auth import (
    AdminAuth, AuthError, RateLimitExceeded, AccountLocked,
    check_rate_limit, generate_jwt_token, verify_jwt_token,
    hash_password, verify_password, mask_mac
)
from opennds_controller import OpenNDSController, get_nds_controller

# ─── Logging Configuration ──────────────────────────────────────────

LOG_DIR = Path("/opt/piso-wifi/logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "app.log", maxBytes=10485760, backupCount=5),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("piso.api")

# ─── Configuration ──────────────────────────────────────────────────

CONFIG_PATH = PROJECT_DIR / "config.json"


def load_config() -> Dict:
    """Load configuration from config.json"""
    default_config = {
        "gateway": {"ip": "192.168.1.1", "opennds_port": 2050},
        "server": {"host": "0.0.0.0", "port_api": 8000},
        "security": {
            "rate_limit_per_minute": 10,
            "admin_session_timeout_minutes": 30
        }
    }
    
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r") as f:
                return {**default_config, **json.load(f)}
        except Exception as e:
            logger.error(f"Failed to load config: {e}")
    
    return default_config


CONFIG = load_config()

# ─── Pydantic Models ────────────────────────────────────────────────

class VoucherRedeemRequest(BaseModel):
    voucher_code: str = Field(..., min_length=3, max_length=50)
    mac_address: str = Field(..., pattern=r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")
    client_ip: Optional[str] = Field(default=None)


class CoinActivateRequest(BaseModel):
    mac_address: str = Field(..., pattern=r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")
    pulses: int = Field(..., ge=1, le=100)
    client_ip: Optional[str] = Field(default=None)


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=1)


class GenerateVouchersRequest(BaseModel):
    quantity: int = Field(..., ge=1, le=1000)
    duration_minutes: int = Field(..., ge=5, le=10080)
    prefix: str = Field(default="BATCH", max_length=20)
    amount_php: float = Field(default=0.0, ge=0)
    expiry_date: Optional[str] = None


class BlacklistRequest(BaseModel):
    mac_address: str = Field(..., pattern=r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")
    status: str = Field(..., pattern=r"^(paused|disabled)$")
    reason: Optional[str] = None
    expires_at: Optional[str] = None


class CoinRateUpdateRequest(BaseModel):
    pulses: int = Field(..., ge=1)
    amount_php: float = Field(..., ge=0)
    duration_minutes: int = Field(..., ge=1)
    active: bool = True
    label: Optional[str] = None


class DeviceControlUpdateRequest(BaseModel):
    coin_enabled: Optional[bool] = None
    voucher_enabled: Optional[bool] = None
    coinslot_powered: Optional[bool] = None
    pulse_timeout_seconds: Optional[int] = None
    idle_timeout_minutes: Optional[int] = None


class AdminCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)
    email: Optional[str] = None
    role: str = Field(default="operator", pattern=r"^(super_admin|operator)$")


# ─── WebSocket Manager ──────────────────────────────────────────────

class ConnectionManager:
    """Manages WebSocket connections for real-time updates"""
    
    def __init__(self):
        self.active_connections: List[WebSocket] = []
    
    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.debug(f"WebSocket connected. Total: {len(self.active_connections)}")
    
    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)
        logger.debug(f"WebSocket disconnected. Total: {len(self.active_connections)}")
    
    async def send_personal_message(self, message: dict, websocket: WebSocket):
        await websocket.send_json(message)
    
    async def broadcast(self, message: dict):
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                disconnected.append(connection)
        
        for conn in disconnected:
            self.disconnect(conn)


ws_manager = ConnectionManager()

# ─── Global State ───────────────────────────────────────────────────

class AppState:
    """Application state container"""
    db: Optional[Database] = None
    nds: Optional[OpenNDSController] = None
    admin_auth: Optional[AdminAuth] = None


app_state = AppState()

# ─── Lifespan ───────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler"""
    # Startup
    logger.info("Piso Wi-Fi API starting up...")
    
    # Initialize database
    db_path = CONFIG.get("database", {}).get("path", "/opt/piso-wifi/db.sqlite3")
    app_state.db = get_db(db_path)
    
    # Initialize openNDS controller
    gateway_ip = CONFIG["gateway"]["ip"]
    gateway_port = CONFIG["gateway"]["opennds_port"]
    app_state.nds = get_nds_controller(gateway_ip, gateway_port)
    
    # Initialize admin auth
    app_state.admin_auth = AdminAuth(app_state.db)
    
    logger.info("Piso Wi-Fi API ready")
    
    yield
    
    # Shutdown
    logger.info("Piso Wi-Fi API shutting down...")


# ─── FastAPI App ────────────────────────────────────────────────────

app = FastAPI(
    title="Piso Wi-Fi API",
    description="Captive portal and admin API for Piso Wi-Fi system",
    version="1.0.0",
    lifespan=lifespan
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static files
STATIC_DIR = PROJECT_DIR / "portal"
ADMIN_DIR = PROJECT_DIR / "admin"

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
if ADMIN_DIR.exists():
    app.mount("/admin/static", StaticFiles(directory=str(ADMIN_DIR)), name="admin_static")

# Security
security = HTTPBearer(auto_error=False)

# ─── Dependencies ───────────────────────────────────────────────────

def get_db_instance() -> Database:
    """Get database instance"""
    if app_state.db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    return app_state.db


def get_nds() -> OpenNDSController:
    """Get openNDS controller"""
    if app_state.nds is None:
        raise HTTPException(status_code=500, detail="openNDS controller not initialized")
    return app_state.nds


def get_admin_auth() -> AdminAuth:
    """Get admin auth instance"""
    if app_state.admin_auth is None:
        raise HTTPException(status_code=500, detail="Admin auth not initialized")
    return app_state.admin_auth


async def verify_admin_token(
    credentials: HTTPAuthorizationCredentials = Depends(security)
) -> Dict:
    """Verify admin JWT token from Authorization header"""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
            headers={"WWW-Authenticate": "Bearer"}
        )
    
    try:
        payload = verify_jwt_token(credentials.credentials)
        return payload
    except AuthError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
            headers={"WWW-Authenticate": "Bearer"}
        )


async def require_super_admin(
    credentials: HTTPAuthorizationCredentials = Depends(security)
) -> Dict:
    """Require super_admin role"""
    payload = await verify_admin_token(credentials)
    
    if payload.get("role") != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin access required"
        )
    
    return payload


# ─── Error Handlers ─────────────────────────────────────────────────

@app.exception_handler(DatabaseError)
async def database_error_handler(request: Request, exc: DatabaseError):
    """Handle database errors"""
    error_message = str(exc)
    
    # Map database errors to HTTP responses
    error_codes = {
        "VOUCHER_INVALID": ("VOUCHER_INVALID", "Voucher code not found", 404),
        "VOUCHER_EXPIRED": ("VOUCHER_EXPIRED", "Voucher has expired", 410),
        "VOUCHER_USED": ("VOUCHER_USED", "Voucher already redeemed", 409),
        "VOUCHER_DISABLED": ("VOUCHER_DISABLED", "Voucher is disabled", 403),
        "MAC_BLOCKED": ("MAC_BLOCKED", "Device is blacklisted", 403),
        "MAC_PAUSED": ("MAC_PAUSED", "Device is temporarily paused", 403),
    }
    
    for code, (error_code, message, status_code) in error_codes.items():
        if code in error_message:
            return JSONResponse(
                status_code=status_code,
                content={
                    "status": "error",
                    "error_code": error_code,
                    "message": message,
                    "retry": error_code in ["VOUCHER_INVALID", "VOUCHER_EXPIRED"]
                }
            )
    
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "error_code": "DATABASE_ERROR",
            "message": error_message
        }
    )


# ─── Health Check ───────────────────────────────────────────────────

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "version": "1.0.0"
    }


# ═══════════════════════════════════════════════════════════════════
# CAPTIVE PORTAL & CLIENT API
# ═══════════════════════════════════════════════════════════════════

# ─── Portal Pages ───────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
@app.get("/auth", response_class=HTMLResponse)
async def captive_portal():
    """Serve the captive portal page"""
    portal_path = STATIC_DIR / "index.html"
    
    if portal_path.exists():
        with open(portal_path, "r") as f:
            return HTMLResponse(content=f.read())
    
    # Fallback minimal portal
    return HTMLResponse(content="""
    <!DOCTYPE html>
    <html><head><title>Piso Wi-Fi</title></head>
    <body><h1>Piso Wi-Fi Portal</h1><p>Loading...</p></body></html>
    """)


@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/", response_class=HTMLResponse)
async def admin_dashboard():
    """Serve the admin dashboard page"""
    admin_path = ADMIN_DIR / "dashboard.html"
    
    if admin_path.exists():
        with open(admin_path, "r") as f:
            return HTMLResponse(content=f.read())
    
    return HTMLResponse(content="""
    <!DOCTYPE html>
    <html><head><title>Admin Dashboard</title></head>
    <body><h1>Piso Wi-Fi Admin</h1><p>Loading...</p></body></html>
    """)


# ─── FAS (Forward Authentication Service) Endpoints ─────────────────

@app.get("/api/device_status")
async def get_device_status(db: Database = Depends(get_db_instance)):
    """
    Get current device control status and coin rates.
    Used by captive portal to determine which UI to show.
    """
    try:
        device_control = db.get_device_control()
        coin_rates = db.get_active_coin_rates()
        
        return {
            "status": "success",
            "coin_enabled": bool(device_control.get("coin_enabled", 1)),
            "voucher_enabled": bool(device_control.get("voucher_enabled", 1)),
            "coinslot_status": "enabled" if device_control.get("coinslot_powered", 1) else "disabled",
            "coin_rates": [
                {
                    "pulses": r["pulses"],
                    "amount_php": r["amount_php"],
                    "duration_minutes": r["duration_minutes"],
                    "label": r.get("label", "")
                }
                for r in coin_rates
            ],
            "pulse_timeout_seconds": device_control.get("pulse_timeout_seconds", 5)
        }
    except Exception as e:
        logger.error(f"Error getting device status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get device status")


@app.post("/api/redeem_voucher")
async def redeem_voucher(
    request: Request,
    redeem_req: VoucherRedeemRequest,
    db: Database = Depends(get_db_instance),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Redeem a voucher code and authenticate the client in openNDS.
    """
    client_ip = request.client.host if request.client else redeem_req.client_ip
    
    # Rate limiting
    rate_key = f"redeem:{client_ip}"
    allowed, remaining = check_rate_limit(rate_key, max_requests=10, window_seconds=60)
    
    if not allowed:
        db.log_event("rate_limited", mac_address=redeem_req.mac_address,
                     details={"ip": client_ip, "action": "redeem_voucher"})
        raise HTTPException(
            status_code=429,
            detail={
                "status": "error",
                "error_code": "RATE_LIMITED",
                "message": "Too many attempts. Please try again later.",
                "retry_after": 60
            }
        )
    
    # Check if MAC is blacklisted
    blacklist_entry = db.is_mac_blacklisted(redeem_req.mac_address)
    if blacklist_entry:
        return JSONResponse(
            status_code=403,
            content={
                "status": "error",
                "error_code": f"MAC_{blacklist_entry['status'].upper()}",
                "message": f"Device is {blacklist_entry['status']}: {blacklist_entry.get('reason', '')}",
                "retry": False
            }
        )
    
    try:
        # Redeem voucher
        voucher = db.redeem_voucher(redeem_req.voucher_code, redeem_req.mac_address)
        
        # Create session
        session = db.create_session(
            mac_address=redeem_req.mac_address,
            duration_minutes=voucher["duration_minutes"],
            payment_method="voucher",
            voucher_code=redeem_req.voucher_code,
            client_ip=client_ip
        )
        
        # Authenticate in openNDS
        auth_success = nds.authenticate_mac(redeem_req.mac_address)
        
        if not auth_success:
            logger.warning(f"openNDS auth failed for {mask_mac(redeem_req.mac_address)}")
        
        # Log event
        db.log_event("voucher_redeemed",
                     mac_address=redeem_req.mac_address,
                     details={
                         "voucher_code": redeem_req.voucher_code,
                         "duration": voucher["duration_minutes"],
                         "amount_php": voucher.get("amount_php", 0)
                     })
        
        return {
            "status": "success",
            "message": "Voucher redeemed. Access granted.",
            "expires_at": session["expiry_at"],
            "duration_minutes": voucher["duration_minutes"],
            "redirect_url": "http://www.google.com"
        }
        
    except DatabaseError as e:
        db.log_event("voucher_failed",
                     mac_address=redeem_req.mac_address,
                     details={"code": redeem_req.voucher_code, "error": str(e)})
        raise


@app.post("/api/activate_coin_session")
async def activate_coin_session(
    request: Request,
    activate_req: CoinActivateRequest,
    db: Database = Depends(get_db_instance),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Activate a coin-based session after pulses have been accumulated.
    """
    client_ip = request.client.host if request.client else activate_req.client_ip
    
    # Check if MAC is blacklisted
    blacklist_entry = db.is_mac_blacklisted(activate_req.mac_address)
    if blacklist_entry:
        return JSONResponse(
            status_code=403,
            content={
                "status": "error",
                "error_code": f"MAC_{blacklist_entry['status'].upper()}",
                "message": f"Device is {blacklist_entry['status']}: {blacklist_entry.get('reason', '')}",
                "retry": False
            }
        )
    
    # Get coin rate for pulse count
    rate = db.get_coin_rate_by_pulses(activate_req.pulses)
    
    if not rate:
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "error_code": "INVALID_PULSE_COUNT",
                "message": f"No rate found for {activate_req.pulses} pulses",
                "retry": True
            }
        )
    
    # Create session
    session = db.create_session(
        mac_address=activate_req.mac_address,
        duration_minutes=rate["duration_minutes"],
        payment_method="coin",
        client_ip=client_ip
    )
    
    # Authenticate in openNDS
    auth_success = nds.authenticate_mac(activate_req.mac_address)
    
    if not auth_success:
        logger.warning(f"openNDS auth failed for {mask_mac(activate_req.mac_address)}")
    
    # Log event
    db.log_event("coin_session_start",
                 mac_address=activate_req.mac_address,
                 details={
                     "pulses": activate_req.pulses,
                     "amount_php": rate["amount_php"],
                     "duration": rate["duration_minutes"]
                 })
    
    return {
        "status": "success",
        "message": f"Coin session activated. {rate['amount_php']} PHP = {rate['duration_minutes']} minutes",
        "session_id": session["id"],
        "expires_at": session["expiry_at"],
        "duration_minutes": rate["duration_minutes"],
        "amount_php": rate["amount_php"],
        "redirect_url": "http://www.google.com"
    }


@app.get("/api/session_status")
async def get_session_status(
    mac_address: str,
    db: Database = Depends(get_db_instance)
):
    """
    Check if a MAC address has an active session.
    """
    session = db.get_session_by_mac(mac_address)
    
    if not session:
        return {
            "status": "success",
            "has_session": False,
            "session": None
        }
    
    # Calculate remaining time
    expiry = datetime.fromisoformat(session["expiry_at"])
    remaining_seconds = max(0, int((expiry - datetime.now()).total_seconds()))
    
    return {
        "status": "success",
        "has_session": True,
        "session": {
            "id": session["id"],
            "mac_address": session["mac_address"],
            "payment_method": session["payment_method"],
            "expiry_at": session["expiry_at"],
            "remaining_seconds": remaining_seconds,
            "credit_minutes": session["credit_minutes"]
        }
    }


# ─── WebSocket Endpoint ─────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time updates.
    Sends pulse count updates and system status.
    """
    await ws_manager.connect(websocket)
    
    try:
        while True:
            # Wait for client messages
            data = await websocket.receive_json()
            
            msg_type = data.get("type", "")
            
            if msg_type == "subscribe_pulse":
                # Client wants pulse updates
                await ws_manager.send_personal_message({
                    "type": "subscribed",
                    "channel": "pulse_updates"
                }, websocket)
            
            elif msg_type == "get_status":
                # Send current device status
                db = app_state.db
                if db:
                    device_control = db.get_device_control()
                    await ws_manager.send_personal_message({
                        "type": "device_status",
                        "data": {
                            "coin_enabled": bool(device_control.get("coin_enabled", 1)),
                            "voucher_enabled": bool(device_control.get("voucher_enabled", 1)),
                            "coinslot_powered": bool(device_control.get("coinslot_powered", 1))
                        }
                    }, websocket)
            
            elif msg_type == "ping":
                await ws_manager.send_personal_message({"type": "pong"}, websocket)
            
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        ws_manager.disconnect(websocket)


# ═══════════════════════════════════════════════════════════════════
# ADMIN API
# ═══════════════════════════════════════════════════════════════════

# ─── Authentication ────────────────────────────────────────────────

@app.post("/api/admin/login")
async def admin_login(
    login_req: AdminLoginRequest,
    auth: AdminAuth = Depends(get_admin_auth)
):
    """
    Admin login endpoint.
    Returns JWT token on success.
    """
    try:
        result = auth.authenticate(login_req.username, login_req.password)
        return {
            "status": "success",
            "token": result["token"],
            "username": result["username"],
            "role": result["role"],
            "expires_in": result["expires_in"]
        }
    except AccountLocked as e:
        raise HTTPException(status_code=423, detail=str(e))
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.post("/api/admin/logout")
async def admin_logout(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Admin logout (client-side token removal).
    Logs the logout event.
    """
    db.log_event("admin_logout",
                 admin_user=token_payload.get("sub"),
                 details={"action": "logout"})
    
    return {"status": "success", "message": "Logged out successfully"}


@app.get("/api/admin/me")
async def admin_me(token_payload: Dict = Depends(verify_admin_token)):
    """Get current admin info"""
    return {
        "status": "success",
        "username": token_payload.get("sub"),
        "role": token_payload.get("role")
    }


# ─── Dashboard Statistics ──────────────────────────────────────────

@app.get("/api/admin/stats")
async def get_admin_stats(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Get dashboard statistics.
    """
    try:
        # Today's stats
        today_stats = db.get_today_stats()
        
        # Active sessions
        active_sessions = db.get_active_sessions()
        
        # Device control
        device_control = db.get_device_control()
        
        # openNDS status
        try:
            nds_status = nds.get_status()
            gateway_online = nds_status.get("online", False)
            gateway_uptime = nds_status.get("uptime", "unknown")
            wifi_clients = nds_status.get("clients", 0)
        except Exception:
            gateway_online = False
            gateway_uptime = "unknown"
            wifi_clients = 0
        
        # Voucher stats
        voucher_stats = db.get_voucher_stats()
        
        return {
            "status": "success",
            "today": today_stats,
            "active_sessions": len(active_sessions),
            "vouchers": voucher_stats,
            "system": {
                "coin_enabled": bool(device_control.get("coin_enabled", 1)),
                "voucher_enabled": bool(device_control.get("voucher_enabled", 1)),
                "coinslot_powered": bool(device_control.get("coinslot_powered", 1)),
                "gateway_online": gateway_online,
                "gateway_uptime": gateway_uptime,
                "wifi_clients": wifi_clients
            }
        }
    except Exception as e:
        logger.error(f"Error getting admin stats: {e}")
        raise HTTPException(status_code=500, detail="Failed to get statistics")


# ─── Voucher Management ────────────────────────────────────────────

@app.post("/api/admin/vouchers/generate")
async def generate_vouchers(
    request: GenerateVouchersRequest,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Generate a batch of voucher codes.
    """
    try:
        codes = db.generate_vouchers(
            quantity=request.quantity,
            duration_minutes=request.duration_minutes,
            prefix=request.prefix,
            amount_php=request.amount_php,
            expiry_date=request.expiry_date
        )
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={
                         "action": "generate_vouchers",
                         "quantity": request.quantity,
                         "prefix": request.prefix
                     })
        
        return {
            "status": "success",
            "generated": len(codes),
            "codes": codes
        }
    except Exception as e:
        logger.error(f"Error generating vouchers: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate vouchers")


@app.get("/api/admin/vouchers")
async def list_vouchers(
    prefix: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    List vouchers with optional filtering.
    """
    try:
        conditions = []
        params = []
        
        if prefix:
            conditions.append("prefix = ?")
            params.append(prefix)
        
        if status:
            conditions.append("status = ?")
            params.append(status)
        
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        
        vouchers = db.query_many(
            f"""SELECT * FROM vouchers 
                WHERE {where_clause}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?""",
            tuple(params) + (limit, offset)
        )
        
        # Get total count
        count_result = db.query_one(
            f"SELECT COUNT(*) as total FROM vouchers WHERE {where_clause}",
            tuple(params) if params else ()
        )
        
        return {
            "status": "success",
            "total": count_result["total"] if count_result else 0,
            "limit": limit,
            "offset": offset,
            "vouchers": vouchers
        }
    except Exception as e:
        logger.error(f"Error listing vouchers: {e}")
        raise HTTPException(status_code=500, detail="Failed to list vouchers")


@app.post("/api/admin/vouchers/{voucher_id}/disable")
async def disable_voucher(
    voucher_id: int,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Disable a voucher by ID.
    """
    try:
        rowcount = db.update("vouchers", {"status": "disabled"}, "id = ?", (voucher_id,))
        
        if rowcount == 0:
            raise HTTPException(status_code=404, detail="Voucher not found")
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "disable_voucher", "voucher_id": voucher_id})
        
        return {"status": "success", "message": "Voucher disabled"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error disabling voucher: {e}")
        raise HTTPException(status_code=500, detail="Failed to disable voucher")


@app.delete("/api/admin/vouchers/{voucher_id}")
async def delete_voucher(
    voucher_id: int,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Delete a voucher by ID.
    """
    try:
        rowcount = db.delete("vouchers", "id = ?", (voucher_id,))
        
        if rowcount == 0:
            raise HTTPException(status_code=404, detail="Voucher not found")
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "delete_voucher", "voucher_id": voucher_id})
        
        return {"status": "success", "message": "Voucher deleted"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting voucher: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete voucher")


# ─── Session Management ────────────────────────────────────────────

@app.get("/api/admin/sessions")
async def list_sessions(
    active_only: bool = True,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    List active or all sessions.
    """
    try:
        if active_only:
            sessions = db.get_active_sessions()
        else:
            sessions = db.query_many(
                "SELECT * FROM sessions ORDER BY authenticated_at DESC LIMIT 500"
            )
        
        return {
            "status": "success",
            "count": len(sessions),
            "sessions": sessions
        }
    except Exception as e:
        logger.error(f"Error listing sessions: {e}")
        raise HTTPException(status_code=500, detail="Failed to list sessions")


@app.post("/api/admin/sessions/{mac_address}/terminate")
async def terminate_session(
    mac_address: str,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Terminate a session and deauthenticate from openNDS.
    """
    try:
        # Deauthenticate from openNDS
        nds.deauthenticate_mac(mac_address)
        
        # Update database
        db.terminate_session(mac_address, reason=f"Terminated by admin: {token_payload.get('sub')}")
        
        db.log_event("admin_action",
                     mac_address=mac_address,
                     admin_user=token_payload.get("sub"),
                     details={"action": "terminate_session"})
        
        return {"status": "success", "message": f"Session terminated for {mac_address}"}
    except Exception as e:
        logger.error(f"Error terminating session: {e}")
        raise HTTPException(status_code=500, detail="Failed to terminate session")


@app.post("/api/admin/sessions/expire-old")
async def expire_old_sessions(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Manually trigger expiration of old sessions.
    """
    try:
        count = db.expire_old_sessions()
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "expire_old_sessions", "count": count})
        
        return {"status": "success", "expired_count": count}
    except Exception as e:
        logger.error(f"Error expiring sessions: {e}")
        raise HTTPException(status_code=500, detail="Failed to expire sessions")


# ─── Blacklist Management ──────────────────────────────────────────

@app.get("/api/admin/blacklist")
async def get_blacklist(
    status_filter: Optional[str] = None,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get blacklist entries.
    """
    try:
        entries = db.get_blacklist(status_filter)
        
        return {
            "status": "success",
            "count": len(entries),
            "entries": entries
        }
    except Exception as e:
        logger.error(f"Error getting blacklist: {e}")
        raise HTTPException(status_code=500, detail="Failed to get blacklist")


@app.post("/api/admin/blacklist")
async def add_to_blacklist(
    request: BlacklistRequest,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Add a MAC address to the blacklist.
    """
    try:
        # Deauthenticate from openNDS if currently active
        nds.deauthenticate_mac(request.mac_address)
        
        # Terminate any active session
        db.terminate_session(request.mac_address, reason=f"Blacklisted: {request.reason}")
        
        # Add to blacklist
        entry_id = db.add_to_blacklist(
            mac_address=request.mac_address,
            status=request.status,
            reason=request.reason or "",
            applied_by=token_payload.get("sub"),
            expires_at=request.expires_at
        )
        
        db.log_event("mac_blocked" if request.status == "disabled" else "mac_paused",
                     mac_address=request.mac_address,
                     admin_user=token_payload.get("sub"),
                     details={"reason": request.reason, "status": request.status})
        
        return {
            "status": "success",
            "message": f"MAC {request.mac_address} {request.status}",
            "entry_id": entry_id
        }
    except Exception as e:
        logger.error(f"Error adding to blacklist: {e}")
        raise HTTPException(status_code=500, detail="Failed to add to blacklist")


@app.delete("/api/admin/blacklist/{mac_address}")
async def remove_from_blacklist(
    mac_address: str,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Remove a MAC address from the blacklist.
    """
    try:
        success = db.remove_from_blacklist(mac_address)
        
        if not success:
            raise HTTPException(status_code=404, detail="MAC not found in blacklist")
        
        db.log_event("mac_unblocked",
                     mac_address=mac_address,
                     admin_user=token_payload.get("sub"),
                     details={"action": "remove_from_blacklist"})
        
        return {"status": "success", "message": f"MAC {mac_address} removed from blacklist"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error removing from blacklist: {e}")
        raise HTTPException(status_code=500, detail="Failed to remove from blacklist")


# ─── Device Control ────────────────────────────────────────────────

@app.get("/api/admin/device-control")
async def get_device_control_admin(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get device control settings (admin).
    """
    try:
        device_control = db.get_device_control()
        return {
            "status": "success",
            "settings": device_control
        }
    except Exception as e:
        logger.error(f"Error getting device control: {e}")
        raise HTTPException(status_code=500, detail="Failed to get device control")


@app.put("/api/admin/device-control")
async def update_device_control(
    request: DeviceControlUpdateRequest,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Update device control settings.
    """
    try:
        update_data = {k: v for k, v in request.model_dump().items() if v is not None}
        
        if not update_data:
            raise HTTPException(status_code=400, detail="No fields to update")
        
        success = db.update_device_control(update_data)
        
        db.log_event("admin_settings",
                     admin_user=token_payload.get("sub"),
                     details={"action": "update_device_control", "changes": update_data})
        
        return {"status": "success", "message": "Device control updated"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating device control: {e}")
        raise HTTPException(status_code=500, detail="Failed to update device control")


# ─── Coin Rates ────────────────────────────────────────────────────

@app.get("/api/admin/coin-rates")
async def get_coin_rates_admin(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get all coin rates (admin view).
    """
    try:
        rates = db.query_many("SELECT * FROM coin_rates ORDER BY pulses ASC")
        
        return {
            "status": "success",
            "rates": rates
        }
    except Exception as e:
        logger.error(f"Error getting coin rates: {e}")
        raise HTTPException(status_code=500, detail="Failed to get coin rates")


@app.post("/api/admin/coin-rates")
async def create_coin_rate(
    request: CoinRateUpdateRequest,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Create a new coin rate.
    """
    try:
        rate_id = db.insert("coin_rates", {
            "pulses": request.pulses,
            "amount_php": request.amount_php,
            "duration_minutes": request.duration_minutes,
            "active": 1 if request.active else 0,
            "label": request.label
        })
        
        db.log_event("admin_settings",
                     admin_user=token_payload.get("sub"),
                     details={"action": "create_coin_rate", "pulses": request.pulses})
        
        return {"status": "success", "rate_id": rate_id}
    except Exception as e:
        logger.error(f"Error creating coin rate: {e}")
        raise HTTPException(status_code=500, detail="Failed to create coin rate")


@app.put("/api/admin/coin-rates/{rate_id}")
async def update_coin_rate(
    rate_id: int,
    request: CoinRateUpdateRequest,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Update a coin rate.
    """
    try:
        update_data = {
            "pulses": request.pulses,
            "amount_php": request.amount_php,
            "duration_minutes": request.duration_minutes,
            "active": 1 if request.active else 0,
            "label": request.label
        }
        
        success = db.update_coin_rate(rate_id, update_data)
        
        if not success:
            raise HTTPException(status_code=404, detail="Coin rate not found")
        
        db.log_event("admin_settings",
                     admin_user=token_payload.get("sub"),
                     details={"action": "update_coin_rate", "rate_id": rate_id})
        
        return {"status": "success", "message": "Coin rate updated"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating coin rate: {e}")
        raise HTTPException(status_code=500, detail="Failed to update coin rate")


@app.delete("/api/admin/coin-rates/{rate_id}")
async def delete_coin_rate(
    rate_id: int,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Delete (deactivate) a coin rate.
    """
    try:
        db.update("coin_rates", {"active": 0}, "id = ?", (rate_id,))
        
        db.log_event("admin_settings",
                     admin_user=token_payload.get("sub"),
                     details={"action": "delete_coin_rate", "rate_id": rate_id})
        
        return {"status": "success", "message": "Coin rate deactivated"}
    except Exception as e:
        logger.error(f"Error deleting coin rate: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete coin rate")


# ─── Admin User Management ─────────────────────────────────────────

@app.get("/api/admin/users")
async def list_admin_users(
    token_payload: Dict = Depends(require_super_admin),
    db: Database = Depends(get_db_instance)
):
    """
    List all admin users (super_admin only).
    """
    try:
        users = db.get_all_admins()
        
        # Remove password hashes from response
        for user in users:
            user.pop("password_hash", None)
        
        return {
            "status": "success",
            "users": users
        }
    except Exception as e:
        logger.error(f"Error listing admin users: {e}")
        raise HTTPException(status_code=500, detail="Failed to list admin users")


@app.post("/api/admin/users")
async def create_admin_user(
    request: AdminCreateRequest,
    token_payload: Dict = Depends(require_super_admin),
    db: Database = Depends(get_db_instance)
):
    """
    Create a new admin user (super_admin only).
    """
    try:
        # Check if username already exists
        existing = db.get_admin_by_username(request.username)
        if existing:
            raise HTTPException(status_code=409, detail="Username already exists")
        
        password_hash = hash_password(request.password)
        
        admin_id = db.create_admin(
            username=request.username,
            password_hash=password_hash,
            email=request.email,
            role=request.role
        )
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "create_admin", "new_admin": request.username})
        
        return {
            "status": "success",
            "admin_id": admin_id,
            "username": request.username
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating admin: {e}")
        raise HTTPException(status_code=500, detail="Failed to create admin")


@app.delete("/api/admin/users/{user_id}")
async def delete_admin_user(
    user_id: int,
    token_payload: Dict = Depends(require_super_admin),
    db: Database = Depends(get_db_instance)
):
    """
    Delete an admin user (super_admin only).
    Cannot delete yourself.
    """
    try:
        # Get current admin's ID
        current_admin = db.get_admin_by_username(token_payload.get("sub"))
        
        if current_admin and current_admin["id"] == user_id:
            raise HTTPException(status_code=400, detail="Cannot delete your own account")
        
        db.update("admin_users", {"is_active": 0}, "id = ?", (user_id,))
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "delete_admin", "user_id": user_id})
        
        return {"status": "success", "message": "Admin user deactivated"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting admin: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete admin")


# ─── Logs & Analytics ──────────────────────────────────────────────

@app.get("/api/admin/logs")
async def get_logs(
    event_type: Optional[str] = None,
    mac_address: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get audit logs with filtering.
    """
    try:
        logs = db.get_logs(
            event_type=event_type,
            mac_address=mac_address,
            severity=severity,
            limit=limit,
            offset=offset
        )
        
        return {
            "status": "success",
            "count": len(logs),
            "logs": logs
        }
    except Exception as e:
        logger.error(f"Error getting logs: {e}")
        raise HTTPException(status_code=500, detail="Failed to get logs")


@app.get("/api/admin/analytics/hourly")
async def get_hourly_analytics(
    date: Optional[str] = None,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get hourly usage analytics.
    """
    try:
        stats = db.get_hourly_stats(date)
        
        return {
            "status": "success",
            "date": date or datetime.now().strftime("%Y-%m-%d"),
            "hourly": stats
        }
    except Exception as e:
        logger.error(f"Error getting hourly analytics: {e}")
        raise HTTPException(status_code=500, detail="Failed to get analytics")


@app.get("/api/admin/analytics/revenue")
async def get_revenue_analytics(
    days: int = 30,
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Get revenue summary for the last N days.
    """
    try:
        revenue = db.query_many(
            """SELECT * FROM revenue_summary 
               WHERE date >= date('now', '-{} days')
               ORDER BY date DESC""".format(days)
        )
        
        return {
            "status": "success",
            "days": days,
            "revenue": revenue
        }
    except Exception as e:
        logger.error(f"Error getting revenue analytics: {e}")
        raise HTTPException(status_code=500, detail="Failed to get revenue analytics")


# ─── openNDS Control ───────────────────────────────────────────────

@app.post("/api/admin/opennds/{action}")
async def control_opennds(
    action: str,
    token_payload: Dict = Depends(verify_admin_token),
    nds: OpenNDSController = Depends(get_nds),
    db: Database = Depends(get_db_instance)
):
    """
    Control openNDS service (restart, stop, start, reload).
    """
    try:
        if action == "restart":
            success = nds.restart()
        elif action == "stop":
            success = nds.stop()
        elif action == "start":
            success = nds.start()
        elif action == "reload":
            success = nds.reload()
        elif action == "status":
            status_info = nds.get_status()
            return {"status": "success", "opennds": status_info}
        else:
            raise HTTPException(status_code=400, detail="Invalid action")
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": f"opennds_{action}", "success": success})
        
        return {
            "status": "success" if success else "error",
            "action": action,
            "success": success
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error controlling openNDS: {e}")
        raise HTTPException(status_code=500, detail="Failed to control openNDS")


@app.get("/api/admin/opennds/clients")
async def get_opennds_clients(
    token_payload: Dict = Depends(verify_admin_token),
    nds: OpenNDSController = Depends(get_nds)
):
    """
    Get list of connected openNDS clients.
    """
    try:
        clients = nds.get_client_list()
        
        return {
            "status": "success",
            "count": len(clients),
            "clients": clients
        }
    except Exception as e:
        logger.error(f"Error getting openNDS clients: {e}")
        raise HTTPException(status_code=500, detail="Failed to get clients")


# ─── Database Backup ───────────────────────────────────────────────

@app.post("/api/admin/backup")
async def create_backup(
    token_payload: Dict = Depends(verify_admin_token),
    db: Database = Depends(get_db_instance)
):
    """
    Create a database backup.
    """
    try:
        backup_path = db.backup()
        
        db.log_event("admin_action",
                     admin_user=token_payload.get("sub"),
                     details={"action": "backup", "path": backup_path})
        
        return {
            "status": "success",
            "backup_path": backup_path
        }
    except Exception as e:
        logger.error(f"Error creating backup: {e}")
        raise HTTPException(status_code=500, detail="Failed to create backup")


# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═════════════════════════════════════════════════════════════════==

if __name__ == "__main__":
    import uvicorn
    
    host = CONFIG["server"].get("host", "0.0.0.0")
    port = CONFIG["server"].get("port_api", 8000)
    workers = CONFIG["server"].get("workers", 1)
    reload = CONFIG["server"].get("reload", False)
    
    uvicorn.run(
        "main:app",
        host=host,
        port=port,
        workers=workers if not reload else 1,
        reload=reload
    )