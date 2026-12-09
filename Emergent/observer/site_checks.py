"""End-to-end checks of the public site API using isolated databases."""

import base64
import csv
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from public_history import CASH_COMMENT_FORMAT, FIELDS
from profit_curve import profit_curve_thumbnail
from site_server import PREFIX, create_app


ORIGIN = "http://testserver"


def bundle(login="123", action="initial", day="2026-12-01", ticket="10", platform="MT4", mt5_records=None):
    source = StringIO(newline="")
    writer = csv.writer(source, delimiter=";")
    writer.writerow((CASH_COMMENT_FORMAT, platform, "Example-Live", login, "USD", "real", action,
                     day + " 21:00", day + " 21:00", "1100", "1100", "0", "0", "0", "",
                     "", "", "", "", ""))
    fields = FIELDS + ("comment",)
    writer.writerow(fields)
    records = [
        dict(kind="cash", ticket="1", closed="2026-12-01 08:00", cash_kind="unknown", amount="1000"),
        dict(kind="cash", ticket="2", closed="2026-12-01 09:00", cash_kind="unknown", amount="-20", comment="payout"),
        dict(kind="trade", ticket=ticket, symbol="XAUUSD", side="buy", opened=day + " 11:00",
             closed=day + " 12:00", lots="1", entry="4000", exit="4001.2", profit="120"),
    ]
    for record in mt5_records if mt5_records is not None else records:
        writer.writerow([record.get(key, "") for key in fields])
    return source.getvalue().encode()


