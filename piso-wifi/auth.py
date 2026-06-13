"""
auth.py - Authentication & Authorization Module
Handles password hashing (bcrypt), JWT tokens, rate limiting, and admin session management.
Compatible with: Python 3.10+
"""

import bcrypt
import jwt
import logging
import time
import functools
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

# Configure module logger
logger = logging.getLogger("piso.auth")

# ─── Configuration ──────────────────────────────────────────────────

# These should match your config.json settings
BCRYPT_ROUNDS = 12
JWT_SECRET = "CHANGE_ME_IN_PRODUCTION_piso_wifi_jwt_secret_2025"
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_HOURS = 24
RATE_LIMIT_PER_MINUTE = 10
ADMIN_SESSION_TIMEOUT_MINUTES = 30
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 15


class AuthError(Exception):
    """Custom authentication exception"""
    pass


class RateLimitExceeded(AuthError):
    """Rate limit exceeded exception"""
    pass


class AccountLocked(AuthError):
    """Account is locked exception"""
    pass


# ─── Password Hashing ───────────────────────────────────────────────

def hash_password(password: str) -> str:
    """
    Hash a password using bcrypt.
    
    Args:
        password: Plain text password
        
    Returns:
        str: Bcrypt hash string
    """
    if not password or len(password) < 1:
        raise AuthError("Password cannot be empty")
    
    password_bytes = password.encode("utf-8")
    salt = bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
    hashed = bcrypt.hashpw(password_bytes, salt)
    return hashed.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """
    Verify a password against its bcrypt hash.
    
    Args:
        password: Plain text password
        password_hash: Stored bcrypt hash
        
    Returns:
        bool: True if password matches
    """
    try:
        password_bytes = password.encode("utf-8")
        hash_bytes = password_hash.encode("utf-8")
        return bcrypt.checkpw(password_bytes, hash_bytes)
    except Exception as e:
        logger.error(f"Password verification error: {e}")
        return False


# ─── JWT Token Management ───────────────────────────────────────────

def generate_jwt_token(username: str, role: str = "operator",
                       expiry_hours: Optional[int] = None) -> str:
    """
    Generate a JWT token for admin authentication.
    
    Args:
        username: Admin username
        role: Admin role (super_admin or operator)
        expiry_hours: Token validity period (default: 24 hours)
        
    Returns:
        str: JWT token string
    """
    if expiry_hours is None:
        expiry_hours = JWT_EXPIRY_HOURS
    
    now = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=expiry_hours),
        "type": "admin_access"
    }
    
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    logger.debug(f"JWT token generated for {username}")
    return token


def verify_jwt_token(token: str) -> Dict:
    """
    Verify and decode a JWT token.
    
    Args:
        token: JWT token string
        
    Returns:
        dict: Decoded token payload
        
    Raises:
        AuthError: If token is invalid or expired
    """
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise AuthError("Token has expired")
    except jwt.InvalidTokenError as e:
        raise AuthError(f"Invalid token: {e}")
    except Exception as e:
        logger.error(f"JWT verification error: {e}")
        raise AuthError("Token verification failed")


def refresh_jwt_token(token: str) -> str:
    """
    Refresh an existing JWT token (extend expiry).
    
    Args:
        token: Existing valid token
        
    Returns:
        str: New token with extended expiry
    """
    payload = verify_jwt_token(token)
    username = payload.get("sub")
    role = payload.get("role", "operator")
    return generate_jwt_token(username, role)


# ─── Rate Limiting ──────────────────────────────────────────────────

