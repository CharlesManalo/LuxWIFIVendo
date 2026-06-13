"""
opennds_controller.py - openNDS API Wrapper
Handles all communication with the K2 router's openNDS captive portal.
Supports both ndsctl CLI and HTTP API fallback.
Compatible with: openNDS 9.8.0+
"""

import logging
import re
import subprocess
import time
from typing import Dict, List, Optional, Tuple

import httpx

# Configure module logger
logger = logging.getLogger("piso.opennds")


class OpenNDSError(Exception):
    """Custom openNDS exception"""
    pass


class OpenNDSController:
    """
    Controller for openNDS on K2 Router.
    Manages client authentication, deauthentication, and status queries.
    """
    
    def __init__(self, gateway_ip: str = "192.168.1.1", port: int = 2050,
                 timeout: int = 10, retries: int = 3):
        """
        Initialize openNDS controller.
        
        Args:
            gateway_ip: K2 router IP address
            port: openNDS port (default: 2050)
            timeout: Request timeout in seconds
            retries: Number of retries on failure
        """
        self.gateway_ip = gateway_ip
        self.port = port
        self.timeout = timeout
        self.retries = retries
        self.base_url = f"http://{gateway_ip}:{port}"
        
        # Test connectivity on init
        self._test_connection()
    
    # ─── Connection Testing ─────────────────────────────────────────
    
    def _test_connection(self):
        """Test connectivity to openNDS gateway"""
        try:
            result = self.get_status()
            logger.info(f"openNDS connection OK: {self.gateway_ip}:{self.port}")
        except Exception as e:
            logger.warning(f"openNDS connection test failed: {e}. Will retry on operations.")
    
    def _run_ndsctl(self, args: List[str]) -> Tuple[bool, str, str]:
        """
        Run ndsctl command with retry logic.
        
        Args:
            args: Command arguments
            
        Returns:
            tuple: (success, stdout, stderr)
        """
        cmd = ["ndsctl"] + args
        
        for attempt in range(self.retries):
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False  # We'll handle return code ourselves
                )
                
                if result.returncode == 0:
                    return True, result.stdout, result.stderr
                
                # Check for specific errors
                if "Socket connect error" in result.stderr:
                    logger.warning(f"ndsctl socket error (attempt {attempt + 1})")
                    time.sleep(1)
                    continue
                
                logger.error(f"ndsctl error: {result.stderr}")
                return False, result.stdout, result.stderr
                
            except subprocess.TimeoutExpired:
                logger.warning(f"ndsctl timeout (attempt {attempt + 1})")
                time.sleep(1)
            except FileNotFoundError:
                logger.warning("ndsctl not found, falling back to HTTP API")
                return False, "", "ndsctl not found"
            except Exception as e:
                logger.error(f"ndsctl exception: {e}")
                time.sleep(1)
        
        return False, "", "Max retries exceeded"
    
    def _http_request(self, endpoint: str, params: Optional[Dict] = None) -> Dict:
        """
        Make HTTP request to openNDS API.
        
        Args:
            endpoint: API endpoint path
            params: Query parameters
            
        Returns:
            dict: Response data
        """
        url = f"{self.base_url}{endpoint}"
        
        for attempt in range(self.retries):
            try:
                response = httpx.get(url, params=params, timeout=self.timeout)
                
                if response.status_code == 200:
                    return {
                        "success": True,
                        "status_code": response.status_code,
                        "text": response.text,
                        "json": self._parse_response(response.text)
                    }
                
                logger.warning(f"HTTP {response.status_code} from openNDS (attempt {attempt + 1})")
                time.sleep(1)
                
            except httpx.TimeoutException:
                logger.warning(f"HTTP timeout (attempt {attempt + 1})")
                time.sleep(1)
            except httpx.ConnectError as e:
                logger.warning(f"Connection error: {e}")
                time.sleep(1)
            except Exception as e:
                logger.error(f"HTTP request error: {e}")
                time.sleep(1)
        
        return {
            "success": False,
            "error": "Max retries exceeded",
            "text": "",
            "json": {}
        }
    
    def _parse_response(self, text: str) -> Dict:
        """Parse openNDS text response into dict"""
        result = {}
        
        # Try to parse key-value pairs
        for line in text.strip().split('\n'):
            line = line.strip()
            if ':' in line:
                key, value = line.split(':', 1)
                result[key.strip().lower().replace(' ', '_')] = value.strip()
        
        return result
    
    # ─── Authentication Operations ──────────────────────────────────
    
    def authenticate_mac(self, mac_address: str) -> bool:
        """
        Authenticate (whitelist) a MAC address in openNDS.
        
        Args:
            mac_address: Client MAC address (AA:BB:CC:DD:EE:FF)
            
        Returns:
            bool: True if authentication succeeded
        """
        # Normalize MAC address
        mac = self._normalize_mac(mac_address)
        
        # Try ndsctl first (preferred method)
        success, stdout, stderr = self._run_ndsctl(["auth", mac])
        
        if success:
            logger.info(f"MAC authenticated via ndsctl: {mac}")
            return True
        
        # Fallback to HTTP API
        logger.debug(f"ndsctl failed, trying HTTP API for auth: {mac}")
        response = self._http_request("/", {
            "action": "auth",
            "mac": mac
        })
        
        if response.get("success"):
            logger.info(f"MAC authenticated via HTTP: {mac}")
            return True
        
        logger.error(f"Failed to authenticate MAC {mac}: {stderr or response.get('error')}")
        return False
    
    def deauthenticate_mac(self, mac_address: str) -> bool:
        """
        Deauthenticate (remove) a MAC address from openNDS.
        
        Args:
            mac_address: Client MAC address
            
        Returns:
            bool: True if deauthentication succeeded
        """
        mac = self._normalize_mac(mac_address)
        
        # Try ndsctl first
        success, stdout, stderr = self._run_ndsctl(["deauth", mac])
        
        if success:
            logger.info(f"MAC deauthenticated via ndsctl: {mac}")
            return True
        
        # Fallback to HTTP API
        response = self._http_request("/", {
            "action": "deauth",
            "mac": mac
        })
        
        if response.get("success"):
            logger.info(f"MAC deauthenticated via HTTP: {mac}")
            return True
        
        logger.error(f"Failed to deauthenticate MAC {mac}: {stderr or response.get('error')}")
        return False
    
    def deauthenticate_all(self) -> bool:
        """
        Deauthenticate all clients.
        
        Returns:
            bool: True if operation succeeded
        """
        success, stdout, stderr = self._run_ndsctl(["deauth", "all"])
        
        if success:
            logger.info("All clients deauthenticated")
            return True
        
        logger.error(f"Failed to deauthenticate all: {stderr}")
        return False
    
    # ─── Client Information ─────────────────────────────────────────
    
    def get_client_list(self) -> List[Dict]:
        """
        Get list of currently connected/authenticated clients.
        
        Returns:
            list: Client information dictionaries
        """
        success, stdout, stderr = self._run_ndsctl(["clients"])
        
        clients = []
        
        if success and stdout:
            clients = self._parse_clients_output(stdout)
        else:
            # Try HTTP fallback
            response = self._http_request("/", {"action": "clients"})
            if response.get("success"):
                clients = self._parse_clients_output(response.get("text", ""))
        
        return clients
    
    def get_client_info(self, mac_address: str) -> Optional[Dict]:
        """
        Get information about a specific client.
        
        Args:
            mac_address: Client MAC address
            
        Returns:
            dict or None: Client information
        """
        mac = self._normalize_mac(mac_address)
        
        success, stdout, stderr = self._run_ndsctl(["json", mac])
        
        if success and stdout:
            try:
                import json
                return json.loads(stdout)
            except json.JSONDecodeError:
                return self._parse_client_detail(stdout)
        
        return None
    
    def get_status(self) -> Dict:
        """
        Get openNDS status information.
        
        Returns:
            dict: Status information
        """
        success, stdout, stderr = self._run_ndsctl(["status"])
        
        if success and stdout:
            return self._parse_status_output(stdout)
        
        # Fallback to HTTP
        response = self._http_request("/", {"action": "status"})
        return response.get("json", {})
    
    def get_traffic(self, mac_address: str) -> Dict:
        """
        Get traffic statistics for a client.
        
        Args:
            mac_address: Client MAC
            
        Returns:
            dict: Traffic statistics
        """
        mac = self._normalize_mac(mac_address)
        
        success, stdout, stderr = self._run_ndsctl(["traffic", mac])
        
        if success and stdout:
            return self._parse_traffic_output(stdout)
        
        return {}
    
    # ─── openNDS Configuration ──────────────────────────────────────
    
    def reload(self) -> bool:
        """Reload openNDS configuration"""
        success, _, stderr = self._run_ndsctl(["reload"])
        if success:
            logger.info("openNDS configuration reloaded")
        else:
            logger.error(f"Failed to reload openNDS: {stderr}")
        return success
    
    def stop(self) -> bool:
        """Stop openNDS service"""
        success, _, stderr = self._run_ndsctl(["stop"])
        if success:
            logger.info("openNDS stopped")
        else:
            logger.error(f"Failed to stop openNDS: {stderr}")
        return success
    
    def start(self) -> bool:
        """Start openNDS service"""
        success, _, stderr = self._run_ndsctl(["start"])
        if success:
            logger.info("openNDS started")
        else:
            logger.error(f"Failed to start openNDS: {stderr}")
        return success
    
    def restart(self) -> bool:
        """Restart openNDS service"""
        success, _, stderr = self._run_ndsctl(["restart"])
        if success:
            logger.info("openNDS restarted")
        else:
            logger.error(f"Failed to restart openNDS: {stderr}")
        return success
    
    # ─── Output Parsing ─────────────────────────────────────────────
    
    def _normalize_mac(self, mac: str) -> str:
        """Normalize MAC address to standard format"""
        # Remove any whitespace and convert to uppercase
        mac = mac.strip().upper()
        # Ensure proper colon format
        if '-' in mac:
            mac = mac.replace('-', ':')
        if ':' not in mac and len(mac) == 12:
            mac = ':'.join(mac[i:i+2] for i in range(0, 12, 2))
        return mac
    
    def _parse_clients_output(self, output: str) -> List[Dict]:
        """Parse ndsctl clients output into structured data"""
        clients = []
        current_client = {}
        
        for line in output.split('\n'):
            line = line.strip()
            
            if not line or line.startswith('---'):
                if current_client:
                    clients.append(current_client)
                    current_client = {}
                continue
            
            if ':' in line:
                key, value = line.split(':', 1)
                key = key.strip().lower().replace(' ', '_')
                value = value.strip()
                
                # Handle nested data
                if key == 'mac':
                    current_client['mac_address'] = value
                elif key == 'ip':
                    current_client['ip_address'] = value
                elif key == 'token':
                    current_client['token'] = value
                elif key == 'state':
                    current_client['state'] = value
                elif key in ['download', 'upload']:
                    # Parse byte counts
                    try:
                        current_client[key + '_kb'] = int(value) / 1024
                    except ValueError:
                        current_client[key] = value
                elif key in ['session_start', 'session_end']:
                    current_client[key] = value
                else:
                    current_client[key] = value
        
        if current_client:
            clients.append(current_client)
        
        return clients
    
    def _parse_client_detail(self, output: str) -> Dict:
        """Parse detailed client information"""
        info = {}
        
        for line in output.split('\n'):
            line = line.strip()
            if ':' in line:
                key, value = line.split(':', 1)
                info[key.strip().lower().replace(' ', '_')] = value.strip()
        
        return info
    
    def _parse_status_output(self, output: str) -> Dict:
        """Parse openNDS status output"""
        status = {
            "raw": output,
            "clients": 0,
            "uptime": "",
            "version": "",
            "gateway": "",
            "online": False
        }
        
        for line in output.split('\n'):
            line = line.strip()
            if ':' in line:
                key, value = line.split(':', 1)
                key = key.strip().lower().replace(' ', '_')
                value = value.strip()
                
                if key == 'version':
                    status['version'] = value
                elif key == 'gateway':
                    status['gateway'] = value
                elif key == 'uptime':
                    status['uptime'] = value
                elif key in ['client_count', 'clients', 'authenticated_clients']:
                    try:
                        status['clients'] = int(value)
                    except ValueError:
                        status['clients'] = value
                elif key == 'status':
                    status['online'] = value.lower() in ['running', 'active', 'online']
        
        return status
    
    def _parse_traffic_output(self, output: str) -> Dict:
        """Parse traffic statistics output"""
        traffic = {
            "download_bytes": 0,
            "upload_bytes": 0,
            "download_kb": 0,
            "upload_kb": 0
        }
        
        for line in output.split('\n'):
            line = line.strip()
            if ':' in line:
                key, value = line.split(':', 1)
                key = key.strip().lower().replace(' ', '_')
                value = value.strip()
                
                try:
                    num_value = int(value)
                    if key in ['download', 'download_bytes', 'down']:
                        traffic['download_bytes'] = num_value
                        traffic['download_kb'] = round(num_value / 1024, 2)
                    elif key in ['upload', 'upload_bytes', 'up']:
                        traffic['upload_bytes'] = num_value
                        traffic['upload_kb'] = round(num_value / 1024, 2)
                except ValueError:
                    traffic[key] = value
        
        return traffic
    
    # ─── Batch Operations ───────────────────────────────────────────
    
    def sync_sessions(self, active_macs: List[str]) -> Tuple[List[str], List[str]]:
        """
        Synchronize openNDS with database sessions.
        Ensures only active MACs are authenticated.
        
        Args:
            active_macs: List of MACs that should be authenticated
            
        Returns:
            tuple: (authenticated, deauthenticated) MAC lists
        """
        current_clients = self.get_client_list()
        current_macs = {c.get('mac_address', '').upper() for c in current_clients}
        
        active_set = set(m.upper() for m in active_macs)
        
        # MACs to authenticate (in active_set but not in current_macs)
        to_auth = active_set - current_macs
        # MACs to deauthenticate (in current_macs but not in active_set)
        to_deauth = current_macs - active_set
        
        authenticated = []
        deauthenticated = []
        
        for mac in to_auth:
            if self.authenticate_mac(mac):
                authenticated.append(mac)
        
        for mac in to_deauth:
            if self.deauthenticate_mac(mac):
                deauthenticated.append(mac)
        
        logger.info(f"Session sync: {len(authenticated)} authenticated, {len(deauthenticated)} deauthenticated")
        
        return authenticated, deauthenticated
    
    def get_gateway_uptime(self) -> str:
        """Get gateway uptime string"""
        status = self.get_status()
        return status.get("uptime", "unknown")
    
    def is_gateway_online(self) -> bool:
        """Check if openNDS gateway is reachable"""
        try:
            status = self.get_status()
            return status.get("online", False)
        except Exception:
            return False


# ─── Singleton ──────────────────────────────────────────────────────

_nds_controller: Optional[OpenNDSController] = None


def get_nds_controller(gateway_ip: str = "192.168.1.1", port: int = 2050) -> OpenNDSController:
    """Get or create singleton openNDS controller"""
    global _nds_controller
    if _nds_controller is None:
        _nds_controller = OpenNDSController(gateway_ip, port)
    return _nds_controller