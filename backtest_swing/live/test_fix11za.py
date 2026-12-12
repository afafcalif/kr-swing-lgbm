import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11ZA: 키움 시세/차트 TR 유량 변경 (공지 2026-12-09 15:40, 12-09 18~22시부터 일시 "국내주식 시세/차트 카테고리 TR 초당 3회") 대응.
키움 문서 중분류 "시세"·"차트" TR 전체 = 공용 키 (env, "market") 설정 market 초 (기본 0.4 = 초당 2.5회, 0 이하면 끔). 계좌 키 account 와 별개.
실전 query 0.25·모의 same_tr 1.2 는 그대로 함께. 가짜 시계·가짜 클라이언트·가짜 서버, 실제 호출 없음.

  python -m unittest backtest_swing/live/test_fix11za.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import collections  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
import daily  # noqa: E402
import orders as O  # noqa: E402
import quotes as Q  # noqa: E402
import settings  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
with open(settings.EXAMPLE, encoding="utf-8") as _f:
    LIMITS = json.load(_f)["rate_limits"]
OLD = {"mock": {"same_tr": 1.2, "account": 1.2, "market": 0}, "prod": {"order": 0.25, "query": 0.25, "account": 1.2, "market": 0}}  # 바꾸기 전 (<커밋>) 동작 = 묶음 끔
CALLED_MARKET = {"ka10080", "ka10081", "ka20005", "ka20006"}
NOT_MARKET_QUOTES = {"ka10095", "ka20001"}  # 문서: ka10095 관심종목정보 = 종목정보, ka20001 업종현재가 = 업종
RATE1700 = "[1700:허용된 요청 개수를 초과하였습니다. API ID={tr}]"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class GateBase(unittest.TestCase):
    def setUp(self):
        self.clk = Clock()
        self.addCleanup(C.RateGate.configure, {}, time.time, time.sleep)

    def on(self, limits):
        C.RateGate.configure(limits, clock=self.clk, sleep=self.clk.sleep)

    def gap(self, env, a, b):
        """a 를 부른 직후 b 를 부를 때 b 가 기다린 시간 (가짜 시계)"""
        self.clk.t += 100
        C.RateGate.wait(env, a)
        t0 = self.clk.t
        C.RateGate.wait(env, b)
        return self.clk.t - t0

    def run_seq(self, env, seq, latency=0.0):
        """seq 차례로 (한 스레드): 통과 시각 목록. latency = 응답까지 걸리는 시간 (가짜 시계를 그만큼 보냄)"""
        out = []
        for tr in seq:
            C.RateGate.wait(env, tr)
            out.append(self.clk.t)
            self.clk.t += latency
        return out


def max_in_window(ts, w=1.0):
    """[t, t + w) 창 안 최대 호출 수"""
    ts, best, j = sorted(ts), 0, 0
    for i, t in enumerate(ts):
        while ts[j] <= t - w + 1e-9:
            j += 1
        best = max(best, i - j + 1)
    return best