class RateLimiter:
    """
    In-memory rate limiter for API endpoints.
    Uses sliding window algorithm.
    """
    
    def __init__(self):
        # {key: [(timestamp1, count1), (timestamp2, count2), ...]}
        self._requests: Dict[str, list] = {}
        self._cleanup_interval = 3600  # Cleanup every hour
        self._last_cleanup = time.time()
    
    def _cleanup_old_entries(self):
        """Remove entries older than 1 hour to prevent memory bloat"""
        now = time.time()
        if now - self._last_cleanup < self._cleanup_interval:
            return
        
        cutoff = now - 3600
        keys_to_remove = []
        
        for key, entries in self._requests.items():
            self._requests[key] = [e for e in entries if e[0] > cutoff]
            if not self._requests[key]:
                keys_to_remove.append(key)
        
        for key in keys_to_remove:
            del self._requests[key]
        
        self._last_cleanup = now
    
    def is_allowed(self, key: str, max_requests: int = RATE_LIMIT_PER_MINUTE,
                   window_seconds: int = 60) -> bool:
        """
        Check if a request is allowed under rate limiting.
        
        Args:
            key: Rate limit key (e.g., IP address + endpoint)
            max_requests: Maximum requests allowed in window
            window_seconds: Time window in seconds
            
        Returns:
            bool: True if request is allowed
        """
        self._cleanup_old_entries()
        
        now = time.time()
        window_start = now - window_seconds
        
        if key not in self._requests:
            self._requests[key] = []
        
        # Count requests in current window
        requests_in_window = sum(
            count for ts, count in self._requests[key]
            if ts > window_start
        )
        
        if requests_in_window >= max_requests:
            return False
        
        # Record this request
        self._requests[key].append((now, 1))
        return True
    
    def get_remaining(self, key: str, max_requests: int = RATE_LIMIT_PER_MINUTE,
                      window_seconds: int = 60) -> int:
        """Get remaining allowed requests in current window"""
        now = time.time()
        window_start = now - window_seconds
        
        if key not in self._requests:
            return max_requests
        
        requests_in_window = sum(
            count for ts, count in self._requests[key]
            if ts > window_start
        )
        
        return max(0, max_requests - requests_in_window)


# Global rate limiter instance
_rate_limiter = RateLimiter()


