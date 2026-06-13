# Piso Wi-Fi API Reference

## Base URLs

- **Captive Portal API**: `http://192.168.1.239:8000`
- **Admin API**: `http://192.168.1.239:8000/api/admin`
- **WebSocket**: `ws://192.168.1.239:8000/ws`

## Authentication

### Admin Endpoints
All admin endpoints require a Bearer token in the Authorization header:
```
Authorization: Bearer <jwt_token>
```

### Client Endpoints
Client-facing endpoints (captive portal) do not require authentication but are rate-limited.

---

## Client API Endpoints

### Get Device Status
Returns current system configuration and coin rates.

```
GET /api/device_status
```

**Response:**
```json
{
  "status": "success",
  "coin_enabled": true,
  "voucher_enabled": true,
  "coinslot_status": "enabled",
  "coin_rates": [
    {"pulses": 1, "amount_php": 1.00, "duration_minutes": 15, "label": "Piso 1 = 15 mins"},
    {"pulses": 5, "amount_php": 5.00, "duration_minutes": 90, "label": "Piso 5 = 1.5 hours"}
  ],
  "pulse_timeout_seconds": 5
}
```

### Redeem Voucher
Validate and redeem a voucher code.

```
POST /api/redeem_voucher
```

**Request Body:**
```json
{
  "voucher_code": "BATCH-20250101-ABC123",
  "mac_address": "AA:BB:CC:DD:EE:FF",
  "client_ip": "192.168.1.100"
}
```

**Success Response (200):**
```json
{
  "status": "success",
  "message": "Voucher redeemed. Access granted.",
  "expires_at": "2025-01-20T14:30:00",
  "duration_minutes": 120,
  "redirect_url": "http://www.google.com"
}
```

**Error Responses:**

| Status | Error Code | Description |
|--------|------------|-------------|
| 404 | VOUCHER_INVALID | Code not found |
| 410 | VOUCHER_EXPIRED | Voucher expired |
| 409 | VOUCHER_USED | Already redeemed |
| 403 | VOUCHER_DISABLED | Admin disabled |
| 403 | MAC_BLOCKED | Device blacklisted |
| 429 | RATE_LIMITED | Too many attempts |

### Activate Coin Session
Activate internet access after coin pulses.

```
POST /api/activate_coin_session
```

**Request Body:**
```json
{
  "mac_address": "AA:BB:CC:DD:EE:FF",
  "pulses": 5,
  "client_ip": "192.168.1.100"
}
```

**Success Response (200):**
```json
{
  "status": "success",
  "message": "Coin session activated. 5 PHP = 90 minutes",
  "session_id": 42,
  "expires_at": "2025-01-20T14:30:00",
  "duration_minutes": 90,
  "amount_php": 5.00,
  "redirect_url": "http://www.google.com"
}
```

### Check Session Status

```
GET /api/session_status?mac_address=AA:BB:CC:DD:EE:FF
```

**Response:**
```json
{
  "status": "success",
  "has_session": true,
  "session": {
    "id": 42,
    "mac_address": "AA:BB:CC:DD:EE:FF",
    "payment_method": "voucher",
    "expiry_at": "2025-01-20T14:30:00",
    "remaining_seconds": 3600,
    "credit_minutes": 60
  }
}
```

---

## WebSocket

Connect to `ws://192.168.1.239:8000/ws` for real-time updates.

### Client Messages

**Subscribe to pulse updates:**
```json
{"type": "subscribe_pulse"}
```

**Get device status:**
```json
{"type": "get_status"}
```

**Ping:**
```json
{"type": "ping"}
```

### Server Messages

**Pulse update:**
```json
{
  "type": "pulse_update",
  "pulse_count": 5,
  "session_pulses": 5,
  "timestamp": "2025-01-20T12:00:00",
  "credit": {
    "amount_php": 5.00,
    "duration_minutes": 90
  }
}
```

**Device status:**
```json
{
  "type": "device_status",
  "data": {
    "coin_enabled": true,
    "voucher_enabled": true,
    "coinslot_powered": true
  }
}
```

---

## Admin API Endpoints

### Authentication

#### Login
```
POST /api/admin/login
```

**Request:**
```json
{
  "username": "admin",
  "password": "your_password"
}
```

**Response:**
```json
{
  "status": "success",
  "token": "eyJhbGciOiJIUzI1NiIs...",
  "username": "admin",
  "role": "super_admin",
  "expires_in": 1800
}
```

#### Get Current User
```
GET /api/admin/me
Authorization: Bearer <token>
```

#### Logout
```
POST /api/admin/logout
Authorization: Bearer <token>
```

### Dashboard Statistics

#### Get Stats
```
GET /api/admin/stats
Authorization: Bearer <token>
```

**Response:**
```json
{
  "status": "success",
  "today": {
    "date": "2025-01-20",
    "vouchers_redeemed": 23,
    "coin_sessions": 15,
    "voucher_sessions": 9,
    "active_sessions": 8,
    "unique_macs": 31,
    "revenue_php": 450.50
  },
  "active_sessions": 8,
  "vouchers": {
    "total": 1000,
    "active": 850,
    "used": 120,
    "expired": 30
  },
  "system": {
    "coin_enabled": true,
    "voucher_enabled": true,
    "coinslot_powered": true,
    "gateway_online": true,
    "gateway_uptime": "16h 32m",
    "wifi_clients": 45
  }
}
```