class Classify(unittest.TestCase):
    """1: 실제로 부르는 시세/차트 TR 목록, 문서 분류와 같음"""

    @unittest.skipUnless(os.path.isfile(os.path.join(ROOT, "doc_dump.txt")), "공개 사본: 키움 API 문서 사본(doc_dump.txt) 없음")
    def test_doc_category_matches_market_trs(self):
        with open(os.path.join(ROOT, "doc_dump.txt"), encoding="utf-8") as fh:
            rows = [ln.split() for ln in fh]
        doc = {r[1] for r in rows if len(r) >= 5 and re.fullmatch(r"\d+", r[0]) and re.fullmatch(r"ka\d{5}", r[1])
               and r[-3] == "국내주식" and r[-2] in ("시세", "차트")}
        self.assertEqual(len(doc), 46)
        self.assertEqual(doc, C.MARKET_TRS)
        self.assertTrue({"ka20004", "ka20005", "ka20006", "ka20007", "ka20008", "ka20019"} <= C.MARKET_TRS)  # 업종·지수 차트 = 차트

    def test_called_trs_classified(self):
        called = set()
        for f in os.listdir(HERE):
            if f.endswith(".py") and not f.startswith("test_"):
                with open(os.path.join(HERE, f), encoding="utf-8") as fh:
                    s = fh.read()
                called |= set(re.findall(r"\.post\(\s*\"(ka\d{5})\"", s)) | set(re.findall(r"pull\(\s*caller,\s*\"(ka\d{5})\"", s))
        self.assertEqual(called, CALLED_MARKET | NOT_MARKET_QUOTES)               # 새 TR 을 부르게 되면 여기서 분류를 다시 본다
        self.assertEqual(called & C.MARKET_TRS, CALLED_MARKET)
        self.assertEqual(C.Caller.QUOTE_TRS - C.MARKET_TRS, NOT_MARKET_QUOTES)
        for s in (O.READ_TRS, C.ACCOUNT_TRS, C.ORDER_TRS_ALL):                    # 계좌·주문 (ka10075·ka10076 = 계좌) 은 대상 아님
            self.assertEqual(s & C.MARKET_TRS, set())