class SiteChecks(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.app = create_app(self.directory, ORIGIN)
        self.client = self.enterContext(TestClient(self.app, headers={"Origin": ORIGIN}))

    def register(self, client, email):
        phone = {"one@example.com": "13800000001", "two@example.com": "13800000002",
                 "mt5@example.com": "13800000003"}[email]
        return client.post(PREFIX + "/session?register=true",
                           json={"phone": phone, "nickname": "测试昵称", "email": email,
                                 "password": "private-test-password-123"})

    def upload(self, code, content):
        return self.client.post(PREFIX + "/ingest", content=content, headers={"Authorization": "Bearer " + code})

    def wait_for(self, endpoint, ready):
        stop = monotonic() + 8
        while monotonic() < stop:
            response = self.client.get(PREFIX + endpoint)
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            if ready(data):
                return data
            sleep(0.025)
        self.fail(f"Timed out waiting for {endpoint}")

    def test_probe_release_and_uploader_contact_visibility(self):
        latest = self.client.get(PREFIX + "/probe/versions").json()
        for platform in ("mt4", "mt5"):
            self.assertEqual(latest[platform], {"version": "1.10", "available": True})
            self.assertEqual(self.client.get(PREFIX + f"/probe/{platform}/version").text, "110")
            probe = self.client.get(PREFIX + f"/probe/{platform}")
            self.assertEqual(probe.status_code, 200)
            self.assertGreater(len(probe.content), 1024)
        self.assertEqual(self.client.get(PREFIX + "/probe/invalid/version").status_code, 404)
        self.assertEqual(self.register(self.client, "one@example.com").status_code, 200)
        code = self.client.post(PREFIX + "/pairing").json()["code"]
        self.assertEqual(self.upload(code, bundle()).status_code, 200)
        own = self.wait_for("/accounts/1/report", lambda item: (item["calculation"] or {}).get("state") == "done")
        self.assertEqual(own["uploader"]["contacts"]["email"], "one@example.com")
        account = self.client.get(PREFIX + "/accounts").json()[0]
        self.assertEqual(account["statistics"]["trade_days"], 1)
        self.assertEqual(account["statistics"]["balance"], 1100)
        self.assertIn("max_loss", account["statistics"])

        publication = PREFIX + "/accounts/1/visibility"
        shared = self.client.put(publication, json={"public": True, "label": "测试策略"}).json()
        guest = TestClient(self.app)
        url = PREFIX + f"/public/accounts/{shared['id']}/report"
        self.assertEqual(guest.get(url).json()["uploader"], {"nickname": "测试昵称", "contacts": {}})
        self.assertEqual(self.client.put(publication, json={"public": True, "label": "测试策略",
                                                            "contact_fields": ["email"]}).status_code, 200)
        self.assertEqual(guest.get(url).json()["uploader"]["contacts"], {"email": "one@example.com"})
        listing = guest.get(PREFIX + "/public/accounts").json()[0]
        self.assertNotIn("uploader", listing)
        self.assertIn("max_loss", listing["statistics"])
        self.assertEqual(self.client.put(publication, json={"public": True, "label": "测试策略",
                                                            "contact_fields": []}).status_code, 200)
        self.assertEqual(guest.get(url).json()["uploader"]["contacts"], {})

    def test_import_reports_and_review_are_independent_and_owned(self):
        self.assertEqual(self.client.get(PREFIX + "/accounts").status_code, 401)
        self.assertEqual(self.register(self.client, "one@example.com").status_code, 200)
        code = self.client.post(PREFIX + "/pairing").json()["code"]
        self.assertEqual(self.upload(code, bundle(action="update")).status_code, 422)
        with patch("site_server.evaluate") as gpt:
            first = self.upload(code, bundle())
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(self.upload(code, bundle()).json()["imported"]["trades"], 0)
            self.assertEqual(self.upload(code, bundle(login="456")).status_code, 422)
            self.assertEqual(self.upload(code, bundle(action="update", day="2026-12-02", ticket="20")).status_code, 200)
            data = self.wait_for("/accounts/1/report", lambda row: (row["calculation"] or {}).get("state") == "done")
            s = data["report"]["summary"]
            self.assertEqual((s["count"], s["deposit"], s["withdrawal"], s["unresolved"]), (2, 1000, 20, 0))
            self.assertFalse(data["visibility"]["public"])
            guest = TestClient(self.app, headers={"Origin": ORIGIN})
            self.assertEqual(guest.get(PREFIX + "/public/accounts").json(), [])
            publish = PREFIX + "/accounts/1/visibility"
            self.assertEqual(guest.put(publish, json={"public": True, "label": "Test strategy"}).status_code, 401)
            shared = self.client.put(publish, json={"public": True, "label": "Test strategy"})
            self.assertEqual(shared.status_code, 200, shared.text)
            shared_id = shared.json()["id"]
            listing = guest.get(PREFIX + "/public/accounts").json()
            self.assertEqual([row["id"] for row in listing], [shared_id])
            self.assertNotIn("login", listing[0])
            detail = guest.get(PREFIX + f"/public/accounts/{shared_id}/report?period=week")
            self.assertEqual(detail.status_code, 200)
            self.assertNotIn("terminal_funding", detail.json()["report"])
            self.assertEqual(guest.get(PREFIX + "/public/strategies").json(), [])
            self.assertEqual(self.client.put(publish, json={"public": False}).status_code, 200)
            self.assertEqual(guest.get(PREFIX + f"/public/accounts/{shared_id}/report").status_code, 404)
            self.assertEqual(guest.get(PREFIX + "/public/accounts").json(), [])
            self.assertEqual(len(self.client.get(PREFIX + "/accounts").json()), 1)
            self.assertEqual(self.client.get(PREFIX + "/accounts/1/evaluation").json()["state"], None)
            gpt.assert_not_called()
            with patch("site_server.settings", return_value=("test-only", "fake-model")):
                gpt.return_value = {"score": 70}
                response = self.client.post(PREFIX + "/accounts/1/evaluation")
                self.assertEqual(response.status_code, 200, response.text)
                self.wait_for("/accounts/1/evaluation", lambda row: row.get("state") == "done")
                self.assertEqual(self.client.post(PREFIX + "/accounts/1/evaluation").json(), {"state": "done"})
                gpt.assert_called_once()
                self.assertNotIn("123", str(gpt.call_args.args[0].keys()))
            other = TestClient(self.app, headers={"Origin": ORIGIN})
            self.assertEqual(self.register(other, "two@example.com").status_code, 200)
            self.assertEqual(other.get(PREFIX + "/accounts/1/report").status_code, 404)
            self.assertEqual(other.get(PREFIX + "/accounts").json(), [])
            rejected = self.client.post(PREFIX + "/pairing", headers={"Origin": "https://other.example"})
            self.assertEqual(rejected.status_code, 403)
            self.assertIn(self.client.delete(PREFIX + "/accounts/1").status_code, (404, 405))
            self.assertEqual(self.client.get(PREFIX + "/accounts/1/report").status_code, 200)

    def test_mt5_terminal_balance_and_fees_are_distinct(self):
        self.assertEqual(self.register(self.client, "mt5@example.com").status_code, 200)
        code = self.client.post(PREFIX + "/pairing").json()["code"]
        record = dict(kind="deal", position="0", lots="0", entry="0", deal_entry="0", reason="0", magic="0",
                      cash_kind="unknown", closed="2026-12-01 08:00")
        records = [
            dict(record, ticket="1", deal_type="2", profit="1000"),
            dict(record, ticket="2", deal_type="2", profit="-20", comment="payout"),
            dict(record, ticket="3", deal_type="8", profit="-7"),
            dict(record, ticket="4", deal_type="3", profit="75"),
        ]
        response = self.upload(code, bundle(platform="MT5", mt5_records=records))
        self.assertEqual(response.status_code, 200, response.text)
        data = self.wait_for("/accounts/1/report", lambda row: (row["calculation"] or {}).get("state") == "done")
        s = data["report"]["summary"]
        self.assertEqual((s["deposit"], s["withdrawal"], s["separate_fees"], s["unresolved"]), (1000, 20, -7, 0))

    def test_phone_registration_auto_login_avatar_and_public_permissions(self):
        anonymous = self.client
        catalog_path = Path(self.directory) / "public-catalog.json"
        public = {"id": "public-1", "label": "公开策略"}
        catalog_path.write_text(json.dumps([{"account": public, "reports": {"day": {"account": public, "summary": {}}},
                                            "review": {"score": 60, "thesis": "公开分析"}, "ea_strategy": True}]), encoding="utf-8")
        self.assertEqual(anonymous.get(PREFIX + "/public/accounts").json(), [public])
        self.assertEqual(anonymous.get(PREFIX + "/public/strategies").json(), [{**public, "thesis": "公开分析"}])
        self.assertEqual(anonymous.get(PREFIX + "/public/accounts/public-1/report").json()["review"]["score"], 60)
        self.assertEqual(anonymous.post(PREFIX + "/pairing").status_code, 401)
        self.assertEqual(anonymous.get(PREFIX + "/avatar").status_code, 401)
        form = {"phone": "13900000001", "password": "private-test-password-123"}
        self.assertEqual(anonymous.post(PREFIX + "/session?register=true", json=form).status_code, 400)
        form["nickname"] = "观摩测试"
        first = anonymous.post(PREFIX + "/session?register=true", json=form)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), {"id": 1, "nickname": "观摩测试", "avatar": None})
        self.assertEqual(anonymous.get(PREFIX + "/session").json(), first.json())
        self.assertEqual(anonymous.post(PREFIX + "/pairing").status_code, 200)
        self.assertIn(anonymous.post(PREFIX + "/public/accounts/public-1/report").status_code, (404, 405))
        self.assertIn(anonymous.delete(PREFIX + "/public/accounts/public-1/report").status_code, (404, 405))
        self.assertEqual(anonymous.put(PREFIX + "/avatar", content=b"<svg></svg>").status_code, 422)
        image = base64.b64decode(profit_curve_thumbnail([("a", 0), ("b", 5)]))
        avatar = anonymous.put(PREFIX + "/avatar", content=image)
        self.assertEqual(avatar.status_code, 200)
        self.assertEqual(anonymous.get(avatar.json()["avatar"]).content, image)
        self.assertEqual(anonymous.get(PREFIX + "/session").json()["avatar"], avatar.json()["avatar"])
        self.assertEqual(anonymous.delete(PREFIX + "/session").status_code, 200)
        self.assertEqual(anonymous.get(avatar.json()["avatar"]).status_code, 401)
        self.assertEqual(anonymous.post(PREFIX + "/session", json={**form, "phone": "+8613900000001"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
