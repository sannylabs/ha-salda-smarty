"""Minimal Modbus TCP client (stdlib only), enough to talk to a Salda MB-Gateway."""
import socket
import struct
import threading


class ModbusError(Exception):
    """The gateway did not answer, or the device rejected the request."""


class ModbusClient:
    def __init__(self, host, port=502, unit=1, timeout=2.0):
        self.host, self.port, self.unit, self.timeout = host, port, unit, timeout
        self._sock = None
        self._tid = 0
        self._lock = threading.Lock()

    def close(self):
        with self._lock:
            self._drop()

    def _drop(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None

    def _recv(self, n):
        buf = b''
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError('gateway closed the connection')
            buf += chunk
        return buf

    def _exchange(self, pdu):
        if self._sock is None:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._tid = (self._tid + 1) & 0xFFFF
        self._sock.sendall(struct.pack('>HHHB', self._tid, 0, len(pdu) + 1, self.unit) + pdu)
        while True:
            tid, _, length, _ = struct.unpack('>HHHB', self._recv(7))
            body = self._recv(length - 1)
            if tid == self._tid:
                return body
            # A late reply to an earlier request that timed out: skip it.

    def request(self, pdu):
        """Send one PDU and return the response PDU. Reconnects and retries once."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    body = self._exchange(pdu)
                    break
                except (OSError, ConnectionError) as e:
                    self._drop()
                    if attempt == 2:
                        raise ModbusError(f'gateway not responding ({e})') from e
            if len(body) < 2:
                # Every valid reply has at least a function code and one more byte. Start the
                # next request on a fresh connection in case the stream is out of step.
                self._drop()
                raise ModbusError(f'malformed reply to function {pdu[0]}: {body.hex() or "empty"}')
        if body[0] & 0x80:
            raise ModbusError(f'device rejected function {pdu[0]} (exception code {body[1]})')
        return body

    def _read(self, fc, addr, count):
        body = self.request(struct.pack('>BHH', fc, addr, count))
        return body[2:2 + body[1]]

    def _read_words(self, fc, addr, count):
        data = self._read(fc, addr, count)
        if len(data) != count * 2:
            raise ModbusError(f'short reply: wanted {count} registers from {addr}')
        return list(struct.unpack(f'>{count}h', data))

    def _read_bits(self, fc, addr, count):
        data = self._read(fc, addr, count)
        if len(data) * 8 < count:
            raise ModbusError(f'short reply: wanted {count} bits from {addr}')
        return [(data[i // 8] >> (i % 8)) & 1 for i in range(count)]

    def read_holding(self, addr, count):
        return self._read_words(3, addr, count)

    def read_input(self, addr, count):
        return self._read_words(4, addr, count)

    def read_coils(self, addr, count):
        return self._read_bits(1, addr, count)

    def read_discrete(self, addr, count):
        return self._read_bits(2, addr, count)

    def write_register(self, addr, value):
        self.request(struct.pack('>BHh', 6, addr, value))

    def write_coil(self, addr, on):
        self.request(struct.pack('>BHH', 5, addr, 0xFF00 if on else 0x0000))