class Rules(GateBase):
    """3·4: 공용 키 market, 설정 값"""

    def test_rules_table_all_paths(self):
        """6: 공용 제한기를 쓰는 모든 TR 의 규칙 — 바뀐 것은 시세/차트 넷뿐"""
        self.on(LIMITS)
        new = {tr: {e: C.RateGate.rules(e, tr) for e in ("prod", "mock")} for tr in
               ("kt10000", "kt10001", "kt10003", "kt00018", "kt00001", "ka10075", "ka10076", "ka10095", "ka20001") + tuple(sorted(CALLED_MARKET))}
        self.on(OLD)
        old = {tr: {e: C.RateGate.rules(e, tr) for e in ("prod", "mock")} for tr in new}
        for tr in new:
            if tr in CALLED_MARKET:
                self.assertEqual(new[tr]["prod"], old[tr]["prod"] + [(("prod", "market"), 0.4)], tr)
                self.assertEqual(new[tr]["mock"], old[tr]["mock"] + [(("mock", "market"), 0.4)], tr)
            else:
                self.assertEqual(new[tr], old[tr], tr)                              # 주문·계좌·ka10095·ka20001 그대로
        self.assertEqual(new["ka10080"]["prod"], [(("prod", "query"), 0.25), (("prod", "market"), 0.4)])

    def test_gaps(self):
        self.on(LIMITS)
        for a, b in (("ka10080", "ka20005"), ("ka10081", "ka10081"), ("ka20006", "ka10081"), ("ka10080", "ka10080")):
            self.assertAlmostEqual(self.gap("prod", a, b), 0.4, msg=(a, b))
        self.assertAlmostEqual(self.gap("prod", "ka10095", "ka10080"), 0.25)       # 시세 묶음 밖 -> query 0.25 만
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka10095"), 0.25)       # 손절 감시 ka10095 는 시세/차트 묶음에 안 막힘
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20001"), 0.25)
        self.assertAlmostEqual(self.gap("prod", "ka10080", "kt00018"), 0.0)        # 계좌 묶음과 별개
        self.assertAlmostEqual(self.gap("prod", "ka10080", "kt10000"), 0.0)        # 주문과 별개
        self.assertAlmostEqual(self.gap("prod", "kt00018", "ka10081"), 0.0)
        self.assertAlmostEqual(self.gap("mock", "ka10080", "ka10081"), 0.4)        # 모의 토큰이어도 (상주 시세는 늘 실전 토큰)
        self.assertAlmostEqual(self.gap("mock", "ka10080", "ka10080"), 1.2)        # 같은 TR 1.2 가 더 김

    def test_max_per_second_before_after(self):
        """2: 바꾸기 전 = 실전 query 0.25 -> 어느 1초에도 4회 (07:00 일봉 반영 실측 초당 4.0회), 후 = 3회 이하·평균 2.5회"""
        seq = [("ka10081", "ka10080", "ka20005", "ka20006")[i % 4] for i in range(400)]
        self.on(OLD)
        ts = self.run_seq("prod", seq)
        self.assertEqual(max_in_window(ts), 4)
        self.clk.t += 100
        self.on(LIMITS)
        ts = self.run_seq("prod", seq)
        self.assertEqual(max_in_window(ts), 3)
        self.assertAlmostEqual(len(ts) / (ts[-1] - ts[0] + 0.4), 2.5, places=6)
        mixed = [("ka10081", "ka10095")[i % 2] for i in range(400)]                # 일봉 반영 중 아침 기준가 측정(ka10095) 이 끼어도
        self.clk.t += 100
        ts = self.run_seq("prod", mixed)
        self.assertLessEqual(max_in_window([t for t, tr in zip(ts, mixed) if tr in C.MARKET_TRS]), 3)
        self.assertLessEqual(max_in_window(ts), 4)                                 # 조회 전체는 예전처럼 4회 이하

    def test_setting_restore_and_default(self):
        self.on({"prod": {"query": 0.25, "market": 0}})                           # 키움 복구 뒤: 설정만 0 -> 예전 0.25
        self.assertEqual(C.RateGate.rules("prod", "ka10080"), [(("prod", "query"), 0.25)])
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20005"), 0.25)
        self.on({"prod": {"query": 0.25, "market": 0.5}})
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20005"), 0.5)
        self.on({"prod": {"query": 0.25}})                                         # 키가 없으면 기본 0.4
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20005"), C.MARKET_GAP)
        self.assertEqual(C.MARKET_GAP, 0.4)
        self.on({})                                                                # 꺼져 있음 (시험·도구) -> 대기 0
        self.assertEqual(C.RateGate.rules("prod", "ka10080"), [])
        self.assertEqual(self.gap("prod", "ka10080", "ka10080"), 0.0)

    def test_market_extra(self):
        self.on({"prod": {"query": 0.25, "market": 0.4, "market_extra": ["ka10095"]}})
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka10095"), 0.4)
        self.on({"prod": {"query": 0.25, "market": 0.4, "market_extra": "ka10095"}})  # 글 하나로 써도
        self.assertAlmostEqual(self.gap("prod", "ka10095", "ka10081"), 0.4)
        self.on({"prod": {"order": 0.25, "query": 0.25, "account": 1.2, "market": 0.4, "market_extra": ["kt10000", "kt00018"]}})
        self.assertEqual(C.RateGate.rules("prod", "kt10000"), [(("prod", "order"), 0.25)])  # 주문·계좌는 더해도 안 들어감
        self.assertEqual(C.RateGate.rules("prod", "kt00018"), [(("prod", "account"), 1.2)])
        self.assertEqual(LIMITS["prod"]["market_extra"], [])


