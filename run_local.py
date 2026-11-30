"""
Local preview of Mandi Mitra (no AWS needed).
Run:  python run_local.py   then open http://localhost:8000
Alerts are stored in memory and "emails" are printed in this terminal.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

os.environ.setdefault("DATA_GOV_API_KEY", "579b464db66ec23bdd000001cdd3946e44ce4aad7209ff7b23ac571b")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
import app  # noqa: E402


class FakeTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[Item["alert_id"]] = Item

    def scan(self, **kwargs):
        return {"Items": list(self.items.values())}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        self.items[Key["alert_id"]]["last_alert_date"] = ExpressionAttributeValues[":d"]


class FakeSNS:
    def subscribe(self, **kwargs):
        print(f"\n[SNS] Would send confirmation email to {kwargs['Endpoint']}")
        return {"SubscriptionArn": "local"}

    def publish(self, **kwargs):
        print("\n[SNS] ALERT EMAIL\nSubject:", kwargs["Subject"], "\n" + kwargs["Message"])


app._clients["dynamodb"] = FakeTable()
app._clients["sns"] = FakeSNS()


class Handler(BaseHTTPRequestHandler):
    def _run(self, method):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else None
        event = {"requestContext": {"http": {"method": method}}, "rawPath": url.path,
                 "queryStringParameters": qs, "body": body}
        resp = app.handler(event)
        data = resp["body"].encode("utf-8")
        self.send_response(resp["statusCode"])
        for k, v in resp["headers"].items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._run("GET")

    def do_POST(self):
        self._run("POST")


if __name__ == "__main__":
    print("Mandi Mitra running at http://localhost:8000  (Ctrl+C to stop)")
    HTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
