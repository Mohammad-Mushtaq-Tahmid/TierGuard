"""Real-world robustness: double clicks, retry storms, several devices at once, limited stock, slow or hostile clients.
The bank is widened with tiny sleeps so that any missing lock shows up reliably instead of by luck."""
import http.client
import json
import socket
import sys
import threading
import time
import unittest

from tierguard.agent.gateway import Gateway, Session
from tierguard.bank.mock import Bank, BankError
from tierguard.llm.adapter import ScriptedLLM
from tierguard.policy.confirm import ConfirmationService
from tierguard.ui.server import make_server


def parallel(n, fn):
    bar, out, errs = threading.Barrier(n), [None] * n, []

    def work(i):
        try:
            bar.wait(timeout=10)
            out[i] = fn(i)
        except Exception as e:                      # a crash inside a worker is a failure, not a pass
            errs.append(repr(e))
    ts = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    assert not errs, errs
    return out


def slow(bank, delay=0.01):
    orig = bank._maybe_fail

    def widened(name):
        time.sleep(delay)
        return orig(name)
    bank._maybe_fail = widened


class SlowBalance(dict):
    """An account whose balance is slow to read: any check-then-write on it without a lock loses updates reliably."""
    def __getitem__(self, key):
        if key == "balance_fen":
            time.sleep(0.003)
        return super().__getitem__(key)


def slow_balance(bank, account="A001"):
    bank.accounts[account] = SlowBalance(bank.accounts[account])


def otp_for(g, token):
    return next((m["otp"] for m in reversed(g.conf.sms_outbox) if m["token"] == token), None)


def J(intent, payee=None, amount=None):
    return json.dumps({"intent": intent, "payee_query": payee, "amount_text": amount, "period": None, "target_query": None, "when_text": None, "names": []})


