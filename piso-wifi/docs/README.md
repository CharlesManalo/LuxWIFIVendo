# Piso Wi-Fi System

A complete, production-ready captive portal monetization system for public Wi-Fi hotspots. Designed for deployment on Orange Pi / Ubuntu SBC with K2 Phicom Router running OpenWrt + openNDS.

## Features

- **Dual Payment System**: Supports both voucher codes and coin-operated access
- **Real-Time Updates**: WebSocket-powered live credit display for coin insertions
- **Fraud Prevention**: Pulse rate limiting, MAC blacklisting, voucher one-time use
- **Admin Dashboard**: Comprehensive management interface with analytics
- **Zero External Dependencies**: Fully self-contained, works offline
- **Automatic Session Management**: Time-based expiration with idle detection
- **Responsive Design**: Mobile-first captive portal and admin dashboard

## Architecture

```
Internet → K2 Router (OpenWrt + openNDS) → Ubuntu/Orange Pi (Piso Wi-Fi System)
                                              ├── FastAPI Backend (Port 8000)
                                              ├── Captive Portal (Port 80)
                                              ├── Admin Dashboard (Port 8001)
                                              ├── SQLite Database
                                              └── GPIO Coin Handler
```

## Hardware Requirements

- **K2 Phicom Router** with OpenWrt 21.02+ and openNDS 9.8+
- **Orange Pi One** (or similar SBC) with Ubuntu 22.04/24.04 or Armbian
- **Coin Acceptor** (pulse output) connected to GPIO PA12 (Pin 3)
- **Relay Module** connected to GPIO PA1 (Pin 11) for coin slot control
- Ethernet cable between K2 LAN and Orange Pi

## Quick Start

### 1. Prepare the Orange Pi

```bash
# Install Ubuntu 22.04/24.04 or Armbian
# Set static IP: 192.168.1.239
# Ensure connectivity to K2 router: ping 192.168.1.1
```

### 2. Deploy Piso Wi-Fi

```bash
# SSH into Orange Pi
ssh user@192.168.1.239

# Download and extract the project
cd /opt
sudo git clone <repository> piso-wifi
# Or extract from archive

# Run setup
cd /opt/piso-wifi
sudo chmod +x setup.sh
sudo ./setup.sh
```

The setup script will:
- Install all system dependencies
- Set up Python environment
- Initialize SQLite database
- Generate SSL certificates
- Create systemd services
- Configure firewall rules
- Create admin user with random password

### 3. Configure openNDS on K2 Router

SSH into K2 router and configure openNDS FAS:

```bash
ssh root@192.168.1.1
uci set opennds.@opennds[0].enabled='1'
uci set opennds.@opennds[0].fwhook_enabled='1'
uci set opennds.@opennds[0].login_option_enabled='2'
uci set opennds.@opennds[0].themespec_path='http://192.168.1.239:8000/auth'
uci commit opennds
/etc/init.d/opennds restart
```

### 4. Access Admin Dashboard

- URL: `http://192.168.1.239:8001/admin`
- Default credentials are shown at the end of setup
- Change password immediately after first login

## Directory Structure

```
/opt/piso-wifi/
├── setup.sh                    # Automated deployment
├── config.json                 # System configuration
├── requirements.txt            # Python dependencies
├── main.py                     # FastAPI backend
├── database.py                 # SQLite ORM layer
├── auth.py                     # JWT + bcrypt authentication
├── opennds_controller.py       # openNDS API wrapper
├── gpio_handler.py             # GPIO coin slot service
├── portal/
│   └── index.html              # Captive portal (self-contained)
├── admin/
│   └── dashboard.html          # Admin dashboard (self-contained)
├── migrations/
│   └── 001_init.sql            # Database schema
├── systemd/
│   ├── piso-wifi.service       # Backend service
│   └── piso-gpio.service       # GPIO handler service
├── docs/
│   ├── README.md               # This file
│   ├── API.md                  # API reference
│   └── ARCHITECTURE.md         # System design
└── logs/
    ├── app.log                 # Application logs
    └── gpio.log                # GPIO handler logs
```

## Configuration

Edit `config.json` to customize:

| Setting | Description | Default |
|---------|-------------|---------|
| `gateway.ip` | K2 router IP | 192.168.1.1 |
| `server.port_api` | API port | 8000 |
| `gpio.pulse_input_pin` | Coin pulse GPIO pin | 3 (PA12) |
| `gpio.relay_output_pin` | Coin slot relay pin | 11 (PA1) |
| `security.bcrypt_rounds` | Password hashing rounds | 12 |
| `security.jwt_secret` | JWT signing secret | CHANGE_ME |

**Important**: Change `jwt_secret` before production deployment!

## Service Management

```bash
# Start/Stop/Restart
sudo systemctl start piso-wifi
sudo systemctl stop piso-wifi
sudo systemctl restart piso-wifi

# View status
sudo systemctl status piso-wifi

# View logs
sudo journalctl -u piso-wifi -f
sudo tail -f /opt/piso-wifi/logs/app.log

# GPIO service
sudo systemctl start piso-gpio
sudo journalctl -u piso-gpio -f
```

## Security Considerations

1. **Change Default JWT Secret**: Update `jwt_secret` in config.json
2. **Use Strong Admin Passwords**: Minimum 12 characters
3. **Firewall**: Only ports 80, 443, 8000, 8001 are exposed
4. **HTTPS**: Use self-signed cert or Let's Encrypt
5. **Rate Limiting**: 10 requests/minute per IP on voucher endpoint
6. **Session Timeout**: Admin sessions expire after 30 minutes

## Troubleshooting

| Problem | Solution |
|---------|----------|
| Portal not redirecting | Check openNDS status: `ndsctl status` |
| Vouchers not validating | Check DB permissions: `ls -la /opt/piso-wifi/db.sqlite3` |
| GPIO not detecting | Test pin: `cat /sys/class/gpio/gpio*` |
| WebSocket not updating | Check browser DevTools console |
| Service won't start | Check logs: `journalctl -u piso-wifi -n 50` |

## License

This project is provided as-is for educational and commercial use.

## Support

For issues and feature requests, please refer to the documentation or contact the system administrator.