class OldConfig(GateBase):
    def test_old_config_filled_by_deep_merge(self):
        """환경 ③: 예전 config.json (market 키 없음) -> 깊은 병합으로 market 0.4·market_extra [] 채움"""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(settings.EXAMPLE, encoding="utf-8") as fh:
            ex = json.load(fh)
        ex["rate_limits"] = {"mock": {"same_tr": 1.2}, "prod": {"order": 0.25, "query": 0.25, "kt00018": 0.5}}
        p = os.path.join(tmp, "config.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(ex, fh)
        cfg = settings.load(path=p)
        for k in ("rate_limits.prod.market", "rate_limits.mock.market", "rate_limits.prod.market_extra"):
            self.assertIn(k, cfg["_filled"])
        self.on(cfg["rate_limits"])
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20005"), 0.4)
        self.assertAlmostEqual(self.gap("prod", "ka10095", "ka10095"), 0.25)

    def test_user_value_kept(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(settings.EXAMPLE, encoding="utf-8") as fh:
            ex = json.load(fh)
        ex["rate_limits"]["prod"]["market"] = 0
        p = os.path.join(tmp, "config.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(ex, fh)
        self.on(settings.load(path=p)["rate_limits"])
        self.assertAlmostEqual(self.gap("prod", "ka10080", "ka20005"), 0.25)


def real_caller(sent, env="prod"):
    """실제 KiwoomRestClient (send_gate = 공용 제한기) 뒤 가짜 세션. sent 에 (api-id, 실제 시각)"""
    import kiwoom.client as KC
    cl = KC.KiwoomRestClient(settings=SimpleNamespace(base_url="https://fake.test", env=env), auth=SimpleNamespace(get_token=lambda **k: "t"))
    cl.session = SimpleNamespace(request=lambda **kw: sent.append((kw["headers"]["api-id"], time.time())) or SimpleNamespace(
        status_code=200, ok=True, text="", headers={}, json=lambda: {"return_code": 0, "atn_stk_infr": []}))
    cl.send_gate = C.RateGate.client_gate(env, cl.rate_limiter)
    c = C.Caller.__new__(C.Caller)
    c.c, c.env, c.n, c.errors, c.hourly, c.fail_streak, c.stopped = cl, env, 0, [], collections.Counter(), 0, None
    return c


class Threads(unittest.TestCase):
    """2·6: 여러 스레드(장 마감 후 계산 ka10080·15:40 보유 갱신 ka10080·지수 ka20005·장중 재수집 ka10081)가 같은 초에 겹쳐도 시세/차트 합계 간격 유지,
    손절 감시 ka10095 는 그 묶음에 안 막힘. 실제 스레드·실제 시간 (간격 1/4 로 줄여서)"""

    def tearDown(self):
        C.RateGate.configure({}, time.time, time.sleep)

    def test_threads_share_market_key(self):
        def oversleep(s):                                                          # 한 스레드는 늘 늦게 깸 (OS 스케줄 지연)
            time.sleep(s + (0.03 if threading.current_thread().name == "late" else 0.0))
        C.RateGate.configure({"prod": {"query": 0.0625, "market": 0.1}}, clock=time.time, sleep=oversleep)
        sent = []
        jobs = [("late", "ka10080", 5), ("b", "ka10080", 5), ("c", "ka20005", 3), ("d", "ka10081", 5), ("q", "ka10095", 5)]

        def run(tr, n):
            c = real_caller(sent)
            for _ in range(n):
                c.post(tr, "/x", {})
        ts = [threading.Thread(target=run, args=(tr, n), name=nm) for nm, tr, n in jobs]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        mk = sorted(t for tr, t in sent if tr in C.MARKET_TRS)
        allq = sorted(t for _, t in sent)
        self.assertEqual((len(mk), len(allq)), (18, 23))
        self.assertGreaterEqual(min(y - x for x, y in zip(mk, mk[1:])), 0.1 - 0.005)   # 시세/차트 합계 간격
        self.assertGreaterEqual(min(y - x for x, y in zip(allq, allq[1:])), 0.0625 - 0.005)  # 조회 전체 간격 (예전 그대로)
        q = sorted(t for tr, t in sent if tr == "ka10095")
        self.assertLess(q[-1], mk[-1])                                             # ka10095 는 시세/차트 묶음 뒤로 밀리지 않음


class FakeQuote:
    """Caller.c 자리 가짜 클라이언트 (send_gate 없음 -> Caller 가 공용 제한기). script[tr] = 차례로 '1700'·'rc5'·'429'·'ok'"""

    def __init__(self, clk, script=None, latency=0.0):
        self.clk, self.script, self.latency, self.calls = clk, {k: list(v) for k, v in (script or {}).items()}, latency, []

    def request(self, tr_code, json=None, **kw):
        self.calls.append((tr_code, self.clk.t))
        self.clk.t += self.latency
        q = self.script.get(tr_code) or []
        how = q.pop(0) if q else "ok"
        if how == "429":
            return None
        if how == "1700":
            j = {"return_code": 1, "return_msg": RATE1700.format(tr=tr_code)}
        elif how == "rc5":
            j = {"return_code": 5, "return_msg": RATE1700.format(tr=tr_code)}
        elif tr_code == "ka10081":
            j = {"return_code": 0, "stk_dt_pole_chart_qry": [{"dt": "20261208", "open_pric": "100", "high_pric": "110", "low_pric": "90",
                                                              "cur_prc": "105", "trde_qty": "10", "trde_prica": "1"}]}
        elif tr_code == "ka10080":
            j = {"return_code": 0, "stk_min_pole_chart_qry": [{"cntr_tm": "20261209153000", "open_pric": "100", "high_pric": "100",
                                                               "low_pric": "100", "cur_prc": "100", "trde_qty": "5"}]}
        elif tr_code == "ka20005":
            j = {"return_code": 0, "inds_min_pole_qry": [{"cntr_tm": "20261209151900", "cur_prc": "250000"}]}
        else:
            j = {"return_code": 0}
        return SimpleNamespace(json=lambda: j, headers={})


def fake_caller(fq):
    c = C.Caller.__new__(C.Caller)
    c.c, c.env, c.n, c.errors, c.hourly, c.fail_streak, c.stopped = fq, "prod", 0, [], collections.Counter(), 0, None
    return c


class RateErrors(GateBase):
    """5: 시세/차트 TR 전체에서 1700·return_code 5·HTTP 429 = 지금처럼 백오프 뒤 다시 (조회 실패·중단 아님), 5번 연속이면 그 Caller 만 멈춤"""

    def test_each_market_tr_retried(self):
        self.on(LIMITS)
        slept = []
        with mock.patch.object(C.time, "sleep", side_effect=lambda s: slept.append(s) or self.clk.sleep(s)):
            for tr in sorted(CALLED_MARKET):
                fq = FakeQuote(self.clk, {tr: ["1700", "rc5", "429", "ok"]})
                c = fake_caller(fq)
                j, _, _ = c.post(tr, "/api/dostk/chart", {})
                self.assertEqual(j.get("return_code"), 0, tr)
                self.assertEqual(len(fq.calls), 4, tr)
                self.assertEqual([e[2][:4] for e in c.errors], ["retu", "retu", "HTTP"], tr)
                self.assertEqual((c.fail_streak, c.stopped), (0, None), tr)
                ts = [t for _, t in fq.calls]
                self.assertTrue(all(y - x >= 0.4 - 1e-9 for x, y in zip(ts, ts[1:])), (tr, ts))  # 다시 보낼 때도 묶음 간격
        self.assertEqual(slept[:3], [2, 4, 8])                                     # 백오프 그대로 (2·4·8초)

    def test_five_in_a_row_stops_that_caller_only(self):
        self.on(LIMITS)
        with mock.patch.object(C.time, "sleep", side_effect=self.clk.sleep):
            c = fake_caller(FakeQuote(self.clk, {"ka10081": ["1700"] * 5}))
            with self.assertRaises(RuntimeError):
                c.post("ka10081", "/api/dostk/chart", {})
            self.assertTrue(c.stopped and "1700" in c.stopped)
            other = fake_caller(FakeQuote(self.clk))
            self.assertEqual(other.post("ka10080", "/api/dostk/chart", {})[0]["return_code"], 0)  # 다른 Caller(손절 감시 등)는 그대로

    def test_quote_functions_through_market_key(self):
        """일봉 반영(daily._daily ka10081)·1분봉(Q.bars_today ka10080)·지수(Q.index_bar·index_close_today ka20005) 경로"""
        self.on(LIMITS)
        with mock.patch.object(C.time, "sleep", side_effect=self.clk.sleep):
            fq = FakeQuote(self.clk, {"ka10081": ["1700"], "ka10080": ["429"]})
            c = fake_caller(fq)
            self.assertEqual(len(daily._daily(c, "005930", "1", "20261209")), 1)
            self.assertEqual(len(Q.bars_today(c, "005930", pd.Timestamp("2026-12-09"))), 1)
            self.assertEqual(Q.index_bar(c, "2026-12-09", "1519")[0], {"kospi": 2500.0, "kosdaq": 2500.0})
            self.assertEqual(Q.index_close_today(c, pd.Timestamp("2026-12-09"))["kospi"], 2500.0)
        ts = [t for _, t in fq.calls]
        self.assertEqual([tr for tr, _ in fq.calls], ["ka10081", "ka10081", "ka10080", "ka10080", "ka20005", "ka20005", "ka20005", "ka20005"])
        self.assertTrue(all(y - x >= 0.4 - 1e-9 for x, y in zip(ts, ts[1:])), ts)

    def test_order_rate_still_not_sent_not_rejected(self):
        r = O.classify(lambda: SimpleNamespace(json=lambda: {"return_code": 5, "return_msg": RATE1700.format(tr="kt10000")}, headers={}))
        self.assertEqual((r["outcome"], r["not_sent_kind"]), (O.NOT_SENT, "rate"))

    def test_deadline_wait_over_limit_is_quote_failure(self):
        """손절 감시 등 대기 상한(deadline): 묶음 대기가 상한을 넘으면 보내지 않고 ValueError (지금과 같은 조회 실패)"""
        self.on(LIMITS)
        fq = FakeQuote(self.clk)
        c = fake_caller(fq)
        c.post("ka10080", "/x", {})
        with mock.patch.object(C.time, "time", return_value=self.clk.t):
            with self.assertRaises(ValueError):
                c.post("ka20005", "/x", {}, deadline=self.clk.t + 0.1)
        self.assertEqual(len(fq.calls), 1)


class BrokerPaths(GateBase):
    """6: 주문·계좌(Broker, 모의·실전) 간격은 그대로, 시세/차트 호출이 사이에 끼어도 안 밀림"""

    def broker(self, env, sent):
        clk = self.clk

        class Fake:
            def request(s, tr_code, **kw):
                sent.append((tr_code, clk.t))
                j = {"kt00018": {"return_code": 0, "prsm_dpst_aset_amt": "1000", "acnt_evlt_remn_indv_tot": []},
                     "kt00001": {"return_code": 0, "entr": "1", "ord_alow_amt": "1", "d2_entra": "1"},
                     "ka10075": {"return_code": 0, "oso": []}, "ka10076": {"return_code": 0, "cntr": []}}.get(tr_code, {"return_code": 0, "ord_no": "1"})
                return SimpleNamespace(json=lambda: j, headers={}, status_code=200, ok=True)
        return O.Broker(Fake(), allow_orders=True, env=env)

    def test_orders_and_account_unchanged(self):
        self.on(LIMITS)
        for env, want in (("prod", {"kt10001": 0.25, "kt10003": 0.25, "kt00001": 1.2, "ka10076": 0.25}),
                          ("mock", {"kt10001": 0.0, "kt10003": 0.0, "kt00001": 1.2, "ka10076": 0.0})):
            sent = []
            b = self.broker(env, sent)
            self.clk.t += 100
            for step in (lambda: b.buy_limit("005930", 1, 1000), lambda: C.RateGate.wait("prod", "ka10080"), lambda: b.sell_market("005930", 1),
                         lambda: b.cancel("1", "005930"), lambda: b.account(), lambda: C.RateGate.wait("prod", "ka10081"),
                         lambda: b.unfilled(), lambda: b.fills()):
                step()
            t = {}
            for i, (tr, at) in enumerate(sent):
                if i:
                    t[tr] = round(at - sent[i - 1][1], 6)
            self.assertEqual([x for x, _ in sent], ["kt10000", "kt10001", "kt10003", "kt00018", "kt00001", "ka10075", "ka10076"], env)
            for tr, g in want.items():
                self.assertAlmostEqual(t[tr], g, msg=(env, tr))


class OtherPaths(unittest.TestCase):
    """6: 월별 학습·텔레그램 조회는 키움을 부르지 않음 (제한기 바뀐 영향 없음)"""

    def test_no_kiwoom_in_monthly_and_telegram(self):
        for f in ("monthly.py", "telecmd.py", "model.py", "features_eod.py", "backup.py", "watchdog.py", "control.py", "update.py"):
            with open(os.path.join(HERE, f), encoding="utf-8") as fh:
                s = fh.read()
            for w in ("Caller(", "Broker(", "KiwoomRestClient", "RateGate", "kiwoom.client"):
                self.assertNotIn(w, s, (f, w))


class Budget(GateBase):
    """3: 시간 예산 (0.4초, 응답 시간 = 12-01 ~ 12-08 실측 근처). 가짜 시계"""

    def test_stop_watch_27(self):
        """매 분 손절 감시: 보유 27종목 = ka10095 1회 + kt00018·kt00001 -> 시세/차트 묶음 없음, 예전과 같음"""
        self.on(LIMITS)
        new = self.run_seq("prod", ["ka10095", "kt00018", "kt00001"], latency=0.3)
        self.on(OLD)
        self.clk.t += 100
        old = self.run_seq("prod", ["ka10095", "kt00018", "kt00001"], latency=0.3)
        self.assertAlmostEqual(new[-1] - new[0], old[-1] - old[0])
        self.assertLess(new[-1] - new[0] + 0.3, 3.0)

    def test_plan_snapshot_1520(self):
        """15:20:01 스냅샷: ka10095 28회 + ka20005 2회 -> 15:27 계획 마감 한참 전. market_extra 에 ka10095 를 넣어도"""
        for lim, cap in ((LIMITS, 8.0), ({**LIMITS, "prod": {**LIMITS["prod"], "market_extra": ["ka10095"]}}, 12.5)):
            self.on(lim)
            self.clk.t += 100
            ts = self.run_seq("prod", ["ka10095"] * 28 + ["ka20005"] * 2, latency=0.25)
            self.assertLess(ts[-1] - ts[0] + 0.25, cap)

    def test_close_calc_and_after_close_overlap(self):
        """15:32 장 마감 후 계산 ka10080 2,634 + 15:35 정산 대조 8 + 15:40 보유 갱신 29 + 지수 2 -> 16:20 상한 안 (약 18분)"""
        self.on(LIMITS)
        seq = ["ka10080"] * 2634 + ["ka10080"] * 37 + ["ka20005"] * 2
        ts = self.run_seq("prod", seq, latency=0.3)
        total = ts[-1] - ts[0] + 0.3
        self.assertLess(total, 18.5 * 60)
        self.assertLess(pd.Timestamp("2026-12-09 15:32:00") + pd.Timedelta(seconds=total), pd.Timestamp("2026-12-09 16:20:00"))

    def test_daily_update_0700(self):
        """07:00 일봉 반영: ka20006 2 + ka10081 2 x 2,749 -> 약 37분 (+ 다시 받기 약 1분) -> 08:30 추세 매도 전"""
        self.on(LIMITS)
        ts = self.run_seq("prod", ["ka20006"] * 2 + ["ka10081"] * 5498, latency=0.27)
        total = ts[-1] - ts[0] + 0.27
        self.assertLess(total, 37 * 60)
        self.assertLess(pd.Timestamp("2026-12-09 07:00:01") + pd.Timedelta(seconds=total + 90), pd.Timestamp("2026-12-09 07:40:00"))


if __name__ == "__main__":
    unittest.main()
