-- Piso Wi-Fi Database Schema
-- Version: 1.0.0
-- Compatible with: SQLite 3.35+

-- Enable foreign key support
PRAGMA foreign_keys = ON;

-- =====================================================
-- 1. VOUCHERS: Voucher code management
-- =====================================================
CREATE TABLE IF NOT EXISTS vouchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    duration_minutes INTEGER NOT NULL,
    amount_php REAL DEFAULT 0.0,
    status TEXT DEFAULT 'active' CHECK (status IN ('active', 'used', 'expired', 'disabled')),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    redeemed_at DATETIME,
    redeemed_by_mac TEXT,
    prefix TEXT DEFAULT 'BATCH-001',
    expiry_date DATETIME,
    notes TEXT,
    
    -- Indexes
    UNIQUE(code)
);

CREATE INDEX IF NOT EXISTS idx_vouchers_code ON vouchers(code);
CREATE INDEX IF NOT EXISTS idx_vouchers_status ON vouchers(status);
CREATE INDEX IF NOT EXISTS idx_vouchers_prefix ON vouchers(prefix);
CREATE INDEX IF NOT EXISTS idx_vouchers_expiry ON vouchers(expiry_date);
CREATE INDEX IF NOT EXISTS idx_vouchers_redeemed_mac ON vouchers(redeemed_by_mac);

-- =====================================================
-- 2. SESSIONS: Active user sessions
-- =====================================================
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mac_address TEXT UNIQUE NOT NULL,
    client_ip TEXT,
    authenticated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    expiry_at DATETIME NOT NULL,
    payment_method TEXT CHECK (payment_method IN ('voucher', 'coin', 'admin', 'free')),
    voucher_code TEXT,
    credit_minutes INTEGER DEFAULT 0,
    is_active BOOLEAN DEFAULT 1,
    notes TEXT,
    
    -- Indexes
    UNIQUE(mac_address)
);

CREATE INDEX IF NOT EXISTS idx_sessions_mac ON sessions(mac_address);
CREATE INDEX IF NOT EXISTS idx_sessions_active ON sessions(is_active);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expiry_at);
CREATE INDEX IF NOT EXISTS idx_sessions_voucher ON sessions(voucher_code);

-- =====================================================
-- 3. COIN_RATES: Conversion rules for coin pulses
-- =====================================================
CREATE TABLE IF NOT EXISTS coin_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pulses INTEGER NOT NULL,
    amount_php REAL NOT NULL,
    duration_minutes INTEGER NOT NULL,
    active BOOLEAN DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    label TEXT,
    
    -- Each pulse count should be unique among active rates
    UNIQUE(pulses)
);

CREATE INDEX IF NOT EXISTS idx_coin_rates_pulses ON coin_rates(pulses);
CREATE INDEX IF NOT EXISTS idx_coin_rates_active ON coin_rates(active);

-- =====================================================
-- 4. DEVICE_CONTROL: GPIO & feature toggles (single row)
-- =====================================================
CREATE TABLE IF NOT EXISTS device_control (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    coin_enabled BOOLEAN DEFAULT 1,
    voucher_enabled BOOLEAN DEFAULT 1,
    coinslot_powered BOOLEAN DEFAULT 1,
    pulse_timeout_seconds INTEGER DEFAULT 5,
    idle_timeout_minutes INTEGER DEFAULT 120,
    fraud_threshold_pulses_per_min INTEGER DEFAULT 100,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Initialize default device control row
INSERT OR IGNORE INTO device_control (id, coin_enabled, voucher_enabled, coinslot_powered, 
    pulse_timeout_seconds, idle_timeout_minutes, fraud_threshold_pulses_per_min, updated_at)
VALUES (1, 1, 1, 1, 5, 120, 100, CURRENT_TIMESTAMP);

-- =====================================================
-- 5. ADMIN_USERS: Dashboard access control
-- =====================================================
CREATE TABLE IF NOT EXISTS admin_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    email TEXT,
    role TEXT DEFAULT 'operator' CHECK (role IN ('super_admin', 'operator')),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_login DATETIME,
    is_active BOOLEAN DEFAULT 1,
    failed_login_attempts INTEGER DEFAULT 0,
    locked_until DATETIME,
    
    UNIQUE(username)
);

CREATE INDEX IF NOT EXISTS idx_admin_username ON admin_users(username);
CREATE INDEX IF NOT EXISTS idx_admin_active ON admin_users(is_active);

