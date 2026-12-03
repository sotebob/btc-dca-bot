"""돈이 움직이는 경로 안전 시험 — 빗썸을 부르지 않는다(가짜 응답).

  python -m unittest tests/test_safety.py -v
"""
import datetime, importlib, os, sys, tempfile, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Resp:
    def __init__(self, code, body=None, text=None):
        self.status_code = code
        self._body = body
        self.text = text if text is not None else ('' if body is None else 'x')

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)  # DATA_DIR = ./data
        os.environ['FLASK_SECRET_KEY'] = 'a' * 64
        os.environ['LOGIN_PASSWORD'] = 'test-password'
        os.environ['LOG_DIR'] = os.path.join(self.tmp.name, 'logs')
        self.reload()
        self.posts = []
        # 설정: 매일 9시, 1만원
        self.app.save_auth({'access_key': 'A' * 40, 'secret_key': 'S' * 40})
        import json
        with open(self.app.ORDER_CONFIG_FILE, 'w') as f:
            json.dump({'order_price': 10000, 'deposit_amount': 20000, 'trade_time': 9}, f)

    def reload(self):
        for m in ('app', 'mvrv'):
            sys.modules.pop(m, None)
        with mock.patch('dotenv.load_dotenv'):  # 저장소의 실제 .env 를 읽지 않는다
            self.app = importlib.import_module('app')
        p = mock.patch.object(self.app.time, 'sleep', lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        import logging
        for name in ('BTC_DCA_BOT', 'MVRV'):
            logging.getLogger(name).handlers.clear()
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def at(self, h, m=0, day=2):
        t = self.app.KST.localize(datetime.datetime(2026, 12, day, h, m))
        return mock.patch.object(self.app, 'now_kst', return_value=t)

    def fake(self, accounts, orders_get, orders_post=None, deposit=None):
        """각 인자 = Resp 또는 예외 또는 호출마다 다르게 주는 함수"""
        def pick(v):
            if callable(v) and not isinstance(v, Resp):
                v = v()
            if isinstance(v, Exception):
                raise v
            return v

        def get(url, **kw):
            if '/v1/accounts' in url:
                return pick(accounts)
            if '/v1/orders' in url:
                return pick(orders_get)
            if '/public/ticker/' in url:
                return Resp(200, {'status': '0000', 'data': {'closing_price': '100000000'}})
            raise AssertionError(url)

        def post(url, **kw):
            self.posts.append(url)
            if url.endswith('/v1/orders'):
                return pick(orders_post)
            if url.endswith('/v1/deposits/krw'):
                return pick(deposit)
            raise AssertionError(url)
        return mock.patch.multiple(self.app.requests, get=get, post=post)

    def buy_posts(self):
        return sum(1 for u in self.posts if u.endswith('/v1/orders'))

    def deposit_posts(self):
        return sum(1 for u in self.posts if u.endswith('/v1/deposits/krw'))


RICH = Resp(200, [{'currency': 'KRW', 'balance': '1000000'}])
POOR = Resp(200, [{'currency': 'KRW', 'balance': '0'}])
NO_HISTORY = Resp(200, [])


class BuyOnce(Base):
    def run_window(self, **fake):
        with self.fake(**fake):
            for minute in range(15):
                with self.at(9, minute):
                    self.app.execute_trading_bot()

    def test_normal_buys_once(self):
        state = {'bought': False}
        def hist():
            return Resp(200, [{'side': 'bid', 'created_at': '2026-12-02T09:00:01'}]) if state['bought'] else NO_HISTORY
        def post():
            state['bought'] = True
            return Resp(201, {'uuid': 'x'})
        self.run_window(accounts=RICH, orders_get=hist, orders_post=post)
        self.assertEqual(self.buy_posts(), 1)

    def test_history_500_never_buys(self):
        self.run_window(accounts=RICH, orders_get=Resp(500, None, 'err'), orders_post=Resp(201, {}))
        self.assertEqual(self.buy_posts(), 0)

    def test_history_timeout_never_buys(self):
        self.run_window(accounts=RICH, orders_get=self.app.requests.exceptions.ReadTimeout('t'),
                        orders_post=Resp(201, {}))
        self.assertEqual(self.buy_posts(), 0)

    def test_buy_timeout_not_retried(self):
        # 주문 응답을 못 받아도(체결됐을 수 있음) 그날 다시 보내지 않는다. 이력은 계속 '없음'으로 줘서 가장 나쁜 경우를 본다
        self.run_window(accounts=RICH, orders_get=NO_HISTORY,
                        orders_post=self.app.requests.exceptions.ReadTimeout('t'))
        self.assertEqual(self.buy_posts(), 1)

    def test_buy_502_html_not_retried(self):
        self.run_window(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(502, None, '<html>'))
        self.assertEqual(self.buy_posts(), 1)

    def test_buy_rejected_4xx_may_retry_in_window(self):
        # 4xx = 빗썸이 거절 = 체결 안 됨 → 창 안에서 다시 시도는 허용 (사는 건 아님)
        self.run_window(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(400, {'error': {'message': 'bad'}}))
        self.assertEqual(self.buy_posts(), 15)

    def test_restart_after_buy_does_not_rebuy(self):
        # 매수 뒤 재시작 + 이력 조회가 아직 비어 있어도 표시 파일이 막는다
        with self.fake(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(201, {})):
            with self.at(9, 0):
                self.app.execute_trading_bot()
        self.reload()
        with self.fake(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(201, {})):
            with self.at(9, 1):
                self.app.execute_trading_bot()
        self.assertEqual(self.buy_posts(), 1)

    def test_next_day_buys_again(self):
        with self.fake(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(201, {})):
            with self.at(9, 0, day=2):
                self.app.execute_trading_bot()
            with self.at(9, 0, day=3):
                self.app.execute_trading_bot()
        self.assertEqual(self.buy_posts(), 2)

    def test_hour_zero_buys_at_zero(self):
        import json
        with open(self.app.ORDER_CONFIG_FILE, 'w') as f:
            json.dump({'order_price': 10000, 'deposit_amount': 20000, 'trade_time': 0}, f)
        with self.fake(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(201, {})):
            with self.at(9, 5):
                self.app.execute_trading_bot()
            self.assertEqual(self.buy_posts(), 0)
            with self.at(0, 5):
                self.app.execute_trading_bot()
        self.assertEqual(self.buy_posts(), 1)


class Deposit(Base):
    def run_hour(self, **fake):
        self.app.last_deposit_attempt = self.app.KST.localize(datetime.datetime(2026, 12, 2, 13, 0))
        with self.fake(**fake):
            for minute in range(60):
                with self.at(14, minute):
                    self.app.execute_trading_bot()

    def test_deposit_fail_not_every_minute(self):
        self.run_hour(accounts=POOR, orders_get=NO_HISTORY, deposit=Resp(400, {'error': {}}))
        self.assertEqual(self.deposit_posts(), 2)  # 14:00, 14:30

    def test_deposit_timeout_not_every_minute(self):
        self.run_hour(accounts=POOR, orders_get=NO_HISTORY,
                      deposit=self.app.requests.exceptions.ReadTimeout('t'))
        self.assertEqual(self.deposit_posts(), 2)

    def test_balance_unknown_no_deposit_no_buy(self):
        self.run_hour(accounts=Resp(500, None, 'err'), orders_get=NO_HISTORY,
                      deposit=Resp(201, {}), orders_post=Resp(201, {}))
        self.assertEqual(self.deposit_posts() + self.buy_posts(), 0)


class Web(Base):
    def client(self):
        c = self.app.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['csrf_token'] = 'tok'
            s['pw_tag'] = self.app.current_pw_tag()
        return c

    def test_setup_keeps_saved_amounts(self):
        html = self.client().get('/setup').get_data(as_text=True)
        self.assertIn('id="order_price_raw" value="10000"', html)
        self.assertIn('id="deposit_amount_raw" value="20000"', html)

    def test_recovery_routes_gone(self):
        c = self.app.app.test_client()
        self.assertEqual(c.post('/request_recovery').status_code, 404)  # 로그인 없이 부르는 라우트 없음
        self.assertEqual(c.post('/verify_recovery').status_code, 404)

    def test_no_buy_signal_words(self):
        for p in ('templates/index.html', 'mvrv.py'):
            with open(os.path.join(ROOT, p), encoding='utf-8') as f:
                s = f.read()
            for w in ('적극매수', '분할매수', '매수 타이밍', '극저평가'):
                self.assertNotIn(w, s, (p, w))

    def test_secret_key_change_drops_keys(self):
        self.app._fernet = self.app.Fernet(self.app.Fernet.generate_key())
        self.assertIsNone(self.app.load_all_configs())

    def test_secret_key_change_keeps_ciphertext_on_save(self):
        import json
        before = json.load(open(self.app.AUTH_FILE))
        self.app._fernet = self.app.Fernet(self.app.Fernet.generate_key())
        auth = self.app.load_auth()
        auth['login_password_hash'] = 'h'
        self.app.save_auth(auth)
        after = json.load(open(self.app.AUTH_FILE))
        self.assertEqual(after['access_key'], before['access_key'])
        self.assertEqual(after['secret_key'], before['secret_key'])

    def test_setup_shows_amounts_even_if_keys_unreadable(self):
        self.app._fernet = self.app.Fernet(self.app.Fernet.generate_key())
        html = self.client().get('/setup').get_data(as_text=True)
        self.assertIn('id="order_price_raw" value="10000"', html)

    def test_buy_now_unknown_then_no_resend(self):
        c = self.client()
        with self.fake(accounts=RICH, orders_get=NO_HISTORY,
                       orders_post=self.app.requests.exceptions.ReadTimeout('t')):
            r1 = c.post('/buy_now', headers={'X-CSRFToken': 'tok'}).get_json()
            r2 = c.post('/buy_now', headers={'X-CSRFToken': 'tok'}).get_json()
        self.assertEqual((r1['status'], r2['status']), ('unknown', 'already'))
        self.assertEqual(self.buy_posts(), 1)

    def test_buy_now_after_auto_buy_refused(self):
        with self.fake(accounts=RICH, orders_get=NO_HISTORY, orders_post=Resp(201, {})):
            with self.at(9, 0):
                self.app.execute_trading_bot()
            with self.at(9, 5):  # 같은 날 — 밖에서 부르면 실제 오늘 날짜라 12/02 에만 통과했다(12/03 찾음)
                r = self.client().post('/buy_now', headers={'X-CSRFToken': 'tok'}).get_json()
        self.assertEqual(r['status'], 'already')
        self.assertEqual(self.buy_posts(), 1)

    def test_concurrent_buy_now_one_order(self):
        import threading, time as _t
        def slow_post():
            _t.sleep(0.2)
            return Resp(201, {})
        def slow_acc():
            _t.sleep(0.2)
            return RICH
        out = []
        with self.fake(accounts=slow_acc, orders_get=NO_HISTORY, orders_post=slow_post):
            ts = [threading.Thread(target=lambda: out.append(
                self.client().post('/buy_now', headers={'X-CSRFToken': 'tok'}).get_json()['status'])) for _ in range(3)]
            [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(self.buy_posts(), 1)
        self.assertEqual(sorted(out), ['already', 'already', 'ok'])

    def test_concurrent_wrong_logins_locked(self):
        import threading
        calls = []
        real = self.app.verify_login_password
        def counting(pw):
            calls.append(1)
            return real(pw)
        with mock.patch.object(self.app, 'verify_login_password', counting):
            def go():
                c = self.app.app.test_client()
                with c.session_transaction() as s:
                    s['csrf_token'] = 'tok'
                c.post('/login', data={'csrf_token': 'tok', 'password': 'wrong'})
            ts = [threading.Thread(target=go) for _ in range(30)]
            [t.start() for t in ts]; [t.join() for t in ts]
        self.assertLessEqual(len(calls), 10)

    def test_foreign_host_rejected(self):
        c = self.app.app.test_client()
        self.assertEqual(c.get('/login', headers={'Host': 'rebind.attacker.example:5000'}).status_code, 400)
        self.assertEqual(c.get('/login', headers={'Host': '127.0.0.1:5000'}).status_code, 200)

    def test_password_change_kills_old_sessions(self):
        c = self.client()
        self.assertEqual(c.get('/setup').status_code, 200)
        auth = self.app.load_auth()
        auth['login_password_hash'] = self.app.generate_password_hash('newpassword1')
        self.app.save_auth(auth)  # reset_password.py 와 같은 효과
        self.assertEqual(c.get('/setup').status_code, 302)

    def test_dashboard_survives_exception(self):
        with mock.patch.object(self.app, 'gen_headers', side_effect=RuntimeError('x')):
            self.assertEqual(self.client().get('/').status_code, 200)

    def test_dashboard_bad_key_not_zero(self):
        # 키가 틀리면(401) 0원이 아니라 '확인 불가' — 새 설치 시험(12/02)에서 찾음
        bad = Resp(401, {'error': {'name': 'invalid_access_key'}}, text='invalid_access_key')
        auth = self.app.load_auth()
        auth.update({'access_key': 'fakeAccessKey0000', 'secret_key': 'fakeSecretKey0000'})
        self.app.save_auth(auth)
        with self.fake(accounts=bad, orders_get=NO_HISTORY):
            html = self.client().get('/').get_data(as_text=True)
        self.assertIn('확인 불가', html)
        self.assertIn('fake****0000', html)
        with self.fake(accounts=RICH, orders_get=NO_HISTORY):
            html = self.client().get('/').get_data(as_text=True)
        self.assertNotIn('확인 불가', html)
        self.assertIn('1,000,000', html)

    def test_bot_log_time_is_kst(self):
        self.assertIsInstance(self.app.file_handler.formatter, self.app.KSTFormatter)

    def test_login_lock_expires(self):
        import json, time
        with open(self.app.LOCK_FILE, 'w') as f:
            json.dump({'attempts': 10, 'updated_at': time.time() - 3601}, f)
        self.assertEqual(self.app.get_login_lock(), 0)


class Files(unittest.TestCase):
    def test_compose_binds_localhost(self):
        s = open(os.path.join(ROOT, 'docker-compose.yml')).read()
        self.assertIn('"127.0.0.1:5000:5000"', s)

    def test_install_password_line_survives_pipefail(self):
        import subprocess
        with open(os.path.join(ROOT, 'install_and_run.sh')) as f:
            line = [l for l in f if 'LOGIN_PASSWORD="$(' in l][0]
        line = line.split('  #')[0].strip()
        r = subprocess.run(['bash', '-c', 'set -euo pipefail; ' + line + '; echo "${#LOGIN_PASSWORD}"'],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), '24')

    def test_dockerignore_secrets(self):
        s = open(os.path.join(ROOT, '.dockerignore')).read().split()
        for w in ('bootstrap_credentials.txt', '.git', '.env'):
            self.assertIn(w, s)


if __name__ == '__main__':
    unittest.main()
