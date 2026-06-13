# Piso Wi-Fi System Architecture

## Overview

The Piso Wi-Fi system uses a **hybrid architecture** that separates the network gateway function from the application logic, enabling better performance, flexibility, and maintainability.

```
┌─────────────────────────────────────────────────────────────────┐
│                        INTERNET (ISP)                            │
└───────────────────────────┬─────────────────────────────────────┘
                            │ eth0.2 (VLAN)
                            ▼
┌──────────────────────────────────────────────────────────────────┐
│ K2 ROUTER (OpenWrt 21.02.5 + openNDS 9.8.0)                    │
│  • IP: 192.168.1.1                                             │
│  • WiFi AP + DHCP + DNS Firewall                               │
│  • openNDS intercepts HTTP → redirects to FAS                  │
│  • FAS URL: http://192.168.1.239:8000/auth                     │
│  • Authenticates MACs via ndsctl/HTTP API                      │
└────────────┬─────────────────────────────────────────────────────┘
             │ Ethernet LAN: 192.168.1.0/24
             ▼
┌──────────────────────────────────────────────────────────────────┐
│ ORANGE PI / UBUNTU (Authentication Brain)                       │
│  • IP: 192.168.1.239 (static)                                  │
│  • FastAPI Backend (port 8000)                                 │
│  • Captive Portal (port 80)                                    │
│  • Admin Dashboard (port 8001)                                 │
│  • SQLite Database                                             │
│  • GPIO Handler (coin slot)                                    │
│  • WebSocket Server (real-time updates)                        │
└──────────────────────────────────────────────────────────────────┘
```

## Design Principles

1. **Separation of Concerns**: Router handles networking, Ubuntu handles logic
2. **Stateless API**: All state stored in SQLite, services can restart without data loss
3. **Offline-First**: No external CDN dependencies, works without internet
4. **Fraud Resistance**: Multiple layers of validation and rate limiting
5. **Zero-Touch Deployment**: Automated setup with systemd services

## Component Breakdown

### 1. K2 Router (OpenWrt + openNDS)

**Role**: Network Gateway

| Function | Responsibility |
|----------|---------------|
| WiFi AP | Broadcast SSID, handle wireless clients |
| DHCP | Assign IPs 192.168.1.x to connected devices |
| DNS | Resolve domain names, handle DNS hijacking |
| Firewall | Block unauthenticated traffic |
| openNDS | Captive portal detection, FAS redirection |
| Traffic Control | Optional bandwidth limiting per client |

**openNDS Flow**:
1. Client connects to WiFi → gets IP via DHCP
2. Client makes HTTP request → intercepted by openNDS
3. openNDS checks if MAC is authenticated
4. If not authenticated → redirect to FAS URL
5. After successful auth → whitelist MAC for internet access

**Authentication Methods**:
- `ndsctl auth <mac>` - CLI method (preferred)
- HTTP API with action=auth parameter (fallback)

### 2. FastAPI Backend (main.py)

**Role**: Application Server

**Modules**:

| Module | Purpose |
|--------|---------|
| main.py | FastAPI app, endpoints, WebSocket, static files |
| database.py | SQLite connection pool, CRUD, transactions |
| auth.py | bcrypt hashing, JWT tokens, rate limiting |
| opennds_controller.py | K2 router API wrapper |

**API Layers**:

```
Client Request → Router → FastAPI → Authentication → Business Logic → Database
                                     (JWT/bcrypt)    (Validation)    (SQLite)
```

**Endpoint Categories**:

| Category | Endpoints | Auth |
|----------|-----------|------|
| Health | `/health` | None |
| Portal Pages | `/`, `/auth`, `/admin` | None |
| Client API | `/api/device_status`, `/api/redeem_voucher`, `/api/activate_coin_session` | None (rate limited) |
| WebSocket | `/ws` | None |
| Admin Auth | `/api/admin/login`, `/api/admin/logout` | None |
| Admin Data | All `/api/admin/*` except login | JWT Bearer |

### 3. SQLite Database

**Role**: Persistent Data Store

**Tables**:

