"""Real thermal printing via python-escpos. Connection details (USB vendor/
product ID, serial device, or network host) come from data/config.json.
Connection failures are caught, never raised, so a missing/unplugged printer
doesn't take the whole app down — the web UI just reports it as disconnected.

USB and serial are opened up front (python-escpos's constructors don't touch
the hardware), and status() keeps retrying, so the reported state is real and a
printer switched on after boot gets picked up. Network printers are still only
opened by the first print: they tend to drop idle connections, and an
unreachable host would stall startup until the socket timeout."""
import threading
import time

from PIL import Image

from .base import PrinterDriver

RETRY_INTERVAL_SEC = 5  # min gap between reconnect attempts made by status()
DEFAULT_IN_EP = 0x82  # python-escpos's own defaults
DEFAULT_OUT_EP = 0x01
USB_CLASS_PRINTER = 7


def _parse_id(value) -> int:
    return int(str(value or "0"), 16)


def _detect_endpoints(device) -> tuple[int | None, int | None]:
    """(in, out) bulk endpoint addresses from the USB descriptors, preferring
    a printer-class interface. Either is None if the device doesn't have one."""
    import usb.util

    interfaces = sorted(device[0], key=lambda i: i.bInterfaceClass != USB_CLASS_PRINTER)
    for interface in interfaces:
        in_ep = out_ep = None
        for ep in interface:
            if usb.util.endpoint_type(ep.bmAttributes) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                in_ep = in_ep or ep.bEndpointAddress
            else:
                out_ep = out_ep or ep.bEndpointAddress
        if out_ep is not None:
            return in_ep, out_ep
    return None, None


class EscposPrinterDriver(PrinterDriver):
    def __init__(self, printer_config: dict):
        self.config = printer_config
        self._printer = None
        self._error: str | None = None
        self._last_attempt = 0.0
        self._closed = False
        # FastAPI runs status and print requests on separate threads
        self._lock = threading.RLock()
        self._connect()

    def _usb_ids(self) -> tuple[int, int]:
        vendor_id = _parse_id(self.config.get("usb_vendor_id"))
        product_id = _parse_id(self.config.get("usb_product_id"))
        if not vendor_id or not product_id:
            # python-escpos drops zero IDs from its search and would then
            # claim whatever USB device comes first
            raise ValueError("USB vendor/product ID not set (find them with lsusb)")
        return vendor_id, product_id

    def _open_usb(self):
        import usb.core
        from escpos.printer import Usb

        vendor_id, product_id = self._usb_ids()
        in_ep = _parse_id(self.config.get("usb_in_ep"))
        out_ep = _parse_id(self.config.get("usb_out_ep"))
        if not in_ep or not out_ep:
            device = usb.core.find(idVendor=vendor_id, idProduct=product_id)
            if device is None:
                raise ValueError(f"USB device {vendor_id:04x}:{product_id:04x} not found")
            found_in, found_out = _detect_endpoints(device)
            in_ep = in_ep or found_in or DEFAULT_IN_EP
            out_ep = out_ep or found_out or DEFAULT_OUT_EP
        printer = Usb(vendor_id, product_id, in_ep=in_ep, out_ep=out_ep)
        printer.open()
        print(f"  [escpos printer] USB open, endpoints in={in_ep:#04x} out={out_ep:#04x}")
        return printer

    def _connect(self) -> None:
        if self._closed:
            # A late status()/print on a replaced driver must not re-claim the
            # USB interface its successor needs
            self._error = "driver closed"
            return
        self._last_attempt = time.monotonic()
        previous_error = self._error
        connection = self.config.get("connection", "usb")
        try:
            if connection == "usb":
                self._printer = self._open_usb()
            elif connection == "serial":
                from escpos.printer import Serial

                printer = Serial(
                    devfile=self.config.get("serial_device", "/dev/serial0"),
                    baudrate=int(self.config.get("serial_baudrate", 19200)),
                )
                printer.open()
                self._printer = printer
            elif connection == "network":
                from escpos.printer import Network

                self._printer = Network(
                    host=self.config.get("network_host", ""),
                    port=int(self.config.get("network_port", 9100)),
                )
            else:
                raise ValueError(f"Unknown escpos connection type: {connection}")
            self._error = None
        except Exception as e:
            self._printer = None
            self._error = str(e)
            if self._error != previous_error:  # status() retries; don't spam the log
                print(f"  [escpos printer] connection failed: {e}")

    def _refresh(self) -> None:
        """Brings the connection state up to date for status()."""
        connection = self.config.get("connection", "usb")
        if connection == "usb" and self._printer is not None:
            import usb.core

            vendor_id, product_id = self._usb_ids()
            if usb.core.find(idVendor=vendor_id, idProduct=product_id) is None:
                self._disconnect()
                self._error = "USB printer unplugged or switched off"
        if self._printer is None and time.monotonic() - self._last_attempt >= RETRY_INTERVAL_SEC:
            self._connect()

    def print_image(self, image: Image.Image) -> dict:
        with self._lock:
            if self._printer is None:
                self._connect()
            if self._printer is None:
                return {"ok": False, "detail": f"printer not connected: {self._error}"}
            try:
                self._printer.image(image, impl="bitImageRaster")
                self._printer.cut()
                return {"ok": True, "detail": "sent to printer"}
            except Exception as e:
                self._error = str(e)
                self._disconnect()
                return {"ok": False, "detail": f"print failed: {e}"}

    def status(self) -> dict:
        # Skip the refresh while a print holds the lock rather than wait for it
        if self._lock.acquire(blocking=False):
            try:
                self._refresh()
            except Exception as e:
                self._error = str(e)
            finally:
                self._lock.release()
        connected = self._printer is not None
        return {
            "driver": "escpos",
            "connected": connected,
            "detail": f"connected via {self.config.get('connection')}" if connected else self._error,
        }

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._disconnect()

    def _disconnect(self) -> None:
        if self._printer is not None:
            try:
                self._printer.close()
            except Exception as e:
                print(f"  [escpos printer] error closing connection: {e}")
            self._printer = None
