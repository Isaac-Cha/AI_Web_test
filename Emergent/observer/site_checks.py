"""End-to-end checks of the public site API using isolated databases."""

import base64
import csv
from io import BytesIO, StringIO
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi.testclient import TestClient

from public_history import CASH_COMMENT_FORMAT, FIELDS
from profit_curve import profit_curve_thumbnail
from site_evaluation import ARK_RESPONSES, EvaluationProviderError, OPENAI_RESPONSES, SEED_MODEL, evaluate, evidence, settings
from site_server import PREFIX, create_app


ORIGIN = "http://testserver"


def bundle(login="123", action="initial", day="2026-12-01", ticket="10", platform="MT4", mt5_records=None,
           server="Example-Live", mode="real"):
    source = StringIO(newline="")
    writer = csv.writer(source, delimiter=";")
    writer.writerow((CASH_COMMENT_FORMAT, platform, server, login, "USD", mode, action,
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

    def remember(self, key, content):
        return self.client.post(PREFIX + "/ingest", content=content,
                                headers={"Authorization":"Bearer "+key,"X-Observer-Remember":"1"})

    def test_switch_reinstall_and_revoke(self):
        self.assertEqual(self.register(self.client,"one@example.com").status_code,200)
        def bind(login):
            code = self.client.post(PREFIX+"/pairing").json()["code"]
            response = self.remember(code, bundle(login=login))
            self.assertEqual(response.status_code,200,response.text)
            key = response.json()["device_token"]
            self.assertEqual(len(key),32)
            self.assertNotEqual(code,key)
            return code,key
        code_a, a = bind("123")
        _, b = bind("456")
        new = bundle(action="update",day="2026-12-02",ticket="11")
        self.assertEqual(self.upload(b,new).status_code,422)
        self.assertEqual(self.upload(a,new).status_code,200)
        self.assertEqual(self.remember(code_a,new).status_code,401)
        self.assertEqual(self.upload(a,new).json()["imported"]["trades"],0)
        self.assertEqual(self.upload(b,bundle(login="456", action="update",day="2026-12-03",ticket="12")).status_code,200)
        first = PREFIX+"/accounts/1"
        self.assertEqual(self.client.get(first+"/report").json()["sync"]["device_count"],1)
        other = self.client.post(first+"/pairing").json()["code"]
        self.assertEqual(self.remember(other,bundle(login="456")).status_code,422)
        resumed = self.remember(other,bundle(day="2026-12-03",ticket="11"))
        self.assertEqual(resumed.status_code,200,resumed.text)
        self.assertEqual(len(self.client.get(PREFIX+"/accounts").json()),2)
        self.assertEqual(self.client.post(first+"/revoke").json()["revoked"],2)
        self.assertEqual(self.upload(a,new).status_code,401)
        self.assertEqual(self.upload(resumed.json()["device_token"],new).status_code,401)
        self.assertEqual(self.client.get(first+"/report").json()["sync"]["device_count"],0)
        self.assertEqual(self.upload(b,bundle(login="456",action="update",day="2026-12-04",ticket="14")).status_code,200)
        self.assertEqual(self.client.post(PREFIX+"/accounts/88/pairing").status_code,404)
        expired = self.client.post(first+"/pairing").json()["code"]
        with closing(sqlite3.connect(Path(self.directory)/"website.sqlite3")) as db,db:
            db.execute("UPDATE devices SET expires=0")
        self.assertEqual(self.remember(expired,bundle(day="2026-12-04")).status_code,422)
        self.assertEqual(self.upload(b,bundle(login="456",action="update",day="2026-12-05",ticket="15")).status_code,200)

    def test_managed_migration_and_later_increment(self):
        from site_server import tenant
        from site_managed import seed_admin
        from site_public import public_entry
        from storage import upsert_account
        from public_history import import_public_history
        from report_jobs import calculate, claim
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = root / "public-catalog.json"
            with closing(tenant(root,0)) as db:
                account = upsert_account(db,dict(platform="MT4",server="Example-Live",login="89123765",
                                                 currency="USD",account_type="实盘",label="原有展示"))
                first = bundle(login="89123765")
                import_public_history(db,account,first)
                calculate(claim(db),db,lambda:tenant(root,0))
                reports = {p:json.loads(body) for p,body in db.execute("select period,body from report_cache")}
                item = public_entry(dict(id="public-1",label="原有展示",platform="MT4",currency="USD",account_type="实盘"),
                                    reports,dict(score=60,updated="2026-12-01"),strategy=True)
                catalog.write_text(json.dumps([item]),encoding="utf8")
                seed_admin(db,catalog)
            admin = PREFIX+"/admin/accounts/public-1"
            public = PREFIX+"/public/accounts/public-1/report"
            headers = {"Origin":ORIGIN,"x-admin-token":"test-admin-identity"}
            with TestClient(create_app(root,ORIGIN,admin_token=headers["x-admin-token"])) as client:
                self.assertEqual(client.post(admin+"/pairing").status_code,401)
                self.assertEqual(client.get(admin+"/report",headers=headers).json()["account"]["login"],"89123765")
                self.assertNotIn("89123765",client.get(public).text)
                self.assertNotIn("login",client.get(PREFIX+"/public/accounts").text)
                self.assertEqual(client.post(PREFIX+"/admin/accounts/customer-1-1/pairing",headers=headers).status_code,404)
                code = client.post(admin+"/pairing",headers=headers).json()["code"]
                def upload(key,body):
                    return client.post(PREFIX+"/ingest",content=body,
                                       headers={"Authorization":"Bearer "+key,"X-Observer-Remember":"1"})
                self.assertEqual(upload(code,bundle(login="123")).status_code,422)
                key = upload(code,first).json()["device_token"]
                update = bundle(login="89123765",action="update",day="2026-12-02",ticket="12")
                self.assertEqual(upload(key,update).status_code,200)
                for _ in range(120):
                    detail = client.get(admin+"/report",headers=headers).json()
                    if detail["sync"]["last_published"]:
                        break
                    sleep(.05)
                self.assertTrue(detail["sync"]["last_published"],detail["calculation"])
                self.assertEqual(len(client.get(PREFIX+"/public/accounts").json()),1)
                self.assertEqual(client.get(PREFIX+"/public/strategies").json()[0]["id"],"public-1")
                for period in reports:
                    result = client.get(public+"?period="+period)
                    self.assertNotIn("89123765",result.text)
                    self.assertNotIn("Example-Live",result.text)
                    self.assertEqual(result.json()["report"]["summary"]["count"],2)
                    self.assertEqual(result.json()["review"]["score"],60)
                self.assertEqual(client.post(admin+"/revoke",headers=headers).json()["revoked"],1)
                self.assertEqual(upload(key,update).status_code,401)
            with TestClient(create_app(root,ORIGIN,admin_token="test-admin-identity")) as reloaded:
                self.assertEqual(reloaded.get(public).json()["report"]["summary"]["count"],2)

    def test_seed_evaluation_uses_its_own_endpoint_and_credential(self):
        model_result = dict(scores={"profitability": 30, "tail_risk": 21, "execution": 14}, thesis="观察结果",
                            strengths="优势", weaknesses="限制", conclusion="结论", coverage="报价缺失", references=["count"])
        answer = {"status": "completed", "output": [{"content": [{"type": "output_text", "text": json.dumps(model_result)}]}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "openai-test", "OBSERVER_OPENAI_MODEL": "gpt-test"}, clear=True):
            self.assertEqual(settings(), ("openai-test", "gpt-test", OPENAI_RESPONSES))
            os.environ["OBSERVER_SEED_API_KEY"] = "seed-fixture"
            self.assertEqual(settings(), ("seed-fixture", SEED_MODEL, ARK_RESPONSES))
            with patch("site_evaluation.urlopen", return_value=BytesIO(json.dumps(answer).encode())) as send:
                review = evaluate({"count": 1, "profit": 7}, *settings())
                request = send.call_args.args[0]
                self.assertEqual(request.full_url, ARK_RESPONSES)
                self.assertEqual(request.get_header("Authorization"), "Bearer seed-fixture")
                body = json.loads(request.data)
                self.assertEqual(body["model"], SEED_MODEL)
                self.assertEqual(body["thinking"], {"type": "disabled"})
                self.assertFalse(body["store"])
                self.assertTrue(body["text"]["format"]["strict"])
                references = body["text"]["format"]["schema"]["properties"]["references"]
                self.assertEqual(references["items"], {"type": "string", "enum": ["count", "profit"]})
                self.assertEqual(review["score"], 65)
                self.assertTrue(review["coverage"].startswith("最大浮亏缺失。"))
                model_result["references"] = ["profit.amount"]
                answer["output"][0]["content"][0]["text"] = json.dumps(model_result)
                send.return_value = BytesIO(json.dumps(answer).encode())
                with self.assertRaisesRegex(ValueError, "模型评估引用了未知证据"):
                    evaluate({"count": 1, "profit": 7}, *settings())
            error = HTTPError(ARK_RESPONSES, 403, "provider error", {},
                              BytesIO(b'{"error":{"code":"ModelNotOpen","message":"hidden-request-evidence"}}'))
            with patch("site_evaluation.urlopen", side_effect=error):
                with self.assertRaisesRegex(EvaluationProviderError, r"^HTTP 403 ModelNotOpen$"):
                    evaluate({"count": 1}, *settings())

    def test_realized_risk_evidence_excludes_funding_and_does_not_need_quotes(self):
        report = {
            "summary": {"count": 5, "initial": 1000, "position_streak": {"count": 2, "amount": 80, "worst": 80}},
            "profit_curve": [("start", 0), ("day1", 100), ("day2", 50), ("day3", 20)],
            "periods": [
                {"date": "day1", "profit": 100, "deposit": 4000},
                {"date": "day2", "profit": -50, "withdrawal": 5000},
                {"date": "day3", "profit": -30},
            ],
        }
        data = evidence(report)
        self.assertEqual(data["realized_drawdown"]["amount"], 80)
        self.assertAlmostEqual(data["realized_drawdown"]["percent"], 80 / 1100)
        self.assertEqual(data["max_daily_realized_loss"], {"date": "day2", "amount": 50})
        self.assertEqual(data["position_streak"]["count"], 2)
        self.assertEqual(data["quote_coverage"]["priced_days"], 0)
        self.assertNotIn("largest_observed_floating_loss", data)

    def test_probe_release_and_uploader_contact_visibility(self):
        latest = self.client.get(PREFIX + "/probe/versions").json()
        for platform in ("mt4", "mt5"):
            self.assertEqual(latest[platform], {"version": "1.13", "available": True})
            self.assertEqual(self.client.get(PREFIX + f"/probe/{platform}/version").text, "113")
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

    def test_admin_observer_management_and_contact_scope(self):
        app = create_app(self.directory, ORIGIN, admin_token="isolated-admin-test")
        admin_headers = {"Origin": ORIGIN, "x-admin-token": "isolated-admin-test"}
        base = PREFIX + "/admin/accounts"
        catalog = Path(self.directory) / "public-catalog.json"
        account = {"id": "public-1", "label": "原始策略名", "platform": "MT4"}
        catalog.write_text(json.dumps([{"account": account, "review": {"thesis": "示例"}, "ea_strategy": True,
                                       "reports": {key: {"account": account} for key in ("day", "week", "month", "quarter", "year")}}]),
                           encoding="utf-8")
        with TestClient(app, headers={"Origin": ORIGIN}) as client:
            self.assertEqual(client.get(base).status_code, 401)
            self.assertEqual(self.register(client, "one@example.com").status_code, 200)
            self.assertEqual(client.get(base).status_code, 401)
            code = client.post(PREFIX + "/pairing").json()["code"]
            self.assertEqual(client.post(PREFIX + "/ingest", content=bundle(), headers={"Authorization": "Bearer " + code}).status_code, 200)
            member_account = PREFIX + "/accounts/1"
            deadline = monotonic() + 8
            while monotonic() < deadline:
                detail = client.get(member_account + "/report").json()
                if (detail["calculation"] or {}).get("state") == "done":
                    break
                sleep(.025)
            else:
                self.fail("Customer report was not calculated")
            items = client.get(base, headers=admin_headers).json()
            self.assertEqual([(row["id"], row["kind"]) for row in items],
                             [("public-1", "curated"), ("customer-1-1", "customer")])
            self.assertEqual(items[1]["uploader"], {"nickname": "测试昵称"})
            customer = base + "/customer-1-1"
            profile = client.get(customer + "/report", headers=admin_headers).json()["uploader"]
            self.assertEqual(profile["nickname"], "测试昵称")
            self.assertEqual(profile["contacts"]["email"], "one@example.com")
            self.assertEqual(client.get(base + "/customer-999-1/report", headers=admin_headers).status_code, 404)
            self.assertEqual(client.get(customer + "/report").status_code, 401)
            self.assertEqual(client.put(customer, headers=admin_headers, json={"label": "客户备注", "visible": True}).status_code, 200)
            public = PREFIX + "/public/accounts"
            self.assertEqual(len(client.get(public).json()), 1)
            shared = client.put(member_account + "/visibility", json={"public": True, "label": "客户公开"}).json()["id"]
            shared_report = public + f"/{shared}/report"
            self.assertEqual(client.get(shared_report).json()["uploader"]["contacts"], {})
            self.assertEqual(client.put(customer, headers=admin_headers, json={"visible": True, "archived": True}).status_code, 200)
            self.assertEqual(client.get(shared_report).status_code, 404)
            self.assertTrue(client.get(member_account + "/report").json()["visibility"]["moderated"])
            republished = client.put(member_account + "/visibility", json={"public": True, "label": "客户公开更新"})
            self.assertTrue(republished.json()["moderated"])
            self.assertEqual(client.get(shared_report).status_code, 404)
            self.assertEqual(client.put(customer, headers=admin_headers, json={"visible": True}).status_code, 200)
            self.assertEqual(client.get(shared_report).status_code, 200)
            curated = base + "/public-1"
            self.assertEqual(client.put(curated, headers=admin_headers, json={"label": "更新策略名", "visible": True, "featured": False}).status_code, 200)
            self.assertEqual(client.get(public + "/public-1/report").json()["report"]["account"]["label"], "更新策略名")
            self.assertEqual(client.get(PREFIX + "/public/strategies").json(), [])
            self.assertEqual(client.put(curated, headers=admin_headers, json={"visible": False}).status_code, 200)
            self.assertEqual(client.get(public + "/public-1/report").status_code, 404)

    def test_admin_upload_probe_replaces_only_its_platform(self):
        app = create_app(self.directory, ORIGIN, admin_token="isolated-admin-test")
        with TestClient(app, headers={"Origin": ORIGIN}) as client:
            admin_headers = {"x-admin-token": "isolated-admin-test", "Content-Type": "application/octet-stream"}
            probes = PREFIX + "/probe"
            admin = PREFIX + "/admin/probes"
            upload = admin + "/mt4?version=1.14"
            mt4 = client.get(probes + "/mt4").content
            mt5 = client.get(probes + "/mt5").content
            self.assertEqual(client.post(upload, content=mt4).status_code, 401)
            self.assertEqual(client.post(upload, content=mt4, headers={**admin_headers, "Origin": "https://elsewhere.example"}).status_code, 403)
            self.assertEqual(client.post(upload, content=mt5, headers=admin_headers).status_code, 422)
            self.assertEqual(client.post(admin + "/mt4?version=1.13", content=mt4, headers=admin_headers).status_code, 409)
            added = client.post(upload, content=mt4, headers=admin_headers)
            self.assertEqual(added.status_code, 200, added.text)
            self.assertEqual(added.json()["version"], "1.14")
            self.assertEqual(client.post(upload, content=mt4, headers=admin_headers).status_code, 200)
            self.assertEqual(client.post(upload, content=mt4 + b"x", headers=admin_headers).status_code, 409)
            self.assertEqual(client.get(probes + "/mt4/version").text, "114")
            self.assertEqual(client.get(probes + "/mt5/version").text, "113")
            self.assertEqual(client.get(probes + "/mt4").content, mt4)
            self.assertEqual(len(client.get(admin, headers=admin_headers).json()["mt4"]["history"]), 1)
        with TestClient(create_app(self.directory, ORIGIN)) as reloaded:
            self.assertEqual(reloaded.get(probes + "/mt4/version").text, "114")
            self.assertEqual(reloaded.get(admin).status_code, 503)

    def test_numbered_demo_server_imports_legacy_real_and_unknown_modes(self):
        self.assertEqual(self.register(self.client, "one@example.com").status_code, 200)
        code = self.client.post(PREFIX + "/pairing").json()["code"]
        server = "TradeMaxGlobal-Demo-2"
        response = self.upload(code, bundle(server=server, mode="real"))
        self.assertEqual(response.status_code, 200, response.text)
        own = self.wait_for("/accounts/1/report", lambda item: (item["calculation"] or {}).get("state") == "done")
        self.assertEqual(own["report"]["account"]["account_type"], "模拟")
        with closing(sqlite3.connect(next(Path(self.directory).glob("owner-*.sqlite3")))) as db, db:
            db.execute("UPDATE accounts SET account_type='实盘' WHERE id=1")
        invalid = self.upload(code, bundle(action="update", day="2026-12-02", ticket="12",
                                           server="TradeMaxGlobal-Demo-3", mode="unknown"))
        self.assertEqual(invalid.status_code, 422)
        self.assertIn("服务器", invalid.json()["detail"])
        result = self.upload(code, bundle(action="update", day="2026-12-02", ticket="12",
                                          server=server, mode="unknown"))
        self.assertEqual(result.status_code, 200, result.text)
        own = self.wait_for("/accounts/1/report", lambda item: (item["calculation"] or {}).get("state") == "done")
        self.assertEqual((own["report"]["account"]["account_type"], own["report"]["summary"]["count"]), ("模拟", 2))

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
            public_report = detail.json()["report"]
            visible = public_report["summary"]
            self.assertEqual((visible["first_deposit"], visible["gain"], visible["complete_positions"]), (1000, 240, 2))
            self.assertEqual(visible["averages"]["day"], {"lots": 1, "profit": 120})
            self.assertEqual(visible["after_open"], {"deposit": 0, "withdrawal": 0})
            self.assertEqual(visible["position_streak"], {"count": 0, "amount": 0, "worst": 0})
            for field in ("terminal_funding", "active", "risk", "evidence"):
                self.assertNotIn(field, public_report)
            for field in ("login", "server"):
                self.assertNotIn(field, public_report["account"])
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
                republished = self.client.put(publish, json={"public": True, "label": "Test strategy"})
                self.assertEqual(republished.status_code, 200, republished.text)
                published = guest.get(PREFIX + "/public/strategies").json()
                self.assertEqual([row["id"] for row in published], [shared_id])
                self.assertEqual((published[0]["score"], published[0]["label"]), (70, "Test strategy"))
                self.assertEqual(self.client.put(publish, json={"public": False}).status_code, 200)
                self.assertEqual(guest.get(PREFIX + "/public/strategies").json(), [])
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