| Table | Purpose | Key Fields |
|-------|---------|------------|
| `vouchers` | Voucher code management | code, duration, status, expiry |
| `sessions` | Active user sessions | mac_address, expiry, payment_method |
| `coin_rates` | Pulse-to-credit conversion | pulses, amount_php, duration |
| `device_control` | System toggles (single row) | coin_enabled, voucher_enabled |
| `admin_users` | Dashboard access control | username, password_hash, role |
| `logs` | Audit trail | event_type, mac, details |
| `blacklist` | MAC blocking | mac_address, status, reason |
| `revenue_summary` | Daily aggregated stats | date, revenue, sessions |

**WAL Mode**: Write-Ahead Logging enabled for better concurrent access.

**Views**:
- `active_sessions_view` - Currently online sessions with remaining time
- `daily_revenue_view` - Revenue summaries with averages
- `blacklist_active_view` - Currently active blacklist entries

### 4. GPIO Handler (gpio_handler.py)

**Role**: Hardware Interface

**Pin Configuration**:

| Pin | Function | Mode | Description |
|-----|----------|------|-------------|
| PA12 (Pin 3) | Input | Interrupt | Coin pulse detection |
| PA1 (Pin 11) | Output | Manual | Coin slot power relay |

**Pulse Detection Logic**:

```
Interrupt Triggered
    ↓
Debounce Check (< 100ms = bounce, ignore)
    ↓
Fraud Check (> 100 pulses/min = fraud, disable)
    ↓
Timeout Check (> 5s since last pulse = reset)
    ↓
Increment Counter → Broadcast via WebSocket
    ↓
Credit Check (matching pulse count? show activate button)
```

**Fraud Protection**:
- **Bounce Filtering**: Ignores pulses < 100ms apart
- **Rate Limiting**: Disables coin slot if > 100 pulses/minute
- **Timeout Reset**: Resets counter if gap > 5 seconds between pulses
- **Auto-Disable**: Sets PA1 LOW to physically disable coin slot

### 5. Captive Portal (portal/index.html)

**Role**: Client User Interface

**States**:

| State | Condition | UI Shown |
|-------|-----------|----------|
| A | Coin + Voucher enabled | Both sections |
| B | Voucher only | Voucher input only |
| C | Coin only | Coin rates + credit display |
| D | Both disabled | Maintenance message |

**Features**:
- Mobile-first responsive design (320px - 2560px)
- Real-time credit updates via WebSocket
- Offline-capable (no external CDN)
- WCAG 2.1 AA accessible
- Dark theme (AMOLED-friendly)

### 6. Admin Dashboard (admin/dashboard.html)

**Role**: Management Interface

**Pages**:

| Page | Features |
|------|----------|
| Overview | KPI cards, system status, quick actions |
| Vouchers | Generate, list, disable, delete |
| Sessions | View active, terminate, expire old |
| Blacklist | Add/remove MACs, set status |
| Settings | Toggle systems, coin rates, admin users |
| Analytics | Hourly usage, revenue breakdown |
| Logs | Audit trail, export CSV/JSON |

**Authentication**:
- JWT tokens stored in localStorage
- Role-based access (super_admin vs operator)
- Auto-logout on 401 responses
- Session timeout after 30 minutes

## Data Flow

### Voucher Redemption Flow

```
Client → WiFi → openNDS redirect → Portal → Enter Voucher
                                                    ↓
Server validates → Check blacklist → Check voucher status
                                                    ↓
Valid: Create session → openNDS auth MAC → Redirect to internet
Invalid: Show error → Allow retry
```

### Coin Session Flow

```
Client → WiFi → openNDS redirect → Portal (shows credit display)
                                         ↑
                                    WebSocket updates
                                         ↑
Coin inserted → GPIO interrupt → Pulse count → Credit calculation
                                         ↓
Client clicks Activate → Server validates → Create session
                                         ↓
                              openNDS auth MAC → Redirect to internet
```

### Admin Action Flow

```
Admin → Login → JWT token → Navigate dashboard
                                ↓
                        CRUD operations → Database
                                ↓
                        Real-time UI updates
                                ↓
                        openNDS control (restart, client management)
```

## Security Architecture

### Authentication Layers