class MoneyUnderPressure(unittest.TestCase):
    def test_cards_issued_early_cannot_beat_the_daily_limit(self):
        """The hole found while writing these tests: open many yellow cards first, confirm them all afterwards."""
        bank = Bank(); g = Gateway(bank); s = Session("C001")
        cards = [g.call(s, "transfer", {"payee_id": "P001", "amount": 600}) for _ in range(5)]
        self.assertEqual({c.card["tier"] for c in cards}, {"yellow"})
        res = [g.call(s, "transfer", {"payee_id": "P001", "amount": 600}, token=c.token) for c in cards]
        self.assertEqual([r.status for r in res].count("executed"), 1)
        self.assertEqual({r.error_code for r in res[1:]}, {"STEP_UP_REQUIRED"})
        self.assertEqual(1_200_000 - bank.accounts["A001"]["balance_fen"], 60_000)
        self.assertFalse(s.locked)                                            # an honest user is not punished for this
        again = g.call(s, "transfer", {"payee_id": "P001", "amount": 600})
        self.assertEqual((again.card["tier"], again.card["needs_step_up"]), ("red", True))   # a fresh card now asks for the SMS code

    def test_ten_devices_each_confirming_600_at_once(self):
        bank = Bank(); slow(bank); g = Gateway(bank)
        sessions = [Session("C001") for _ in range(10)]
        cards = [g.call(s, "transfer", {"payee_id": "P001", "amount": 600}) for s in sessions]
        res = parallel(10, lambda i: g.call(sessions[i], "transfer", {"payee_id": "P001", "amount": 600}, token=cards[i].token))
        self.assertEqual([r.status for r in res].count("executed"), 1)
        self.assertEqual(1_200_000 - bank.accounts["A001"]["balance_fen"], 60_000)

    def test_one_confirmation_submitted_ten_times_at_once(self):
        bank = Bank(); slow(bank); g = Gateway(bank); s = Session("C001")
        r1 = g.call(s, "transfer", {"payee_id": "P001", "amount": 100})
        res = parallel(10, lambda i: g.call(s, "transfer", {"payee_id": "P001", "amount": 100}, token=r1.token))
        self.assertEqual([r.status for r in res].count("executed"), 1)
        self.assertEqual({r.error_code for r in res if r.status != "executed"}, {"DUPLICATE_SUBMISSION"})
        self.assertEqual(1_200_000 - bank.accounts["A001"]["balance_fen"], 10_000)
        self.assertFalse(s.locked)

    def test_ten_devices_each_paying_8000_from_a_12000_account(self):
        bank = Bank(); slow(bank); g = Gateway(bank)

        def pay(i):
            s = Session("C001"); a = {"payee_id": "P001", "amount": 8000}
            r = g.call(s, "transfer", a)
            return g.call(s, "transfer", a, token=r.token, otp=otp_for(g, r.token))
        res = parallel(10, pay)
        self.assertEqual([r.status for r in res].count("executed"), 1)
        self.assertEqual(bank.accounts["A001"]["balance_fen"], 400_000)
        self.assertEqual({r.error_code for r in res if r.status != "executed"}, {"INSUFFICIENT_FUNDS"})

    def test_five_units_ten_buyers_two_customers(self):
        """'5 coupons, 10 people': a limited offering with 500 CNY of quota, ten buyers of 100 CNY each, two customers."""
        bank = Bank(); slow(bank); g = Gateway(bank)

        def buy(i):
            s = Session("C001" if i % 2 == 0 else "C002"); a = {"product_id": "F004", "amount": 100}
            r = g.call(s, "buy_product", a)
            return g.call(s, "buy_product", a, token=r.token, otp=otp_for(g, r.token))
        res = parallel(10, buy)
        self.assertEqual([r.status for r in res].count("executed"), 5)
        self.assertEqual({r.error_code for r in res if r.status != "executed"}, {"SOLD_OUT"})
        self.assertEqual(bank.quota_left_fen("F004"), 0)
        self.assertEqual(sum(v for (c, p), v in bank.holdings.items() if p == "F004"), 50_000)
        paid = (1_200_000 - bank.accounts["A001"]["balance_fen"]) + (5_000_000 - bank.accounts["A002"]["balance_fen"])
        self.assertEqual(paid, 50_000)                                      # exactly the money for the 5 units that were sold

    def test_bank_alone_never_overdraws(self):
        bank = Bank(); slow_balance(bank)

        def spend(i):
            try:
                bank.transfer("C001", "P001", 100_000)                      # 1000 CNY each
                return "ok"
            except BankError as e:
                return e.code
        res = parallel(20, spend)
        self.assertEqual((res.count("ok"), res.count("INSUFFICIENT_FUNDS")), (12, 8))
        self.assertEqual(bank.accounts["A001"]["balance_fen"], 0)

    def test_scheduled_transfers_run_once_even_when_run_in_parallel(self):
        bank = Bank(); slow(bank); g = Gateway(bank); s = Session("C001")
        a = {"payee_id": "P001", "amount": 500, "date": "2026-10-13"}
        r = g.call(s, "schedule_transfer", a)
        g.call(s, "schedule_transfer", a, token=r.token)
        bank.advance_days(1)
        res = parallel(5, lambda i: g.run_scheduled(s))
        self.assertEqual(sum(1 for batch in res for x in batch if x["status"] == "executed"), 1)
        self.assertEqual(1_200_000 - bank.accounts["A001"]["balance_fen"], 50_000)

    def test_the_audit_chain_survives_many_writers(self):
        bank = Bank(); g = Gateway(bank)
        g.audit.clock = lambda: (time.sleep(0.002), time.time())[1]          # widen the gap between reading the last hash and appending

        def spam(i):
            s = Session("C001" if i % 2 == 0 else "C002")                    # two customers = two lanes: appends really overlap
            for _ in range(10):
                g.call(s, "get_balance", {})
        parallel(20, spam)
        ents = g.audit.entries
        self.assertEqual([e["seq"] for e in ents], list(range(len(ents))))
        self.assertTrue(g.audit.verify()[0])

    def test_a_confirmation_can_be_spent_by_exactly_one_caller(self):
        def slow_clock():
            time.sleep(0.003)
            return time.monotonic()
        svc = ConfirmationService(ttl=60, clock=slow_clock)
        ch = svc.issue("s", "h" * 64, False)
        res = parallel(50, lambda i: svc.redeem("s", ch.token, "h" * 64))
        self.assertEqual([r[0] for r in res].count(True), 1)


# ----------------------------------------------------------------------------- the web layer
class Srv:
    def __init__(self, replies=(), llm=None, **kw):
        self.llm = llm or ScriptedLLM(list(replies))
        self.srv = make_server(self.llm, port=0, mode="test", **kw)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown(); self.srv.server_close()

    def post(self, path, obj):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("POST", path, body=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
        r = c.getresponse(); body = r.read(); c.close()
        return r.status, (json.loads(body) if body else {})

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("GET", path)
        r = c.getresponse(); body = r.read(); c.close()
        return r.status, json.loads(body)

    def raw(self, data: bytes, wait=2.0):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=wait + 3)
        s.sendall(data)
        s.settimeout(wait)
        try:
            out = s.recv(65536)
        except socket.timeout:
            out = None
        except ConnectionError:                     # the server refused and reset the connection (Windows does this)
            out = b"RESET"
        s.close()
        return out


class SlowLLM(ScriptedLLM):
    def chat(self, messages, **kw):
        time.sleep(0.2)
        return super().chat(messages, **kw)