def rate_limit(key_func=None, max_requests: int = RATE_LIMIT_PER_MINUTE,
               window_seconds: int = 60):
    """
    Decorator for rate limiting function calls.
    
    Args:
        key_func: Function to extract rate limit key from args/kwargs
        max_requests: Max requests allowed in window
        window_seconds: Time window in seconds
        
    Usage:
        @rate_limit(key_func=lambda *a, **k: k.get('client_ip', 'unknown'))
        def my_function(client_ip): ...
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if key_func:
                key = key_func(*args, **kwargs)
            else:
                key = f"{func.__name__}:{args}:{kwargs}"
            
            if not _rate_limiter.is_allowed(key, max_requests, window_seconds):
                raise RateLimitExceeded(
                    f"Rate limit exceeded: {max_requests} requests per {window_seconds}s"
                )
            
            return func(*args, **kwargs)
        return wrapper
    return decorator


def check_rate_limit(key: str, max_requests: int = RATE_LIMIT_PER_MINUTE,
                     window_seconds: int = 60) -> Tuple[bool, int]:
    """
    Check rate limit for a key.
    
    Returns:
        tuple: (is_allowed, remaining_requests)
    """
    allowed = _rate_limiter.is_allowed(key, max_requests, window_seconds)
    remaining = _rate_limiter.get_remaining(key, max_requests, window_seconds)
    return allowed, remaining


# ─── Admin Authentication ───────────────────────────────────────────

class AdminAuth:
    """
    Admin authentication manager.
    Handles login, logout, session tracking, and account lockout.
    """
    
    def __init__(self, database):
        self.db = database
    
    def authenticate(self, username: str, password: str) -> Dict:
        """
        Authenticate an admin user.
        
        Args:
            username: Admin username
            password: Plain text password
            
        Returns:
            dict: Authentication result with token
            
        Raises:
            AuthError: If authentication fails
            AccountLocked: If account is locked
        """
        # Get admin from database
        admin = self.db.get_admin_by_username(username)
        
        if not admin:
            logger.warning(f"Login attempt for non-existent user: {username}")
            raise AuthError("Invalid username or password")
        
        # Check if account is locked
        if admin.get("locked_until"):
            locked_until = datetime.fromisoformat(admin["locked_until"])
            if locked_until > datetime.now():
                remaining = int((locked_until - datetime.now()).total_seconds() / 60)
                raise AccountLocked(f"Account locked. Try again in {remaining} minutes.")
        
        # Verify password
        if not verify_password(password, admin["password_hash"]):
            # Increment failed attempts
            failed_attempts = (admin.get("failed_login_attempts") or 0) + 1
            
            if failed_attempts >= MAX_LOGIN_ATTEMPTS:
                # Lock account
                locked_until = datetime.now() + timedelta(minutes=LOCKOUT_DURATION_MINUTES)
                self.db.update_admin_login(username, failed_attempts, locked_until.isoformat())
                logger.warning(f"Account locked for {username} after {failed_attempts} failed attempts")
                raise AccountLocked(f"Account locked for {LOCKOUT_DURATION_MINUTES} minutes")
            else:
                self.db.update_admin_login(username, failed_attempts)
                remaining = MAX_LOGIN_ATTEMPTS - failed_attempts
                raise AuthError(f"Invalid password. {remaining} attempts remaining.")
        
        # Success - reset failed attempts and update last login
        self.db.update_admin_login(username, 0, None)
        
        # Generate JWT token
        token = generate_jwt_token(
            username=admin["username"],
            role=admin.get("role", "operator"),
            expiry_hours=ADMIN_SESSION_TIMEOUT_MINUTES / 60  # Convert to hours
        )
        
        logger.info(f"Admin login successful: {username} (role: {admin.get('role', 'operator')})")
        
        return {
            "success": True,
            "token": token,
            "username": admin["username"],
            "role": admin.get("role", "operator"),
            "expires_in": ADMIN_SESSION_TIMEOUT_MINUTES * 60  # seconds
        }
    
    def verify_token(self, token: str) -> Dict:
        """
        Verify an admin JWT token.
        
        Args:
            token: JWT token
            
        Returns:
            dict: Token payload with admin info
            
        Raises:
            AuthError: If token is invalid
        """
        try:
            payload = verify_jwt_token(token)
            
            # Verify admin still exists and is active
            admin = self.db.get_admin_by_username(payload.get("sub"))
            if not admin:
                raise AuthError("Admin account no longer exists")
            
            return {
                "username": payload.get("sub"),
                "role": payload.get("role", "operator"),
                "valid": True
            }
        except AuthError:
            raise
        except Exception as e:
            logger.error(f"Token verification error: {e}")
            raise AuthError("Token verification failed")
    
    def require_role(self, token: str, required_role: str = "operator") -> Dict:
        """
        Verify token and check role permissions.
        
        Args:
            token: JWT token
            required_role: Minimum required role ('operator' or 'super_admin')
            
        Returns:
            dict: Token payload
            
        Raises:
            AuthError: If role is insufficient
        """
        payload = self.verify_token(token)
        
        role_hierarchy = {
            "operator": 1,
            "super_admin": 2
        }
        
        user_level = role_hierarchy.get(payload.get("role", "operator"), 0)
        required_level = role_hierarchy.get(required_role, 1)
        
        if user_level < required_level:
            raise AuthError(f"Insufficient permissions. Required: {required_role}")
        
        return payload


# ─── Client Token (for WebSocket/auth callbacks) ────────────────────

def generate_client_token(mac_address: str, session_id: int,
                          expiry_minutes: int = 120) -> str:
    """
    Generate a short-lived token for client WebSocket connections.
    
    Args:
        mac_address: Client MAC address
        session_id: Session ID
        expiry_minutes: Token validity in minutes
        
    Returns:
        str: JWT token
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": mac_address,
        "session_id": session_id,
        "iat": now,
        "exp": now + timedelta(minutes=expiry_minutes),
        "type": "client_access"
    }
    
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def verify_client_token(token: str) -> Dict:
    """
    Verify a client JWT token.
    
    Args:
        token: Client JWT token
        
    Returns:
        dict: Token payload
        
    Raises:
        AuthError: If token is invalid
    """
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        
        if payload.get("type") != "client_access":
            raise AuthError("Invalid token type")
        
        return payload
    except jwt.ExpiredSignatureError:
        raise AuthError("Client token has expired")
    except jwt.InvalidTokenError as e:
        raise AuthError(f"Invalid client token: {e}")


# ─── Utility Functions ──────────────────────────────────────────────

def generate_random_password(length: int = 16) -> str:
    """Generate a secure random password"""
    import secrets
    import string
    
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def mask_mac(mac_address: str) -> str:
    """Mask a MAC address for logging (show only first 3 octets)"""
    parts = mac_address.split(":")
    if len(parts) == 6:
        return ":".join(parts[:3]) + ":XX:XX:XX"
    return mac_address