### Voucher Management

#### Generate Vouchers
```
POST /api/admin/vouchers/generate
Authorization: Bearer <token>
```

**Request:**
```json
{
  "quantity": 100,
  "duration_minutes": 60,
  "prefix": "BATCH-001",
  "amount_php": 50.00,
  "expiry_date": "2025-12-31"
}
```

#### List Vouchers
```
GET /api/admin/vouchers?status=active&prefix=BATCH-001&limit=100&offset=0
Authorization: Bearer <token>
```

#### Disable Voucher
```
POST /api/admin/vouchers/{id}/disable
Authorization: Bearer <token>
```

#### Delete Voucher
```
DELETE /api/admin/vouchers/{id}
Authorization: Bearer <token>
```

### Session Management

#### List Sessions
```
GET /api/admin/sessions?active_only=true
Authorization: Bearer <token>
```

#### Terminate Session
```
POST /api/admin/sessions/{mac_address}/terminate
Authorization: Bearer <token>
```

#### Expire Old Sessions
```
POST /api/admin/sessions/expire-old
Authorization: Bearer <token>
```

### Blacklist Management

#### Get Blacklist
```
GET /api/admin/blacklist?status_filter=disabled
Authorization: Bearer <token>
```

#### Add to Blacklist
```
POST /api/admin/blacklist
Authorization: Bearer <token>
```

**Request:**
```json
{
  "mac_address": "AA:BB:CC:DD:EE:FF",
  "status": "disabled",
  "reason": "Spamming",
  "expires_at": "2025-01-25T00:00:00"
}
```

#### Remove from Blacklist
```
DELETE /api/admin/blacklist/{mac_address}
Authorization: Bearer <token>
```

### Device Control

#### Get Settings
```
GET /api/admin/device-control
Authorization: Bearer <token>
```

#### Update Settings
```
PUT /api/admin/device-control
Authorization: Bearer <token>
```

**Request:**
```json
{
  "coin_enabled": true,
  "voucher_enabled": true,
  "coinslot_powered": true
}
```

### Coin Rates

#### List Rates
```
GET /api/admin/coin-rates
Authorization: Bearer <token>
```

#### Create Rate
```
POST /api/admin/coin-rates
Authorization: Bearer <token>
```

**Request:**
```json
{
  "pulses": 20,
  "amount_php": 20.00,
  "duration_minutes": 360,
  "label": "Piso 20 = 6 hours"
}
```

#### Update Rate
```
PUT /api/admin/coin-rates/{id}
Authorization: Bearer <token>
```

#### Delete Rate
```
DELETE /api/admin/coin-rates/{id}
Authorization: Bearer <token>
```

### Admin Users (Super Admin Only)

#### List Users
```
GET /api/admin/users
Authorization: Bearer <token>
```

#### Create User
```
POST /api/admin/users
Authorization: Bearer <token>
```

**Request:**
```json
{
  "username": "operator1",
  "password": "secure_password",
  "email": "op1@piso.local",
  "role": "operator"
}
```

#### Delete User
```
DELETE /api/admin/users/{id}
Authorization: Bearer <token>
```

### Logs & Analytics

#### Get Logs
```
GET /api/admin/logs?event_type=voucher_redeemed&limit=100&offset=0
Authorization: Bearer <token>
```

#### Hourly Analytics
```
GET /api/admin/analytics/hourly?date=2025-01-20
Authorization: Bearer <token>
```

#### Revenue Analytics
```
GET /api/admin/analytics/revenue?days=30
Authorization: Bearer <token>
```

### System Control

#### openNDS Control
```
POST /api/admin/opennds/{action}
Authorization: Bearer <token>
```

Actions: `restart`, `stop`, `start`, `reload`, `status`

#### Get openNDS Clients
```
GET /api/admin/opennds/clients
Authorization: Bearer <token>
```

#### Database Backup
```
POST /api/admin/backup
Authorization: Bearer <token>
```

---

## Error Codes

| HTTP Status | Error Code | Description |
|-------------|------------|-------------|
| 400 | INVALID_PULSE_COUNT | No rate for pulse count |
| 401 | TOKEN_EXPIRED | JWT token expired |
| 401 | INVALID_TOKEN | Invalid JWT token |
| 403 | INSUFFICIENT_PERMISSIONS | Admin role required |
| 404 | VOUCHER_INVALID | Voucher code not found |
| 404 | NOT_FOUND | Resource not found |
| 409 | VOUCHER_USED | Voucher already redeemed |
| 410 | VOUCHER_EXPIRED | Voucher expired |
| 423 | ACCOUNT_LOCKED | Too many failed logins |
| 429 | RATE_LIMITED | Too many requests |
| 500 | DATABASE_ERROR | Database operation failed |

## Rate Limits

| Endpoint | Limit | Window |
|----------|-------|--------|
| `/api/redeem_voucher` | 10 requests | 60 seconds |
| `/api/activate_coin_session` | 10 requests | 60 seconds |
| Admin login | 5 attempts | 15 minutes lockout |

## Data Types

### MAC Address
Format: `AA:BB:CC:DD:EE:FF` (case insensitive, colon-separated)

### Voucher Code
Format: Alphanumeric with dashes, max 50 characters
Example: `BATCH-20250101-ABC123`

### Timestamps
ISO 8601 format: `2025-01-20T14:30:00`

### Currency
Philippine Peso (PHP), stored as decimal (e.g., `50.00`)