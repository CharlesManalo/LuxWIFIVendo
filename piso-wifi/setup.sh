#!/bin/bash
###############################################################################
# setup.sh - Piso Wi-Fi Automated Deployment Script
# 
# Description:
#   Automated setup script for Piso Wi-Fi system on Ubuntu/Armbian.
#   Installs dependencies, initializes database, creates SSL certificates,
#   configures systemd services, and sets up firewall rules.
#
# Usage:
#   sudo chmod +x setup.sh
#   sudo ./setup.sh
#
# Compatible with: Ubuntu 22.04/24.04 LTS, Armbian (Orange Pi)
###############################################################################

set -euo pipefail

# ─── Configuration ──────────────────────────────────────────────────────────
INSTALL_DIR="/opt/piso-wifi"
DB_PATH="${INSTALL_DIR}/db.sqlite3"
LOG_DIR="${INSTALL_DIR}/logs"
CONFIG_FILE="${INSTALL_DIR}/config.json"
SERVICE_USER="root"
PYTHON_VERSION_MIN="3.10"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# ─── Helper Functions ───────────────────────────────────────────────────────

log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[OK]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

print_banner() {
    echo -e "${GREEN}"
    cat << "EOF"
    ____  _                        _    _       _       __ _____ 
   / __ \(_)___ ___  ____ _____   | |  | |     | |     / /| ____|
  / /_/ / / __ `__ \/ __ `/ __ \  | |  | | __ _| |__  / /_| |__  
 / ____/ / / / / / / /_/ / / / /  | |/\| |/ _` | '_ \| '_ \___ \ 
/_/   /_/_/ /_/ /_/\__,_/_/ /_/   \__/\__/\__,_|_.__/| (_) |__) |
                                                      \___/____/ 
EOF
    echo -e "${NC}"
    echo -e "${BLUE}Piso Wi-Fi System - Automated Setup${NC}"
    echo -e "${BLUE}====================================${NC}"
    echo ""
}

check_root() {
    if [[ $EUID -ne 0 ]]; then
        log_error "This script must be run as root (use sudo)"
        exit 1
    fi
}

check_os() {
    if [[ -f /etc/os-release ]]; then
        . /etc/os-release
        log_info "Detected OS: $NAME $VERSION_ID"
        
        if [[ "$ID" != "ubuntu" && "$ID" != "debian" && "$ID" != "armbian" ]]; then
            log_warn "This script is designed for Ubuntu/Debian/Armbian. Proceed with caution."
        fi
    else
        log_warn "Cannot detect OS. Proceeding anyway."
    fi
}

# ─── Phase 1: System Dependencies ───────────────────────────────────────────

install_system_deps() {
    log_info "Phase 1: Installing system dependencies..."
    
    export DEBIAN_FRONTEND=noninteractive
    
    apt-get update -qq
    
    local packages=(
        python3
        python3-pip
        python3-venv
        sqlite3
        curl
        wget
        git
        build-essential
        python3-dev
        libffi-dev
        libssl-dev
        pkg-config
        nginx
        ufw
        logrotate
    )
    
    for pkg in "${packages[@]}"; do
        if ! dpkg -l | grep -q "^ii  $pkg "; then
            log_info "Installing $pkg..."
            apt-get install -y -qq "$pkg" || log_warn "Failed to install $pkg"
        else
            log_success "$pkg already installed"
        fi
    done
    
    log_success "System dependencies installed"
}

# ─── Phase 2: Python Environment ────────────────────────────────────────────

setup_python() {
    log_info "Phase 2: Setting up Python environment..."
    
    # Check Python version
    local py_version
    py_version=$(python3 --version 2>&1 | awk '{print $2}')
    log_info "Python version: $py_version"
    
    # Create virtual environment (optional but recommended)
    if [[ ! -d "${INSTALL_DIR}/venv" ]]; then
        log_info "Creating Python virtual environment..."
        python3 -m venv "${INSTALL_DIR}/venv"
    fi
    
    # Install Python dependencies
    log_info "Installing Python packages..."
    
    if [[ -f "${INSTALL_DIR}/requirements.txt" ]]; then
        # Use virtual environment pip if available, otherwise system pip
        if [[ -f "${INSTALL_DIR}/venv/bin/pip" ]]; then
            "${INSTALL_DIR}/venv/bin/pip" install --upgrade pip
            "${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"
        else
            pip3 install --upgrade pip
            pip3 install -r "${INSTALL_DIR}/requirements.txt"
        fi
    else
        log_warn "requirements.txt not found, installing core packages..."
        local pip_cmd="pip3"
        [[ -f "${INSTALL_DIR}/venv/bin/pip" ]] && pip_cmd="${INSTALL_DIR}/venv/bin/pip"
        
        $pip_cmd install fastapi uvicorn websockets bcrypt PyJWT python-jose httpx requests
    fi
    
    # Try to install GPIO library
    log_info "Attempting to install GPIO libraries..."
    local pip_cmd="pip3"
    [[ -f "${INSTALL_DIR}/venv/bin/pip" ]] && pip_cmd="${INSTALL_DIR}/venv/bin/pip"
    
    # Try Orange Pi GPIO
    $pip_cmd install OrangePi.GPIO 2>/dev/null || \
        $pip_cmd install OPi.GPIO 2>/dev/null || \
        $pip_cmd install RPi.GPIO 2>/dev/null || \
        log_warn "No GPIO library could be installed. Coin slot will run in test mode."
    
    log_success "Python environment ready"
}

# ─── Phase 3: Directory Structure ───────────────────────────────────────────

setup_directories() {
    log_info "Phase 3: Setting up directory structure..."
    
    mkdir -p "${INSTALL_DIR}"/{portal,admin,migrations,systemd,docs,logs}
    
    # Set permissions
    chmod 755 "${INSTALL_DIR}"
    chmod 755 "${LOG_DIR}"
    
    log_success "Directories created"
}

# ─── Phase 4: Database Initialization ───────────────────────────────────────

init_database() {
    log_info "Phase 4: Initializing database..."
    
    if [[ -f "$DB_PATH" ]]; then
        log_warn "Database already exists at $DB_PATH"
        read -rp "Recreate database? (y/N): " recreate
        if [[ "$recreate" =~ ^[Yy]$ ]]; then
            mv "$DB_PATH" "$DB_PATH.backup.$(date +%Y%m%d_%H%M%S)"
            log_info "Existing database backed up"
        else
            log_info "Skipping database initialization"
            return
        fi
    fi
    
    # Initialize schema using Python
    python3 << 'PYEOF'
import sys
sys.path.insert(0, '/opt/piso-wifi')
from database import Database

db = Database('/opt/piso-wifi/db.sqlite3')

# Insert default coin rates
rates = [
    (1, 1.00, 15, 1, 'Piso 1 = 15 mins'),
    (5, 5.00, 90, 1, 'Piso 5 = 1.5 hours'),
    (10, 10.00, 180, 1, 'Piso 10 = 3 hours'),
    (20, 20.00, 360, 1, 'Piso 20 = 6 hours'),
]

for pulses, amount, duration, active, label in rates:
    try:
        db.insert('coin_rates', {
            'pulses': pulses,
            'amount_php': amount,
            'duration_minutes': duration,
            'active': active,
            'label': label
        })
    except Exception as e:
        print(f'Rate {pulses} pulses already exists')

print('Database initialized successfully')
PYEOF
    
    chmod 644 "$DB_PATH"
    log_success "Database initialized"
}

# ─── Phase 5: SSL Certificates ──────────────────────────────────────────────

setup_ssl() {
    log_info "Phase 5: Setting up SSL certificates..."
    
    local cert_dir="${INSTALL_DIR}/ssl"
    mkdir -p "$cert_dir"
    
    if [[ ! -f "${cert_dir}/server.crt" || ! -f "${cert_dir}/server.key" ]]; then
        log_info "Generating self-signed SSL certificate..."
        
        openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
            -keyout "${cert_dir}/server.key" \
            -out "${cert_dir}/server.crt" \
            -subj "/C=PH/ST=NCR/L=Manila/O=Piso Wi-Fi/CN=192.168.1.239" \
            2>/dev/null
        
        chmod 600 "${cert_dir}/server.key"
        chmod 644 "${cert_dir}/server.crt"
        
        log_success "Self-signed SSL certificate generated"
    else
        log_success "SSL certificates already exist"
    fi
}

# ─── Phase 6: Systemd Services ──────────────────────────────────────────────

setup_systemd() {
    log_info "Phase 6: Configuring systemd services..."
    
    # Copy service files
    if [[ -f "${INSTALL_DIR}/systemd/piso-wifi.service" ]]; then
        cp "${INSTALL_DIR}/systemd/piso-wifi.service" /etc/systemd/system/
        log_success "piso-wifi.service installed"
    else
        log_warn "piso-wifi.service not found"
    fi
    
    if [[ -f "${INSTALL_DIR}/systemd/piso-gpio.service" ]]; then
        cp "${INSTALL_DIR}/systemd/piso-gpio.service" /etc/systemd/system/
        log_success "piso-gpio.service installed"
    else
        log_warn "piso-gpio.service not found"
    fi
    
    # Reload systemd
    systemctl daemon-reload
    
    # Enable services
    systemctl enable piso-wifi.service 2>/dev/null || log_warn "Failed to enable piso-wifi.service"
    systemctl enable piso-gpio.service 2>/dev/null || log_warn "Failed to enable piso-gpio.service"
    
    log_success "Systemd services configured"
}

# ─── Phase 7: Firewall ──────────────────────────────────────────────────────

setup_firewall() {
    log_info "Phase 7: Configuring firewall..."
    
    # Check if UFW is available
    if command -v ufw &> /dev/null; then
        log_info "Configuring UFW firewall..."
        
        # Allow SSH (don't lock yourself out!)
        ufw allow 22/tcp comment 'SSH' || true
        
        # Allow HTTP/HTTPS
        ufw allow 80/tcp comment 'HTTP' || true
        ufw allow 443/tcp comment 'HTTPS' || true
        
        # Allow Piso Wi-Fi API
        ufw allow 8000/tcp comment 'Piso Wi-Fi FAS API' || true
        ufw allow 8001/tcp comment 'Piso Wi-Fi Admin' || true
        
        # Allow WebSocket
        ufw allow 8000 comment 'Piso Wi-Fi WebSocket' || true
        
        # Enable UFW if not already enabled
        if ! ufw status | grep -q "Status: active"; then
            log_info "Enabling UFW firewall..."
            echo "y" | ufw enable || true
        fi
        
        ufw status
        log_success "Firewall configured"
    else
        log_warn "UFW not found. Please configure firewall manually."
        log_info "Required ports: 22 (SSH), 80 (HTTP), 443 (HTTPS), 8000 (API), 8001 (Admin)"
    fi
}

# ─── Phase 8: Log Rotation ──────────────────────────────────────────────────

setup_logrotate() {
    log_info "Phase 8: Configuring log rotation..."
    
    cat > /etc/logrotate.d/piso-wifi << 'EOF'
/opt/piso-wifi/logs/*.log {
    daily
    rotate 30
    compress
    delaycompress
    missingok
    notifempty
    create 644 root root
    sharedscripts
    postrotate
        systemctl reload piso-wifi 2>/dev/null || true
    endscript
}
EOF
    
    log_success "Log rotation configured"
}

# ─── Phase 9: Admin User ────────────────────────────────────────────────────

create_admin_user() {
    log_info "Phase 9: Creating admin user..."
    
    # Check if admin already exists
    local admin_exists
    admin_exists=$(sqlite3 "$DB_PATH" "SELECT COUNT(*) FROM admin_users WHERE username='admin';" 2>/dev/null || echo "0")
    
    if [[ "$admin_exists" -gt 0 ]]; then
        log_warn "Admin user already exists"
        return
    fi
    
    # Generate random password
    local admin_password
    admin_password=$(openssl rand -base64 12)
    
    # Create admin user
    python3 << PYEOF
import sys
sys.path.insert(0, '/opt/piso-wifi')
from database import Database
from auth import hash_password

db = Database('/opt/piso-wifi/db.sqlite3')

password_hash = hash_password('${admin_password}')

db.insert('admin_users', {
    'username': 'admin',
    'password_hash': password_hash,
    'email': 'admin@piso.local',
    'role': 'super_admin',
    'is_active': 1
})

print('Admin user created successfully')
PYEOF
    
    log_success "Admin user created"
    echo ""
    echo -e "${GREEN}========================================${NC}"
    echo -e "${GREEN}  Admin Credentials:${NC}"
    echo -e "${GREEN}    Username: admin${NC}"
    echo -e "${GREEN}    Password: ${admin_password}${NC}"
    echo -e "${GREEN}========================================${NC}"
    echo ""
    
    # Save credentials to file
    cat > "${INSTALL_DIR}/.admin_credentials" << EOF
Admin Credentials
==================
Username: admin
Password: ${admin_password}
URL: https://192.168.1.239:8001/admin

Generated: $(date)
Please change the password after first login!
EOF
    
    chmod 600 "${INSTALL_DIR}/.admin_credentials"
}

# ─── Phase 10: File Permissions ─────────────────────────────────────────────

set_permissions() {
    log_info "Phase 10: Setting file permissions..."
    
    chown -R root:root "${INSTALL_DIR}"
    chmod -R 755 "${INSTALL_DIR}"
    chmod 644 "${CONFIG_FILE}" 2>/dev/null || true
    chmod -R 755 "${INSTALL_DIR}/portal"
    chmod -R 755 "${INSTALL_DIR}/admin"
    
    log_success "Permissions set"
}

# ─── Phase 11: Nginx Configuration ──────────────────────────────────────────

setup_nginx() {
    log_info "Phase 11: Configuring Nginx reverse proxy..."
    
    if [[ ! -f /etc/nginx/nginx.conf ]]; then
        log_warn "Nginx not installed, skipping reverse proxy setup"
        return
    fi
    
    cat > /etc/nginx/sites-available/piso-wifi << 'EOF'
server {
    listen 80;
    server_name _;
    
    # Captive portal (openNDS FAS)
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
    
    # WebSocket support
    location /ws {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}

# Admin dashboard (optional - separate port)
server {
    listen 8001;
    server_name _;
    
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
    
    location /ws {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
EOF
    
    # Enable site
    ln -sf /etc/nginx/sites-available/piso-wifi /etc/nginx/sites-enabled/piso-wifi 2>/dev/null || true
    
    # Remove default site if exists
    rm -f /etc/nginx/sites-enabled/default 2>/dev/null || true
    
    # Test and reload nginx
    nginx -t 2>/dev/null && systemctl reload nginx || log_warn "Nginx configuration test failed"
    
    log_success "Nginx configured"
}

# ─── Phase 12: Start Services ───────────────────────────────────────────────

start_services() {
    log_info "Phase 12: Starting services..."
    
    systemctl start piso-wifi 2>/dev/null || log_warn "Failed to start piso-wifi (check logs with: journalctl -u piso-wifi)"
    sleep 2
    systemctl start piso-gpio 2>/dev/null || log_warn "Failed to start piso-gpio (GPIO may not be available)"
    
    # Show status
    echo ""
    log_info "Service Status:"
    systemctl is-active piso-wifi &>/dev/null && log_success "piso-wifi: running" || log_warn "piso-wifi: not running"
    systemctl is-active piso-gpio &>/dev/null && log_success "piso-gpio: running" || log_warn "piso-gpio: not running"
}

# ─── Verification ───────────────────────────────────────────────────────────

verify_installation() {
    log_info "Verifying installation..."
    
    local errors=0
    
    # Check files
    [[ -f "${INSTALL_DIR}/main.py" ]] && log_success "main.py found" || { log_error "main.py missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/database.py" ]] && log_success "database.py found" || { log_error "database.py missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/auth.py" ]] && log_success "auth.py found" || { log_error "auth.py missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/gpio_handler.py" ]] && log_success "gpio_handler.py found" || { log_error "gpio_handler.py missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/opennds_controller.py" ]] && log_success "opennds_controller.py found" || { log_error "opennds_controller.py missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/config.json" ]] && log_success "config.json found" || { log_error "config.json missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/portal/index.html" ]] && log_success "portal/index.html found" || { log_error "portal/index.html missing"; ((errors++)); }
    [[ -f "${INSTALL_DIR}/admin/dashboard.html" ]] && log_success "admin/dashboard.html found" || { log_error "admin/dashboard.html missing"; ((errors++)); }
    [[ -f "$DB_PATH" ]] && log_success "Database initialized" || { log_error "Database not initialized"; ((errors++)); }
    
    # Check services
    [[ -f /etc/systemd/system/piso-wifi.service ]] && log_success "piso-wifi.service installed" || { log_error "piso-wifi.service not installed"; ((errors++)); }
    [[ -f /etc/systemd/system/piso-gpio.service ]] && log_success "piso-gpio.service installed" || { log_error "piso-gpio.service not installed"; ((errors++)); }
    
    echo ""
    if [[ $errors -eq 0 ]]; then
        log_success "Installation verified successfully!"
    else
        log_warn "Installation completed with $errors warnings/errors"
    fi
}

# ─── Print Summary ──────────────────────────────────────────────────────────

print_summary() {
    local ip_address
    ip_address=$(hostname -I | awk '{print $1}')
    
    echo ""
    echo -e "${GREEN}╔══════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${GREEN}║          PISO WI-FI INSTALLATION COMPLETE                     ║${NC}"
    echo -e "${GREEN}╚══════════════════════════════════════════════════════════════╝${NC}"
    echo ""
    echo -e "${BLUE}Service URLs:${NC}"
    echo -e "  Captive Portal: http://${ip_address}:8000/"
    echo -e "  Admin Dashboard: http://${ip_address}:8001/admin"
    echo ""
    echo -e "${BLUE}System Commands:${NC}"
    echo -e "  Start services:  sudo systemctl start piso-wifi piso-gpio"
    echo -e "  Stop services:   sudo systemctl stop piso-wifi piso-gpio"
    echo -e "  View logs:       sudo journalctl -u piso-wifi -f"
    echo -e "  View GPIO logs:  sudo journalctl -u piso-gpio -f"
    echo -e "  Database:        sqlite3 ${DB_PATH}"
    echo ""
    echo -e "${BLUE}Configuration:${NC}"
    echo -e "  Config file:     ${CONFIG_FILE}"
    echo -e "  Database:        ${DB_PATH}"
    echo -e "  Install dir:     ${INSTALL_DIR}"
    echo ""
    
    if [[ -f "${INSTALL_DIR}/.admin_credentials" ]]; then
        echo -e "${YELLOW}Admin credentials saved to: ${INSTALL_DIR}/.admin_credentials${NC}"
    fi
    
    echo -e "${BLUE}Next Steps:${NC}"
    echo -e "  1. Configure openNDS on K2 router to use FAS URL: http://${ip_address}:8000/auth"
    echo -e "  2. Log into admin dashboard and generate voucher codes"
    echo -e "  3. Connect coin slot hardware to GPIO pins"
    echo -e "  4. Test the captive portal with a client device"
    echo ""
}

# ─── Main ───────────────────────────────────────────────────────────────────

main() {
    print_banner
    check_root
    check_os
    
    log_info "Starting Piso Wi-Fi installation..."
    log_info "Install directory: ${INSTALL_DIR}"
    echo ""
    
    # Create install directory if running from different location
    if [[ "$(pwd)" != "$INSTALL_DIR" ]]; then
        log_info "Copying files to ${INSTALL_DIR}..."
        mkdir -p "$INSTALL_DIR"
        cp -r . "$INSTALL_DIR/" 2>/dev/null || {
            log_error "Failed to copy files. Please run setup.sh from the project directory."
            exit 1
        }
    fi
    
    # Run all phases
    install_system_deps
    setup_directories
    setup_python
    init_database
    setup_ssl
    setup_systemd
    setup_firewall
    setup_logrotate
    create_admin_user
    set_permissions
    setup_nginx
    start_services
    
    echo ""
    verify_installation
    print_summary
}

# Run main function
main "$@"