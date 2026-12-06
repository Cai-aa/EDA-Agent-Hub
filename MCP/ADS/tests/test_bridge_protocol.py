from __future__ import annotations

import socketserver
import threading
import unittest

from ads_mcp.bridge_protocol import ProtocolError, read_message, request, send_message


class EchoHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        payload = read_message(self.request)
        send_message(
            self.request,
            {"id": payload["id"], "ok": True, "result": {"method": payload["method"], "params": payload["params"]}},
        )


class ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class BridgeProtocolTests(unittest.TestCase):
    def _serve(self, handler: type[socketserver.BaseRequestHandler]) -> tuple[str, int]:
        server = ThreadedServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def cleanup() -> None:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

        self.addCleanup(cleanup)
        return server.server_address

    def test_round_trip_includes_token(self) -> None:
        host, port = self._serve(EchoHandler)
        result = request(host, port, "ping", {"value": 1}, token="secret", timeout=2)
        self.assertEqual(result["method"], "ping")
        self.assertEqual(result["params"], {"value": 1, "token": "secret"})

    def test_mismatched_response_id_is_rejected(self) -> None:
        class BadHandler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                read_message(self.request)
                send_message(self.request, {"id": "wrong", "ok": True, "result": {}})

        host, port = self._serve(BadHandler)
        with self.assertRaisesRegex(ProtocolError, "mismatched"):
            request(host, port, "ping", timeout=2)


if __name__ == "__main__":
    unittest.main()