```
┌─────────────────────────────────────────┐
│ 1. Client MAC Validation                │
│    - Format check, blacklist check      │
├─────────────────────────────────────────┤
│ 2. Rate Limiting                        │
│    - Per-IP: 10 req/min                 │
│    - Per-MAC: 3 failed attempts         │
├─────────────────────────────────────────┤
│ 3. Voucher Validation                   │
│    - One-time use, expiry check         │
├─────────────────────────────────────────┤
│ 4. Admin Authentication                 │
│    - bcrypt password hashing            │
│    - JWT tokens with expiry             │
│    - Account lockout after 5 fails      │
├─────────────────────────────────────────┤
│ 5. HTTPS/TLS                            │
│    - Self-signed certificates           │
├─────────────────────────────────────────┤
│ 6. Firewall                             │
│    - UFW: only 80, 443, 8000, 8001     │
└─────────────────────────────────────────┘
```

### Fraud Prevention

| Attack Vector | Mitigation |
|---------------|------------|
| MAC Spoofing | Vouchers tied to first-redeeming MAC |
| Brute Force Vouchers | Rate limiting per IP, max 10/min |
| Coin Pulse Injection | Bounce filtering, rate limiting |
| Replay Attacks | Voucher one-time use, session tracking |
| Admin Password Guessing | Account lockout, bcrypt hashing |
| Session Hijacking | JWT tokens with expiry |

## Performance Considerations

### Database
- SQLite with WAL mode for concurrent reads
- Connection pooling via thread-local storage
- Indexed fields: code, status, mac_address, timestamp
- Daily revenue summaries for fast dashboard queries

### API
- Async FastAPI with uvicorn
- Static files served directly (no template rendering)
- WebSocket for real-time updates (avoids polling)

### Memory Usage
- Designed for 512MB RAM systems
- SQLite file-based (minimal memory footprint)
- No caching layer needed (sufficient for < 1000 concurrent users)

## Deployment Model

### Services

| Service | Type | Auto-Restart | Logs |
|---------|------|--------------|------|
| piso-wifi | systemd | Always | journald + file |
| piso-gpio | systemd | Always | journald + file |
| nginx | systemd | Always | journald |

### File Locations

| File | Path | Permissions |
|------|------|-------------|
| Application | /opt/piso-wifi/ | 755 root:root |
| Database | /opt/piso-wifi/db.sqlite3 | 644 root:root |
| Logs | /opt/piso-wifi/logs/ | 755 root:root |
| SSL Certs | /opt/piso-wifi/ssl/ | 600 (key), 644 (cert) |
| Config | /opt/piso-wifi/config.json | 644 root:root |
| Services | /etc/systemd/system/piso-*.service | 644 root:root |

### Backup Strategy

- **Automatic**: SQLite backup every 6 hours via cron
- **Manual**: `/api/admin/backup` endpoint
- **Retention**: 30 days of backups
- **Command**: `cp db.sqlite3 db.sqlite3.backup_YYYYMMDD_HHMMSS`

## Monitoring

### Health Check
```
GET /health
→ {"status": "healthy", "timestamp": "..."}
```

### Log Files
- Application: `/opt/piso-wifi/logs/app.log`
- GPIO: `/opt/piso-wifi/logs/gpio.log`
- System: `journalctl -u piso-wifi`

### Key Metrics to Monitor
- Active session count
- Voucher redemption rate
- Coin insertion frequency
- Gateway connectivity
- Database size
- Failed login attempts

## Scaling Considerations

The current architecture supports:
- **~500 concurrent active sessions**
- **~50 new authentications per minute**
- **~1000 voucher codes** without performance degradation

For higher loads:
1. Replace SQLite with PostgreSQL
2. Add Redis for session caching
3. Load balance across multiple Orange Pi units
4. Use dedicated openNDS gateway (x86)

## Future Enhancements

- [ ] Multi-location support
- [ ] Cloud-based admin panel
- [ ] Mobile app for operators
- [ ] SMS voucher delivery
- [ ] QR code voucher scanning
- [ ] Bandwidth limiting per session
- [ ] Advertising injection (captive portal)
- [ ] Multi-currency support
- [ ] Thermal printer integration for vouchers