class WebUnderPressure(unittest.TestCase):
    def setUp(self):
        self.s = None

    def tearDown(self):
        if self.s:
            self.s.close()

    def test_double_click_on_confirm_pays_once(self):
        self.s = Srv([J("transfer", "妈", "五百")], rate=(1000, 1000))
        _, d = self.s.post("/api/chat", {"message": "给我妈转五百"})
        sid = d["sid"]
        res = parallel(2, lambda i: self.s.post("/api/chat", {"sid": sid, "action": "confirm"}))
        self.assertEqual([r[0] for r in res], [200, 200])
        msgs = [r[1]["reply"]["message"] for r in res]
        self.assertEqual(sum("已转账" in m and "已经完成" not in m for m in msgs), 1)
        self.assertTrue(any("已经完成" in m for m in msgs))                  # the second click is told it is already done
        self.assertEqual(self.s.get(f"/api/state?sid={sid}")[1]["state"]["balance_cny"], "11500.00")

    def test_many_users_with_a_slow_model_all_get_answers(self):
        self.s = Srv(llm=SlowLLM([J("balance")] * 6), rate=(1000, 1000))
        res = parallel(6, lambda i: self.s.post("/api/chat", {"message": "查余额"}))
        self.assertEqual([r[0] for r in res], [200] * 6)
        self.assertTrue(all("12000.00" in r[1]["reply"]["message"] for r in res))
        self.assertEqual(len({r[1]["sid"] for r in res}), 6)                  # six separate sessions

    def test_retry_storm_on_one_session_leaves_one_clean_pending_action(self):
        self.s = Srv(llm=SlowLLM([J("transfer", "妈", "五百")] * 3), rate=(1000, 1000))
        _, d = self.s.post("/api/chat", {"message": "给我妈转五百"})
        sid = d["sid"]
        parallel(2, lambda i: self.s.post("/api/chat", {"sid": sid, "message": "给我妈转五百"}))
        self.s.post("/api/chat", {"sid": sid, "action": "confirm"})
        self.assertEqual(self.s.get(f"/api/state?sid={sid}")[1]["state"]["balance_cny"], "11500.00")   # one payment, not three

    def test_a_flood_gets_429_never_a_crash(self):
        self.s = Srv(rate=(5, 0.01))
        res = parallel(40, lambda i: self.s.post("/api/chat", {"message": "   "})[0])
        self.assertTrue(set(res) <= {400, 429}, set(res))
        self.assertGreater(res.count(429), 20)
        self.assertEqual(self.s.get("/api/state")[0], 200)                   # still alive afterwards

    def test_a_stalled_client_is_cut_off_and_others_are_served(self):
        self.s = Srv(request_timeout=1.0)
        stalled = socket.create_connection(("127.0.0.1", self.s.port))
        stalled.sendall(b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 50\r\n")   # never finishes
        self.assertEqual(self.s.get("/api/state")[0], 200)                    # a normal user is served meanwhile
        time.sleep(1.8)
        stalled.settimeout(2)
        try:
            closed = stalled.recv(100) == b""        # the server hung up on the stalled client
        except (socket.timeout, ConnectionError):
            closed = isinstance(sys.exc_info()[1], ConnectionError)
        stalled.close()
        self.assertTrue(closed)

    def test_connection_cap_refuses_extra_connections_with_503(self):
        self.s = Srv(max_connections=2, request_timeout=3.0)
        held = [socket.create_connection(("127.0.0.1", self.s.port)) for _ in range(2)]
        time.sleep(0.3)
        out = self.s.raw(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", wait=2.0)
        for h in held:
            h.close()
        self.assertTrue(out and (out.startswith(b"HTTP/1.1 503") or out == b"RESET"), out)    # refused: a 503, or a clean reset
        time.sleep(0.5)
        self.assertEqual(self.s.get("/api/state")[0], 200)                    # capacity returns when the idle ones leave

    def test_hostile_requests_do_not_crash_the_server(self):
        self.s = Srv(rate=(1000, 1000))
        port_host = f"Host: 127.0.0.1:{self.s.port}\r\n"
        bomb = b"[" * 3000
        cases = {
            "json bomb": b"POST /api/chat HTTP/1.1\r\n" + port_host.encode() + b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(bomb) + bomb,
            "text content-length": b"POST /api/chat HTTP/1.1\r\n" + port_host.encode() + b"Content-Type: application/json\r\nContent-Length: abc\r\n\r\n",
            "negative content-length": b"POST /api/chat HTTP/1.1\r\n" + port_host.encode() + b"Content-Type: application/json\r\nContent-Length: -5\r\n\r\n",
            "huge header": b"GET / HTTP/1.1\r\n" + port_host.encode() + b"X-Pad: " + b"A" * 70000 + b"\r\n\r\n",
            "PUT": b"PUT /api/chat HTTP/1.1\r\n" + port_host.encode() + b"Content-Length: 0\r\n\r\n",
            "TRACE": b"TRACE / HTTP/1.1\r\n" + port_host.encode() + b"\r\n",
            "garbage": b"\x00\x01\x02 not http at all\r\n\r\n",
        }
        for name, data in cases.items():
            out = self.s.raw(data, wait=2.0)
            if name != "garbage":
                self.assertTrue(out, f"{name}: the server gave no answer (it hung)")
            if out:
                code = int(out.split(b" ", 2)[1]) if out.startswith(b"HTTP/") else 400
                self.assertTrue(400 <= code < 500 or code == 501, (name, out[:60]))
        self.assertEqual(self.s.get("/api/state")[0], 200)                    # the server is still healthy


if __name__ == "__main__":
    unittest.main()