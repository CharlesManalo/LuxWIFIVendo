"""
gpio_handler.py - GPIO Coin Slot Handler Service
Handles coin pulse detection via interrupt, fraud prevention, and coin slot power control.
Runs as a standalone systemd service.
Compatible with: Orange Pi (OrangePi.GPIO), Raspberry Pi (RPi.GPIO)
"""

import argparse
import json
import logging
import signal
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

# ─── GPIO Library Selection ─────────────────────────────────────────

GPIO = None
GPIO_LIB = None

# Try Orange Pi GPIO first
try:
    import OrangePi.GPIO as GPIO
    GPIO_LIB = "orangepi"
except ImportError:
    try:
        import OPi.GPIO as GPIO
        GPIO_LIB = "opi"
    except ImportError:
        try:
            import RPi.GPIO as GPIO
            GPIO_LIB = "rpi"
        except ImportError:
            GPIO = None
            GPIO_LIB = None

# ─── Logging Setup ──────────────────────────────────────────────────

LOG_DIR = Path("/opt/piso-wifi/logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "gpio.log"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("piso.gpio")


# ─── WebSocket Broadcast Stub ───────────────────────────────────────

class WebSocketBroadcaster:
    """
    WebSocket broadcaster for real-time pulse updates.
    In production, this connects to the main FastAPI WebSocket manager.
    """
    
    def __init__(self):
        self.clients: Set[Callable] = set()
        self._lock = threading.Lock()
    
    def register(self, callback: Callable):
        """Register a callback for pulse updates"""
        with self._lock:
            self.clients.add(callback)
    
    def unregister(self, callback: Callable):
        """Unregister a callback"""
        with self._lock:
            self.clients.discard(callback)
    
    def send_all(self, message: Dict):
        """Broadcast message to all registered clients"""
        with self._lock:
            dead_clients = set()
            for callback in self.clients:
                try:
                    callback(message)
                except Exception:
                    dead_clients.add(callback)
            
            # Clean up dead clients
            self.clients -= dead_clients
    
    def get_client_count(self) -> int:
        """Get number of connected clients"""
        return len(self.clients)


# ─── Coin Slot Controller ───────────────────────────────────────────

class CoinSlotController:
    """
    Manages coin slot GPIO operations:
    - Pulse detection with interrupt handler
    - Fraud prevention (bounce filtering, rate limiting)
    - Credit calculation from pulse count
    - Coin slot power relay control
    """
    
    # Pin configuration (BOARD mode)
    PULSE_INPUT_PIN = 3      # PA12 - Coin pulse input
    RELAY_OUTPUT_PIN = 11    # PA1 - Coin slot power relay
    
    # Timing configuration
    PULSE_TIMEOUT_SECONDS = 5       # Max gap between pulses
    BOUNCE_DEBOUNCE_MS = 100        # Bounce filtering
    FRAUD_THRESHOLD_PULSES_PER_MIN = 100  # Max pulses per minute
    
    def __init__(self, test_mode: bool = False):
        """
        Initialize coin slot controller.
        
        Args:
            test_mode: If True, run without actual GPIO (simulation)
        """
        self.test_mode = test_mode
        self.pulse_count = 0
        self.last_pulse_time: Optional[float] = None
        self.first_pulse_time: Optional[float] = None
        self.session_pulse_count = 0
        
        # Fraud detection
        self.pulse_history: List[float] = []  # Timestamps of recent pulses
        self.fraud_detected = False
        self.disabled_due_to_fraud = False
        
        # Control
        self.running = False
        self.coinslot_enabled = True
        
        # WebSocket
        self.ws = WebSocketBroadcaster()
        
        # Callbacks for integration
        self.on_credit_applied: Optional[Callable] = None
        self.on_fraud_detected: Optional[Callable] = None
        
        # Statistics
        self.total_pulses_today = 0
        self.last_reset_date = datetime.now().date()
        
        if not test_mode and GPIO is None:
            logger.warning("No GPIO library available, switching to test mode")
            self.test_mode = True
        
        if not self.test_mode:
            self._setup_gpio()
        else:
            logger.info("Running in TEST MODE (no GPIO)")
    
    # ─── GPIO Setup ─────────────────────────────────────────────────
    
    def _setup_gpio(self):
        """Initialize GPIO pins"""
        try:
            # Use BOARD pin numbering
            GPIO.setmode(GPIO.BOARD)
            GPIO.setwarnings(False)
            
            # Setup pulse input with pull-down resistor
            GPIO.setup(self.PULSE_INPUT_PIN, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)
            
            # Setup relay output
            GPIO.setup(self.RELAY_OUTPUT_PIN, GPIO.OUT)
            GPIO.output(self.RELAY_OUTPUT_PIN, GPIO.HIGH)  # Enable by default
            
            logger.info(f"GPIO initialized: pulse_pin={self.PULSE_INPUT_PIN}, relay_pin={self.RELAY_OUTPUT_PIN}")
            logger.info(f"GPIO library: {GPIO_LIB}")
            
        except Exception as e:
            logger.error(f"GPIO setup failed: {e}")
            self.test_mode = True
    
    def _cleanup_gpio(self):
        """Clean up GPIO resources"""
        if not self.test_mode:
            try:
                GPIO.cleanup()
                logger.info("GPIO cleaned up")
            except Exception as e:
                logger.error(f"GPIO cleanup error: {e}")
    
    # ─── Interrupt Handler ──────────────────────────────────────────
    
    def _pulse_callback(self, channel):
        """
        Called on GPIO rising edge (coin pulse detected).
        Handles debounce, fraud detection, and credit calculation.
        """
        now = time.time()
        
        # Debounce: ignore pulses too close together (< 100ms)
        if self.last_pulse_time and (now - self.last_pulse_time) < 0.1:
            logger.debug(f"Bounce filtered: {now - self.last_pulse_time:.3f}s since last pulse")
            return
        
        # Check for fraud: too many pulses per minute
        self._check_fraud(now)
        
        if self.disabled_due_to_fraud:
            logger.warning("Pulse ignored: fraud detected")
            return
        
        # Check pulse timeout: reset if gap too large
        if self.last_pulse_time and (now - self.last_pulse_time) > self.PULSE_TIMEOUT_SECONDS:
            logger.info(f"Pulse timeout reset: {now - self.last_pulse_time:.1f}s gap")
            self._reset_pulse_count()
            self.first_pulse_time = now
        
        # Record pulse
        self.pulse_count += 1
        self.session_pulse_count += 1
        self.last_pulse_time = now
        
        if self.first_pulse_time is None:
            self.first_pulse_time = now
        
        self.pulse_history.append(now)
        self.total_pulses_today += 1
        
        logger.info(f"Pulse detected: count={self.pulse_count}, session={self.session_pulse_count}")
        
        # Calculate credit
        credit = self.calculate_credit(self.pulse_count)
        
        # Broadcast update
        self._broadcast_pulse_update(credit)
        
        # If credit threshold reached, notify
        if credit:
            logger.info(f"Credit available: {credit['amount_php']} PHP = {credit['duration_minutes']} mins")
    
    def _check_fraud(self, now: float):
        """
        Check for fraudulent pulse patterns.
        
        Detects:
        - Too many pulses per minute (>100)
        - Unrealistic pulse frequency
        """
        # Clean old history (older than 1 minute)
        cutoff = now - 60
        self.pulse_history = [ts for ts in self.pulse_history if ts > cutoff]
        
        pulses_per_minute = len(self.pulse_history)
        
        if pulses_per_minute > self.FRAUD_THRESHOLD_PULSES_PER_MIN:
            self.fraud_detected = True
            self.disabled_due_to_fraud = True
            
            logger.critical(
                f"FRAUD DETECTED: {pulses_per_minute} pulses/min "
                f"(threshold: {self.FRAUD_THRESHOLD_PULSES_PER_MIN})"
            )
            
            # Disable coin slot
            self.set_coinslot_power(False)
            
            # Notify callback
            if self.on_fraud_detected:
                self.on_fraud_detected({
                    "pulses_per_minute": pulses_per_minute,
                    "threshold": self.FRAUD_THRESHOLD_PULSES_PER_MIN,
                    "timestamp": datetime.now().isoformat()
                })
    
    # ─── Credit Calculation ─────────────────────────────────────────
    
    def calculate_credit(self, pulses: int) -> Optional[Dict]:
        """
        Convert pulse count to credit based on coin rates.
        
        Args:
            pulses: Number of coin pulses
            
        Returns:
            dict with amount_php and duration_minutes, or None if no matching rate
        """
        # Predefined rates (pulses -> credit mapping)
        # These should match the coin_rates table in database
        rates = {
            1: {"amount_php": 1.00, "duration_minutes": 15, "label": "1 Piso = 15 mins"},
            5: {"amount_php": 5.00, "duration_minutes": 90, "label": "5 Pesos = 1.5 hours"},
            10: {"amount_php": 10.00, "duration_minutes": 180, "label": "10 Pesos = 3 hours"},
            20: {"amount_php": 20.00, "duration_minutes": 360, "label": "20 Pesos = 6 hours"},
        }
        
        return rates.get(pulses)
    
    def get_credit_for_pulses(self, pulses: int) -> Optional[Dict]:
        """Public method to get credit for pulse count"""
        return self.calculate_credit(pulses)
    
    # ─── Broadcasting ───────────────────────────────────────────────
    
    def _broadcast_pulse_update(self, credit: Optional[Dict] = None):
        """Broadcast pulse update to WebSocket clients"""
        message = {
            "type": "pulse_update",
            "pulse_count": self.pulse_count,
            "session_pulses": self.session_pulse_count,
            "timestamp": datetime.now().isoformat(),
            "credit": credit
        }
        
        self.ws.send_all(message)
    
    # ─── Coin Slot Power Control ────────────────────────────────────
    
    def set_coinslot_power(self, enabled: bool):
        """
        Enable or disable coin slot power relay.
        
        Args:
            enabled: True to enable (HIGH), False to disable (LOW)
        """
        self.coinslot_enabled = enabled
        
        if not self.test_mode:
            try:
                output = GPIO.HIGH if enabled else GPIO.LOW
                GPIO.output(self.RELAY_OUTPUT_PIN, output)
                logger.info(f"Coin slot power: {'ENABLED' if enabled else 'DISABLED'}")
            except Exception as e:
                logger.error(f"Failed to set coinslot power: {e}")
        else:
            logger.info(f"[TEST] Coin slot power: {'ENABLED' if enabled else 'DISABLED'}")
    
    def is_coinslot_enabled(self) -> bool:
        """Check if coin slot is currently enabled"""
        return self.coinslot_enabled
    
    # ─── Pulse Count Management ─────────────────────────────────────
    
    def get_pulse_count(self) -> int:
        """Get current pulse count"""
        return self.pulse_count
    
    def reset_pulse_count(self):
        """Public method to reset pulse count"""
        self._reset_pulse_count()
        self._broadcast_pulse_update()
        logger.info("Pulse count reset")
    
    def _reset_pulse_count(self):
        """Internal reset"""
        self.pulse_count = 0
        self.last_pulse_time = None
        self.first_pulse_time = None
    
    def get_session_pulses(self) -> int:
        """Get pulses in current session"""
        return self.session_pulse_count
    
    def reset_session_pulses(self):
        """Reset session pulse count"""
        self.session_pulse_count = 0
    
    # ─── Service Management ─────────────────────────────────────────
    
    def start(self):
        """Start the GPIO handler service"""
        self.running = True
        
        if not self.test_mode:
            # Setup interrupt handler
            try:
                GPIO.add_event_detect(
                    self.PULSE_INPUT_PIN,
                    GPIO.RISING,
                    callback=self._pulse_callback,
                    bouncetime=self.BOUNCE_DEBOUNCE_MS
                )
                logger.info("GPIO interrupt handler registered")
            except Exception as e:
                logger.error(f"Failed to setup interrupt: {e}")
                self.test_mode = True
        
        logger.info("Coin slot controller started")
        
        # Main loop
        try:
            while self.running:
                # Daily statistics reset
                self._check_daily_reset()
                
                # Check for pulse timeout (auto-reset after inactivity)
                self._check_pulse_timeout()
                
                time.sleep(0.5)
                
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
        finally:
            self.stop()
    
    def stop(self):
        """Stop the GPIO handler service"""
        self.running = False
        
        if not self.test_mode:
            try:
                GPIO.remove_event_detect(self.PULSE_INPUT_PIN)
            except Exception:
                pass
        
        self._cleanup_gpio()
        logger.info("Coin slot controller stopped")
    
    def _check_daily_reset(self):
        """Reset daily counters at midnight"""
        today = datetime.now().date()
        if today != self.last_reset_date:
            self.total_pulses_today = 0
            self.last_reset_date = today
            logger.info("Daily statistics reset")
    
    def _check_pulse_timeout(self):
        """Auto-reset pulse count after timeout period"""
        if self.pulse_count > 0 and self.last_pulse_time:
            elapsed = time.time() - self.last_pulse_time
            if elapsed > self.PULSE_TIMEOUT_SECONDS:
                logger.info(f"Auto-reset after pulse timeout: {elapsed:.1f}s")
                self._reset_pulse_count()
                self._broadcast_pulse_update()
    
    # ─── Status ─────────────────────────────────────────────────────
    
    def get_status(self) -> Dict:
        """Get current controller status"""
        return {
            "running": self.running,
            "test_mode": self.test_mode,
            "gpio_library": GPIO_LIB,
            "pulse_count": self.pulse_count,
            "session_pulses": self.session_pulse_count,
            "coinslot_enabled": self.coinslot_enabled,
            "fraud_detected": self.fraud_detected,
            "disabled_due_to_fraud": self.disabled_due_to_fraud,
            "total_pulses_today": self.total_pulses_today,
            "websocket_clients": self.ws.get_client_count(),
            "pulse_timeout_seconds": self.PULSE_TIMEOUT_SECONDS,
            "fraud_threshold": self.FRAUD_THRESHOLD_PULSES_PER_MIN
        }
    
    # ─── Simulation (for testing) ───────────────────────────────────
    
    def simulate_pulse(self, count: int = 1):
        """
        Simulate coin pulses (for testing without hardware).
        
        Args:
            count: Number of pulses to simulate
        """
        if not self.test_mode:
            logger.warning("Simulation only available in test mode")
            return
        
        for _ in range(count):
            self._pulse_callback(self.PULSE_INPUT_PIN)
            time.sleep(0.2)
        
        logger.info(f"Simulated {count} pulses")


# ─── Signal Handlers ────────────────────────────────────────────────

def setup_signal_handlers(controller: CoinSlotController):
    """Setup graceful shutdown handlers"""
    
    def signal_handler(signum, frame):
        logger.info(f"Received signal {signum}")
        controller.stop()
        sys.exit(0)
    
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGHUP, signal_handler)


# ─── Main Entry Point ───────────────────────────────────────────────

def main():
    """Main entry point for GPIO handler service"""
    parser = argparse.ArgumentParser(description="Piso Wi-Fi GPIO Coin Slot Handler")
    parser.add_argument("--test", action="store_true", help="Run in test mode without GPIO")
    parser.add_argument("--simulate", type=int, help="Simulate N pulses and exit")
    parser.add_argument("--status", action="store_true", help="Show status and exit")
    args = parser.parse_args()
    
    controller = CoinSlotController(test_mode=args.test)
    
    if args.status:
        print(json.dumps(controller.get_status(), indent=2))
        return
    
    if args.simulate:
        controller.simulate_pulse(args.simulate)
        time.sleep(1)
        print(f"Final pulse count: {controller.get_pulse_count()}")
        credit = controller.calculate_credit(controller.get_pulse_count())
        print(f"Credit: {json.dumps(credit, indent=2) if credit else 'None'}")
        return
    
    setup_signal_handlers(controller)
    controller.start()


if __name__ == "__main__":
    main()