-- =====================================================
-- 6. LOGS: Audit trail
-- =====================================================
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'voucher_redeemed', 'voucher_failed', 'coin_inserted',
        'session_started', 'session_expired', 'session_terminated',
        'mac_blocked', 'mac_unblocked', 'mac_paused', 'mac_unpaused',
        'admin_login', 'admin_logout', 'admin_action', 'admin_settings',
        'coinslot_enabled', 'coinslot_disabled', 'system_startup',
        'system_error', 'fraud_detected', 'rate_limited'
    )),
    mac_address TEXT,
    admin_user TEXT,
    details TEXT,  -- JSON payload as text
    severity TEXT DEFAULT 'info' CHECK (severity IN ('debug', 'info', 'warning', 'error', 'critical'))
);

CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON logs(timestamp);
CREATE INDEX IF NOT EXISTS idx_logs_event_type ON logs(event_type);
CREATE INDEX IF NOT EXISTS idx_logs_mac ON logs(mac_address);
CREATE INDEX IF NOT EXISTS idx_logs_admin ON logs(admin_user);
CREATE INDEX IF NOT EXISTS idx_logs_severity ON logs(severity);

-- =====================================================
-- 7. BLACKLIST: MAC blocking & pausing
-- =====================================================
CREATE TABLE IF NOT EXISTS blacklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mac_address TEXT UNIQUE NOT NULL,
    status TEXT DEFAULT 'disabled' CHECK (status IN ('paused', 'disabled')),
    reason TEXT,
    applied_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    applied_by TEXT,
    expires_at DATETIME,
    
    UNIQUE(mac_address)
);

CREATE INDEX IF NOT EXISTS idx_blacklist_mac ON blacklist(mac_address);
CREATE INDEX IF NOT EXISTS idx_blacklist_status ON blacklist(status);
CREATE INDEX IF NOT EXISTS idx_blacklist_expires ON blacklist(expires_at);

-- =====================================================
-- 8. REVENUE_SUMMARY: Daily aggregated stats (for fast dashboard queries)
-- =====================================================
CREATE TABLE IF NOT EXISTS revenue_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT UNIQUE NOT NULL,
    total_sessions INTEGER DEFAULT 0,
    voucher_sessions INTEGER DEFAULT 0,
    coin_sessions INTEGER DEFAULT 0,
    revenue_php REAL DEFAULT 0.0,
    unique_macs INTEGER DEFAULT 0,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_revenue_date ON revenue_summary(date);

-- =====================================================
-- DEFAULT DATA
-- =====================================================

-- Insert default coin rates (Philippine Peso)
INSERT OR IGNORE INTO coin_rates (pulses, amount_php, duration_minutes, active, label) 
VALUES 
    (1, 1.00, 15, 1, 'Piso 1 = 15 mins'),
    (5, 5.00, 90, 1, 'Piso 5 = 1.5 hours'),
    (10, 10.00, 180, 1, 'Piso 10 = 3 hours'),
    (20, 20.00, 360, 1, 'Piso 20 = 6 hours');

-- =====================================================
-- VIEWS (for convenience)
-- =====================================================

-- Active sessions view
CREATE VIEW IF NOT EXISTS active_sessions_view AS
SELECT 
    s.*,
    CASE 
        WHEN s.expiry_at > datetime('now') THEN 
            strftime('%s', s.expiry_at) - strftime('%s', 'now')
        ELSE 0 
    END as seconds_remaining,
    CASE
        WHEN s.payment_method = 'voucher' THEN v.code
        ELSE NULL
    END as voucher_code_display
FROM sessions s
LEFT JOIN vouchers v ON s.voucher_code = v.code
WHERE s.is_active = 1 AND s.expiry_at > datetime('now');

-- Daily revenue view
CREATE VIEW IF NOT EXISTS daily_revenue_view AS
SELECT 
    date,
    total_sessions,
    voucher_sessions,
    coin_sessions,
    revenue_php,
    unique_macs,
    ROUND(CASE WHEN total_sessions > 0 THEN revenue_php / total_sessions ELSE 0 END, 2) as avg_revenue_per_session
FROM revenue_summary
ORDER BY date DESC;

-- Blacklist status view
CREATE VIEW IF NOT EXISTS blacklist_active_view AS
SELECT * FROM blacklist 
WHERE status = 'disabled' 
   OR (status = 'paused' AND (expires_at IS NULL OR expires_at > datetime('now')));