"""Test-only stand-in for GET /acxm/opportunities/export. Usage: python3 stand_in_feed.py rows.json [port]."""

import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Feed(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlparse(self.path)
        if not self.headers.get("X-API-Key"):
            return self.send_error(401)
        if not url.path.endswith("/opportunities/export"):
            return self.send_error(404)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        rows = sorted(json.loads(Path(sys.argv[1]).read_text()), key=lambda row: (_at(row["updated_at"]), row["id"]))
        if after := query.get("updated_after"):
            rows = [row for row in rows if _at(row["updated_at"]) > _at(after)]
        start, limit = int(query.get("cursor", 0)), int(query.get("limit", 100))
        end = start + limit
        body = json.dumps({"results": rows[start:end], "next_cursor": str(end) if end < len(rows) else None}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[2]) if len(sys.argv) > 2 else 8765), Feed).serve_forever()
