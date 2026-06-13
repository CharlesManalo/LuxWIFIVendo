"""
database.py - Piso Wi-Fi SQLite Database Layer
Handles connection pooling, schema init, CRUD, transactions, and logging.
Compatible with: Python 3.10+, SQLite 3.35+
"""

import sqlite3
import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

# Configure module logger
logger = logging.getLogger("piso.database")


class DatabaseError(Exception):
    """Custom database exception"""
    pass


class Database:
    """
    Thread-safe SQLite database manager with connection pooling.
    Handles all CRUD operations for the Piso Wi-Fi system.
    """
    
    def __init__(self, db_path: str = "/opt/piso-wifi/db.sqlite3"):
        self.db_path = db_path
        self._local = threading.local()
        self._lock = threading.Lock()
        
        # Ensure directory exists
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        
        # Initialize schema on first use
        self._init_schema()
        logger.info(f"Database initialized at {db_path}")
    
    # ─── Connection Management ──────────────────────────────────────
    
    def _get_connection(self) -> sqlite3.Connection:
        """Get thread-local connection (creates if needed)"""
        if not hasattr(self._local, "connection") or self._local.connection is None:
            self._local.connection = sqlite3.connect(
                self.db_path,
                timeout=20.0,
                check_same_thread=False,
                isolation_level=None  # Autocommit mode; we handle transactions manually
            )
            self._local.connection.row_factory = sqlite3.Row
            self._local.connection.execute("PRAGMA foreign_keys = ON")
            self._local.connection.execute("PRAGMA journal_mode = WAL")
            self._local.connection.execute("PRAGMA synchronous = NORMAL")
        return self._local.connection
    
    @contextmanager
    def transaction(self):
        """Context manager for database transactions"""
        conn = self._get_connection()
        try:
            conn.execute("BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception as e:
            conn.execute("ROLLBACK")
            logger.error(f"Transaction rolled back: {e}")
            raise DatabaseError(f"Transaction failed: {e}")
    
    def close(self):
        """Close thread-local connection"""
        if hasattr(self._local, "connection") and self._local.connection:
            self._local.connection.close()
            self._local.connection = None
    
    # ─── Schema Initialization ──────────────────────────────────────
    
    def _init_schema(self):
        """Initialize database schema from migration file"""
        migration_path = Path(__file__).parent / "migrations" / "001_init.sql"
        
        if not migration_path.exists():
            # Fallback: use default path relative to db
            migration_path = Path(self.db_path).parent / "migrations" / "001_init.sql"
        
        if migration_path.exists():
            with open(migration_path, "r") as f:
                schema_sql = f.read()
            
            conn = self._get_connection()
            conn.executescript(schema_sql)
            logger.info("Database schema initialized from migration file")
        else:
            logger.warning(f"Migration file not found at {migration_path}")
    
    # ─── Generic CRUD Operations ────────────────────────────────────
    
    def insert(self, table: str, data: Dict[str, Any]) -> int:
        """
        Insert a single row and return the new row ID.
        
        Args:
            table: Table name
            data: Dictionary of column_name -> value
            
        Returns:
            int: The rowid of the inserted row
        """
        if not data:
            raise DatabaseError("No data provided for insert")
        
        columns = ", ".join(data.keys())
        placeholders = ", ".join(["?"] * len(data))
        values = list(data.values())
        
        sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        
        try:
            with self.transaction() as conn:
                cursor = conn.execute(sql, values)
                row_id = cursor.lastrowid
                logger.debug(f"Inserted into {table}: id={row_id}")
                return row_id
        except sqlite3.IntegrityError as e:
            logger.error(f"Integrity error inserting into {table}: {e}")
            raise DatabaseError(f"Duplicate or invalid data: {e}")
        except sqlite3.Error as e:
            logger.error(f"Error inserting into {table}: {e}")
            raise DatabaseError(f"Insert failed: {e}")
    
    def update(self, table: str, data: Dict[str, Any], where: str, 
               where_params: Tuple = ()) -> int:
        """
        Update rows in a table.
        
        Args:
            table: Table name
            data: Dictionary of column_name -> new_value
            where: WHERE clause (without 'WHERE' keyword)
            where_params: Parameters for WHERE clause
            
        Returns:
            int: Number of rows updated
        """
        if not data:
            raise DatabaseError("No data provided for update")
        
        set_clause = ", ".join([f"{k} = ?" for k in data.keys()])
        values = list(data.values()) + list(where_params)
        
        sql = f"UPDATE {table} SET {set_clause} WHERE {where}"
        
        try:
            with self.transaction() as conn:
                cursor = conn.execute(sql, values)
                logger.debug(f"Updated {table}: {cursor.rowcount} rows")
                return cursor.rowcount
        except sqlite3.Error as e:
            logger.error(f"Error updating {table}: {e}")
            raise DatabaseError(f"Update failed: {e}")
    
    def delete(self, table: str, where: str, 
               where_params: Tuple = ()) -> int:
        """
        Delete rows from a table.
        
        Args:
            table: Table name
            where: WHERE clause (without 'WHERE' keyword)
            where_params: Parameters for WHERE clause
            
        Returns:
            int: Number of rows deleted
        """
        sql = f"DELETE FROM {table} WHERE {where}"
        
        try:
            with self.transaction() as conn:
                cursor = conn.execute(sql, where_params)
                logger.debug(f"Deleted from {table}: {cursor.rowcount} rows")
                return cursor.rowcount
        except sqlite3.Error as e:
            logger.error(f"Error deleting from {table}: {e}")
            raise DatabaseError(f"Delete failed: {e}")
    
    def query_one(self, sql: str, params: Tuple = ()) -> Optional[Dict[str, Any]]:
        """
        Execute a query and return a single row as a dictionary.
        
        Args:
            sql: SQL query string
            params: Query parameters
            
        Returns:
            dict or None: Single row as dictionary, or None if no results
        """
        try:
            conn = self._get_connection()
            cursor = conn.execute(sql, params)
            row = cursor.fetchone()
            return dict(row) if row else None
        except sqlite3.Error as e:
            logger.error(f"Query error: {e} | SQL: {sql}")
            raise DatabaseError(f"Query failed: {e}")
    
    def query_many(self, sql: str, params: Tuple = ()) -> List[Dict[str, Any]]:
        """
        Execute a query and return all rows as a list of dictionaries.
        
        Args:
            sql: SQL query string
            params: Query parameters
            
        Returns:
            list: List of row dictionaries
        """
        try:
            conn = self._get_connection()
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as e:
            logger.error(f"Query error: {e} | SQL: {sql}")
            raise DatabaseError(f"Query failed: {e}")
    
    def execute(self, sql: str, params: Tuple = ()) -> int:
        """
        Execute an arbitrary SQL statement.
        
        Args:
            sql: SQL statement
            params: Statement parameters
            
        Returns:
            int: Number of rows affected
        """
        try:
            with self.transaction() as conn:
                cursor = conn.execute(sql, params)
                return cursor.rowcount
        except sqlite3.Error as e:
            logger.error(f"Execution error: {e} | SQL: {sql}")
            raise DatabaseError(f"Execution failed: {e}")
    
    # ─── Voucher Operations ─────────────────────────────────────────
    
    def get_voucher_by_code(self, code: str) -> Optional[Dict]:
        """Get voucher by its code"""
        return self.query_one(
            "SELECT * FROM vouchers WHERE code = ?", (code,)
        )
    
    def redeem_voucher(self, code: str, mac_address: str) -> Dict:
        """
        Redeem a voucher code for a MAC address.
        
        Args:
            code: Voucher code
            mac_address: Client MAC address
            
        Returns:
            dict: Voucher details on success
            
        Raises:
            DatabaseError: If voucher is invalid, expired, or already used
        """
        voucher = self.get_voucher_by_code(code)
        
        if not voucher:
            raise DatabaseError("VOUCHER_INVALID")
        
        if voucher["status"] == "used":
            raise DatabaseError("VOUCHER_USED")
        
        if voucher["status"] == "disabled":
            raise DatabaseError("VOUCHER_DISABLED")
        
        if voucher["status"] == "expired":
            raise DatabaseError("VOUCHER_EXPIRED")
        
        if voucher["expiry_date"] and datetime.fromisoformat(voucher["expiry_date"]) < datetime.now():
            self.update("vouchers", {"status": "expired"}, "id = ?", (voucher["id"],))
            raise DatabaseError("VOUCHER_EXPIRED")
        
        # Mark voucher as used
        self.update("vouchers", {
            "status": "used",
            "redeemed_at": datetime.now().isoformat(),
            "redeemed_by_mac": mac_address
        }, "id = ?", (voucher["id"],))
        
        logger.info(f"Voucher {code} redeemed by MAC {mac_address}")
        return dict(voucher)
    
    def generate_vouchers(self, quantity: int, duration_minutes: int, 
                          prefix: str = "BATCH", amount_php: float = 0.0,
                          expiry_date: Optional[str] = None) -> List[str]:
        """
        Generate a batch of voucher codes.
        
        Args:
            quantity: Number of vouchers to generate
            duration_minutes: Internet time per voucher
            prefix: Batch prefix
            amount_php: Value in PHP
            expiry_date: Optional hard expiry date (ISO format)
            
        Returns:
            list: Generated voucher codes
        """
        import secrets
        import string
        
        codes = []
        batch_id = f"{prefix}-{datetime.now().strftime('%Y%m%d')}"
        
        for i in range(quantity):
            # Generate random code: BATCH-YYYYMMDD-XXXXXX
            random_part = ''.join(secrets.choice(
                string.ascii_uppercase + string.digits
            ) for _ in range(6))
            code = f"{batch_id}-{random_part}"
            
            try:
                self.insert("vouchers", {
                    "code": code,
                    "duration_minutes": duration_minutes,
                    "amount_php": amount_php,
                    "status": "active",
                    "prefix": batch_id,
                    "expiry_date": expiry_date,
                    "created_at": datetime.now().isoformat()
                })
                codes.append(code)
            except DatabaseError:
                # Retry with new code on collision
                continue
        
        logger.info(f"Generated {len(codes)} vouchers with prefix {batch_id}")
        return codes
    
    def get_voucher_stats(self) -> Dict:
        """Get voucher statistics for dashboard"""
        total = self.query_one("SELECT COUNT(*) as count FROM vouchers")
        active = self.query_one("SELECT COUNT(*) as count FROM vouchers WHERE status = 'active'")
        used = self.query_one("SELECT COUNT(*) as count FROM vouchers WHERE status = 'used'")
        expired = self.query_one("SELECT COUNT(*) as count FROM vouchers WHERE status = 'expired'")
        
        return {
            "total": total["count"] if total else 0,
            "active": active["count"] if active else 0,
            "used": used["count"] if used else 0,
            "expired": expired["count"] if expired else 0
        }
    
    # ─── Session Operations ─────────────────────────────────────────
    
    def create_session(self, mac_address: str, duration_minutes: int,
                       payment_method: str = "coin", voucher_code: Optional[str] = None,
                       client_ip: Optional[str] = None) -> Dict:
        """
        Create a new user session.
        
        Args:
            mac_address: Client MAC address
            duration_minutes: Session duration
            payment_method: 'voucher', 'coin', 'admin', or 'free'
            voucher_code: Associated voucher code (if applicable)
            client_ip: Client IP address
            
        Returns:
            dict: Session details
        """
        now = datetime.now()
        expiry = now + timedelta(minutes=duration_minutes)
        
        # Deactivate any existing session for this MAC
        self.update(
            "sessions",
            {"is_active": 0},
            "mac_address = ?",
            (mac_address,)
        )
        
        session_id = self.insert("sessions", {
            "mac_address": mac_address,
            "client_ip": client_ip,
            "authenticated_at": now.isoformat(),
            "expiry_at": expiry.isoformat(),
            "payment_method": payment_method,
            "voucher_code": voucher_code,
            "credit_minutes": duration_minutes,
            "is_active": 1
        })
        
        logger.info(f"Session created for {mac_address}: {duration_minutes} mins via {payment_method}")
        return {
            "id": session_id,
            "mac_address": mac_address,
            "expiry_at": expiry.isoformat(),
            "duration_minutes": duration_minutes
        }
    
    def get_session_by_mac(self, mac_address: str) -> Optional[Dict]:
        """Get active session by MAC address"""
        return self.query_one(
            """SELECT * FROM sessions 
               WHERE mac_address = ? AND is_active = 1 
               AND expiry_at > datetime('now')
               ORDER BY authenticated_at DESC LIMIT 1""",
            (mac_address,)
        )
    
    def get_active_sessions(self) -> List[Dict]:
        """Get all currently active sessions"""
        return self.query_many(
            """SELECT s.*, 
                CASE 
                    WHEN s.expiry_at > datetime('now') 
                    THEN strftime('%s', s.expiry_at) - strftime('%s', 'now')
                    ELSE 0 
                END as seconds_remaining
               FROM sessions s
               WHERE s.is_active = 1 AND s.expiry_at > datetime('now')
               ORDER BY s.authenticated_at DESC"""
        )
    
    def terminate_session(self, mac_address: str, reason: str = "admin_action") -> bool:
        """
        Terminate an active session.
        
        Args:
            mac_address: Client MAC address
            reason: Reason for termination
            
        Returns:
            bool: True if session was terminated
        """
        rowcount = self.update(
            "sessions",
            {"is_active": 0, "notes": reason},
            "mac_address = ? AND is_active = 1",
            (mac_address,)
        )
        
        if rowcount > 0:
            logger.info(f"Session terminated for {mac_address}: {reason}")
        
        return rowcount > 0
    
    def expire_old_sessions(self) -> int:
        """
        Mark expired sessions as inactive.
        
        Returns:
            int: Number of sessions expired
        """
        rowcount = self.update(
            "sessions",
            {"is_active": 0, "notes": "Session timeout"},
            "is_active = 1 AND expiry_at <= datetime('now')"
        )
        
        if rowcount > 0:
            logger.info(f"Expired {rowcount} old sessions")
        
        return rowcount
    
    # ─── Coin Rate Operations ───────────────────────────────────────
    
    def get_active_coin_rates(self) -> List[Dict]:
        """Get all active coin conversion rates"""
        return self.query_many(
            "SELECT * FROM coin_rates WHERE active = 1 ORDER BY pulses ASC"
        )
    
    def get_coin_rate_by_pulses(self, pulses: int) -> Optional[Dict]:
        """Get coin rate for specific pulse count"""
        return self.query_one(
            "SELECT * FROM coin_rates WHERE pulses = ? AND active = 1",
            (pulses,)
        )
    
    def update_coin_rate(self, rate_id: int, data: Dict) -> bool:
        """Update a coin rate entry"""
        rowcount = self.update("coin_rates", data, "id = ?", (rate_id,))
        return rowcount > 0
    
    # ─── Device Control Operations ──────────────────────────────────
    
    def get_device_control(self) -> Dict:
        """Get device control settings (always returns single row)"""
        result = self.query_one("SELECT * FROM device_control WHERE id = 1")
        if not result:
            # Create default if missing
            self.insert("device_control", {
                "id": 1,
                "coin_enabled": 1,
                "voucher_enabled": 1,
                "coinslot_powered": 1,
                "pulse_timeout_seconds": 5,
                "idle_timeout_minutes": 120,
                "fraud_threshold_pulses_per_min": 100,
                "updated_at": datetime.now().isoformat()
            })
            result = self.query_one("SELECT * FROM device_control WHERE id = 1")
        return dict(result)
    
    def update_device_control(self, data: Dict) -> bool:
        """Update device control settings"""
        data["updated_at"] = datetime.now().isoformat()
        rowcount = self.update("device_control", data, "id = 1")
        return rowcount > 0
    
    # ─── Blacklist Operations ───────────────────────────────────────
    
    def is_mac_blacklisted(self, mac_address: str) -> Optional[Dict]:
        """
        Check if a MAC is blacklisted.
        
        Returns:
            dict with 'status' and 'reason' if blacklisted, None otherwise
        """
        entry = self.query_one(
            """SELECT * FROM blacklist 
               WHERE mac_address = ? 
               AND (status = 'disabled' 
                    OR (status = 'paused' AND (expires_at IS NULL OR expires_at > datetime('now'))))""",
            (mac_address,)
        )
        return dict(entry) if entry else None
    
    def add_to_blacklist(self, mac_address: str, status: str = "disabled",
                         reason: str = "", applied_by: str = "",
                         expires_at: Optional[str] = None) -> int:
        """
        Add or update a MAC address in the blacklist.
        
        Args:
            mac_address: MAC to block
            status: 'disabled' (permanent) or 'paused' (temporary)
            reason: Why it's blocked
            applied_by: Admin who applied the block
            expires_at: For temporary pauses (ISO format)
            
        Returns:
            int: Row ID of blacklist entry
        """
        # Check if already exists
        existing = self.query_one(
            "SELECT id FROM blacklist WHERE mac_address = ?",
            (mac_address,)
        )
        
        if existing:
            self.update("blacklist", {
                "status": status,
                "reason": reason,
                "applied_by": applied_by,
                "expires_at": expires_at,
                "applied_at": datetime.now().isoformat()
            }, "id = ?", (existing["id"],))
            return existing["id"]
        else:
            return self.insert("blacklist", {
                "mac_address": mac_address,
                "status": status,
                "reason": reason,
                "applied_by": applied_by,
                "expires_at": expires_at,
                "applied_at": datetime.now().isoformat()
            })
    
    def remove_from_blacklist(self, mac_address: str) -> bool:
        """Remove a MAC from the blacklist"""
        rowcount = self.delete("blacklist", "mac_address = ?", (mac_address,))
        return rowcount > 0
    
    def get_blacklist(self, status: Optional[str] = None) -> List[Dict]:
        """Get blacklist entries, optionally filtered by status"""
        if status:
            return self.query_many(
                "SELECT * FROM blacklist WHERE status = ? ORDER BY applied_at DESC",
                (status,)
            )
        return self.query_many(
            "SELECT * FROM blacklist ORDER BY applied_at DESC"
        )
    
    # ─── Admin User Operations ──────────────────────────────────────
    
    def get_admin_by_username(self, username: str) -> Optional[Dict]:
        """Get admin user by username"""
        return self.query_one(
            "SELECT * FROM admin_users WHERE username = ? AND is_active = 1",
            (username,)
        )
    
    def create_admin(self, username: str, password_hash: str,
                     email: str = "", role: str = "operator") -> int:
        """Create a new admin user"""
        return self.insert("admin_users", {
            "username": username,
            "password_hash": password_hash,
            "email": email,
            "role": role,
            "created_at": datetime.now().isoformat(),
            "is_active": 1
        })
    
    def update_admin_login(self, username: str, failed_attempts: int = 0,
                           locked_until: Optional[str] = None):
        """Update admin login tracking"""
        self.update("admin_users", {
            "last_login": datetime.now().isoformat() if failed_attempts == 0 else None,
            "failed_login_attempts": failed_attempts,
            "locked_until": locked_until
        }, "username = ?", (username,))
    
    def get_all_admins(self) -> List[Dict]:
        """Get all admin users"""
        return self.query_many(
            "SELECT id, username, email, role, created_at, last_login, is_active, "
            "failed_login_attempts, locked_until FROM admin_users ORDER BY created_at"
        )
    
    # ─── Logging Operations ─────────────────────────────────────────
    
    def log_event(self, event_type: str, mac_address: Optional[str] = None,
                  admin_user: Optional[str] = None, details: Optional[Dict] = None,
                  severity: str = "info") -> int:
        """
        Log an event to the audit trail.
        
        Args:
            event_type: Type of event
            mac_address: Related MAC address
            admin_user: Admin who performed the action
            details: Additional details as dict (will be JSON serialized)
            severity: debug, info, warning, error, critical
            
        Returns:
            int: Log entry ID
        """
        details_json = json.dumps(details) if details else None
        
        return self.insert("logs", {
            "timestamp": datetime.now().isoformat(),
            "event_type": event_type,
            "mac_address": mac_address,
            "admin_user": admin_user,
            "details": details_json,
            "severity": severity
        })
    
    def get_logs(self, event_type: Optional[str] = None,
                 mac_address: Optional[str] = None,
                 admin_user: Optional[str] = None,
                 severity: Optional[str] = None,
                 limit: int = 100, offset: int = 0) -> List[Dict]:
        """
        Query logs with optional filters.
        
        Args:
            event_type: Filter by event type
            mac_address: Filter by MAC
            admin_user: Filter by admin
            severity: Filter by severity
            limit: Max results
            offset: Pagination offset
            
        Returns:
            list: Log entries
        """
        conditions = []
        params = []
        
        if event_type:
            conditions.append("event_type = ?")
            params.append(event_type)
        if mac_address:
            conditions.append("mac_address = ?")
            params.append(mac_address)
        if admin_user:
            conditions.append("admin_user = ?")
            params.append(admin_user)
        if severity:
            conditions.append("severity = ?")
            params.append(severity)
        
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        
        return self.query_many(
            f"""SELECT * FROM logs 
                WHERE {where_clause}
                ORDER BY timestamp DESC
                LIMIT ? OFFSET ?""",
            tuple(params) + (limit, offset)
        )
    
    # ─── Analytics & Statistics ─────────────────────────────────────
    
    def get_today_stats(self) -> Dict:
        """Get today's statistics for dashboard"""
        today = datetime.now().strftime("%Y-%m-%d")
        
        # Vouchers redeemed today
        vouchers_today = self.query_one(
            """SELECT COUNT(*) as count FROM vouchers 
               WHERE DATE(redeemed_at) = DATE('now')"""
        )
        
        # Coin sessions today
        coin_sessions = self.query_one(
            """SELECT COUNT(*) as count FROM sessions 
               WHERE payment_method = 'coin' AND DATE(authenticated_at) = DATE('now')"""
        )
        
        # Voucher sessions today
        voucher_sessions = self.query_one(
            """SELECT COUNT(*) as count FROM sessions 
               WHERE payment_method = 'voucher' AND DATE(authenticated_at) = DATE('now')"""
        )
        
        # Active sessions now
        active_now = self.query_one(
            """SELECT COUNT(*) as count FROM sessions 
               WHERE is_active = 1 AND expiry_at > datetime('now')"""
        )
        
        # Unique MACs today
        unique_macs = self.query_one(
            """SELECT COUNT(DISTINCT mac_address) as count FROM sessions 
               WHERE DATE(authenticated_at) = DATE('now')"""
        )
        
        # Revenue estimate (from voucher amounts + coin estimates)
        revenue = self.query_one(
            """SELECT 
                COALESCE(SUM(v.amount_php), 0) as voucher_revenue
               FROM sessions s
               JOIN vouchers v ON s.voucher_code = v.code
               WHERE DATE(s.authenticated_at) = DATE('now')"""
        )
        
        return {
            "date": today,
            "vouchers_redeemed": vouchers_today["count"] if vouchers_today else 0,
            "coin_sessions": coin_sessions["count"] if coin_sessions else 0,
            "voucher_sessions": voucher_sessions["count"] if voucher_sessions else 0,
            "active_sessions": active_now["count"] if active_now else 0,
            "unique_macs": unique_macs["count"] if unique_macs else 0,
            "revenue_php": round(revenue["voucher_revenue"], 2) if revenue else 0.0
        }
    
    def get_hourly_stats(self, date: Optional[str] = None) -> List[Dict]:
        """Get hourly breakdown for a specific date"""
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")
        
        return self.query_many(
            """SELECT 
                strftime('%H', authenticated_at) as hour,
                COUNT(*) as sessions,
                SUM(CASE WHEN payment_method = 'coin' THEN 1 ELSE 0 END) as coin_sessions,
                SUM(CASE WHEN payment_method = 'voucher' THEN 1 ELSE 0 END) as voucher_sessions
               FROM sessions
               WHERE DATE(authenticated_at) = ?
               GROUP BY hour
               ORDER BY hour""",
            (date,)
        )
    
    def update_revenue_summary(self, date: Optional[str] = None):
        """Update or create daily revenue summary"""
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")
        
        stats = self.get_today_stats()
        
        self.execute(
            """INSERT INTO revenue_summary 
               (date, total_sessions, voucher_sessions, coin_sessions, revenue_php, unique_macs, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
               ON CONFLICT(date) DO UPDATE SET
               total_sessions = excluded.total_sessions,
               voucher_sessions = excluded.voucher_sessions,
               coin_sessions = excluded.coin_sessions,
               revenue_php = excluded.revenue_php,
               unique_macs = excluded.unique_macs,
               updated_at = datetime('now')""",
            (date, 
             stats["coin_sessions"] + stats["voucher_sessions"],
             stats["voucher_sessions"],
             stats["coin_sessions"],
             stats["revenue_php"],
             stats["unique_macs"])
        )
    
    # ─── Backup & Maintenance ───────────────────────────────────────
    
    def backup(self, backup_path: Optional[str] = None) -> str:
        """
        Create a backup of the database.
        
        Args:
            backup_path: Destination path (auto-generated if None)
            
        Returns:
            str: Path to backup file
        """
        if not backup_path:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = f"{self.db_path}.backup_{timestamp}"
        
        try:
            # Use SQLite backup API
            source = self._get_connection()
            dest = sqlite3.connect(backup_path)
            source.backup(dest)
            dest.close()
            logger.info(f"Database backed up to {backup_path}")
            return backup_path
        except sqlite3.Error as e:
            logger.error(f"Backup failed: {e}")
            raise DatabaseError(f"Backup failed: {e}")
    
    def cleanup_old_logs(self, days: int = 90) -> int:
        """
        Delete log entries older than specified days.
        
        Returns:
            int: Number of entries deleted
        """
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        rowcount = self.delete("logs", "timestamp < ?", (cutoff,))
        logger.info(f"Cleaned up {rowcount} old log entries")
        return rowcount


# ─── Singleton Instance ─────────────────────────────────────────────

_db_instance: Optional[Database] = None


def get_db(db_path: str = "/opt/piso-wifi/db.sqlite3") -> Database:
    """Get or create singleton database instance"""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database(db_path)
    return _db_instance


def reset_db():
    """Reset singleton (mainly for testing)"""
    global _db_instance
    if _db_instance:
        _db_instance.close()
    _db_instance = None