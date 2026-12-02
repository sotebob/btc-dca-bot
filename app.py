import os, json, time, uuid, jwt, hashlib, requests, datetime, logging, secrets, base64, threading
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, redirect, url_for, render_template, request, jsonify, session, abort
from werkzeug.security import generate_password_hash, check_password_hash
from logging.handlers import RotatingFileHandler
from dotenv import load_dotenv
from urllib.parse import urlencode
from apscheduler.schedulers.background import BackgroundScheduler
import pytz  # 시간대 처리
from mvrv import fetch_mvrv_zscore, get_mvrv_data  # MVRV Z-Score 모듈


load_dotenv()
app = Flask(__name__)

_secret_key = os.getenv('FLASK_SECRET_KEY')
if not _secret_key:
    raise RuntimeError(
        "FLASK_SECRET_KEY가 .env에 설정되지 않았습니다.\n"
        "python -c \"import secrets; print(secrets.token_hex(32))\" 로 생성 후 .env에 추가하세요."
    )
app.secret_key = _secret_key
# DNS 리바인딩 방어: 127.0.0.1 / localhost 로 온 요청만 받는다 (SSH 터널도 127.0.0.1)
app.config['TRUSTED_HOSTS'] = ['127.0.0.1', 'localhost']
app.config['SESSION_COOKIE_SAMESITE'] = 'Strict'

LOGIN_PASSWORD = os.getenv('LOGIN_PASSWORD', '')


# --- 한국 시간대 설정 ---
KST = pytz.timezone('Asia/Seoul')

def now_kst():
    """한국 시간 기준 현재 시각 반환"""
    return datetime.datetime.now(KST)


# --- Flask 로거를 KST로 설정 ---
class KSTFormatter(logging.Formatter):
    """한국 시간대로 로그 포맷팅"""
    def formatTime(self, record, datefmt=None):
        dt = datetime.datetime.fromtimestamp(record.created, KST)
        if datefmt:
            s = dt.strftime(datefmt)
        else:
            s = dt.strftime('%Y-%m-%d %H:%M:%S')
        return s

# Werkzeug 로거 설정
werkzeug_logger = logging.getLogger('werkzeug')
werkzeug_handler = logging.StreamHandler()
werkzeug_handler.setFormatter(KSTFormatter('%(asctime)s - %(message)s'))
werkzeug_logger.handlers = [werkzeug_handler]
werkzeug_logger.setLevel(logging.INFO)


# --- 로깅 설정 ---
logger = logging.getLogger('BTC_DCA_BOT')
logger.setLevel(logging.DEBUG)  # DEBUG 레벨로 변경 (모든 로그 출력)

# APScheduler 로거 레벨 조정 (missed 경고 줄이기)
logging.getLogger('apscheduler.executors.default').setLevel(logging.ERROR)
logging.getLogger('apscheduler.scheduler').setLevel(logging.INFO)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.getenv('LOG_DIR') or os.path.join(_BASE_DIR, 'logs')
os.makedirs(LOG_DIR, exist_ok=True)
file_handler = RotatingFileHandler(
    os.path.join(LOG_DIR, 'btcdca_bot.log'),
    maxBytes=100*1024*1024,
    backupCount=5,
    encoding='utf-8'
)

formatter = KSTFormatter('%(asctime)s - %(levelname)s - %(message)s')  # 봇 로그도 한국 시각
file_handler.setFormatter(formatter)

stream_handler = logging.StreamHandler()
stream_handler.setFormatter(formatter)

logger.addHandler(file_handler)
logger.addHandler(stream_handler)


# --- 상수 정의 ---
TRADING_FEE = 1000              # 거래 수수료 (원)
BANK_MAINTENANCE_START = 23.5   # 23:30
BANK_MAINTENANCE_END = 0.5      # 00:30
DEPOSIT_RETRY_INTERVAL = 1800   # 30분 (초 단위)
TRADE_WINDOW_MINUTES = 15       # 매수 실행 허용 시간 범위 (분)

DATA_DIR = './data'
AUTH_FILE = os.path.join(DATA_DIR, 'auth.json')
ORDER_CONFIG_FILE = os.path.join(DATA_DIR, 'order_config.json')
BUY_MARK_PREFIX = 'buy_mark_'  # data/buy_mark_YYYY-MM-DD = 그날 매수를 시도함 (파일이 있으면 그날은 더 안 보낸다)
LOGIN_LOCK_SECONDS = 3600       # 로그인 10회 실패 잠금은 마지막 실패 1시간 뒤 풀린다

os.makedirs(DATA_DIR, exist_ok=True)


# --- 인증 / CSRF ---
_login_lock = threading.Lock()


def current_pw_tag():
    """비밀번호가 바뀌면 달라지는 값 - 세션에 넣어 두고 매 요청 비교 (바뀌면 옛 세션은 모두 끊긴다)"""
    return (load_auth().get('login_password_hash') or '')[-16:]


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('logged_in') or session.get('pw_tag') != current_pw_tag():
            session.clear()
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

def generate_csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(32)
    return session['csrf_token']

def require_csrf():
    token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken')
    if not token or token != session.get('csrf_token'):
        abort(403)

app.jinja_env.globals['csrf_token'] = generate_csrf_token


# --- Fernet 암호화 (API 키 보호) ---
_FERNET_FIELDS = {'access_key', 'secret_key', 'login_password'}

_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(_secret_key.encode()).digest()))

def load_auth():
    """auth.json 로드 후 민감 필드 복호화 (평문도 자동 처리 - 마이그레이션)"""
    data = load_json_safe(AUTH_FILE)
    for field in _FERNET_FIELDS:
        if field in data and data[field]:
            try:
                data[field] = _fernet.decrypt(data[field].encode()).decode()
            except (InvalidToken, Exception):
                if str(data[field]).startswith('gAAAA'):
                    # Fernet 암호문인데 풀리지 않음 = FLASK_SECRET_KEY 가 바뀌었다
                    logger.error(f"❌ {field} 복호화 실패 - .env 의 FLASK_SECRET_KEY 가 저장 당시와 다릅니다. .env 를 되돌리거나 /setup 에서 다시 입력하세요.")
                    # 쓰지는 않되 지우지도 않는다 (.env 를 되돌리면 다시 읽힌다)
                    data.setdefault('_undecryptable', {})[field] = data.pop(field)
                # 그 밖은 평문 그대로 유지 (첫 실행 시 마이그레이션)
    return data

def save_auth(data):
    """민감 필드 암호화 후 auth.json 저장"""
    encrypted = dict(data)
    unreadable = encrypted.pop('_undecryptable', {})
    for field in _FERNET_FIELDS:
        if field in encrypted and encrypted[field]:
            encrypted[field] = _fernet.encrypt(encrypted[field].encode()).decode()
    for field, raw in unreadable.items():
        encrypted.setdefault(field, raw)  # 새 값을 넣지 않았으면 못 읽은 암호문을 그대로 둔다 (다시 암호화하지 않음)
    with open(AUTH_FILE, 'w', encoding='utf-8') as file:
        json.dump(encrypted, file, indent=4, ensure_ascii=False)


# --- JSON 파일 안전 로드 헬퍼 ---
def load_json_safe(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# --- 설정 로드 ---
def get_login_password():
    """auth.json의 login_password를 우선 사용, 없으면 .env fallback"""
    return load_auth().get('login_password') or LOGIN_PASSWORD


def is_login_password_configured():
    """로그인 비밀번호 설정 여부 확인"""
    auth = load_auth()
    return bool(auth.get('login_password_hash') or auth.get('login_password') or LOGIN_PASSWORD)


def verify_login_password(input_password):
    """해시 우선 검증 + 레거시 평문 호환(성공 시 해시 마이그레이션)"""
    auth = load_auth()

    stored_hash = auth.get('login_password_hash')
    if stored_hash:
        try:
            return check_password_hash(stored_hash, input_password)
        except Exception:
            logger.error("login_password_hash 검증 실패", exc_info=True)
            return False

    legacy_pw = auth.get('login_password') or LOGIN_PASSWORD
    if not legacy_pw:
        return False

    if secrets.compare_digest(input_password, legacy_pw):
        if auth.get('login_password'):
            auth['login_password_hash'] = generate_password_hash(input_password)
            auth.pop('login_password', None)
            save_auth(auth)
            logger.info("✅ 로그인 비밀번호 해시 마이그레이션 완료")
        return True

    return False


def load_all_configs():
    conf = {**load_auth(), **load_json_safe(ORDER_CONFIG_FILE)}
    return conf if 'access_key' in conf else None


# --- API 헤더 생성 ---
def gen_headers(access, secret, query=None):
    payload = {
        'access_key': access, 
        'nonce': str(uuid.uuid4()), 
        'timestamp': round(time.time() * 1000)
    }
    if query:
        m = hashlib.sha512()
        m.update(query.encode('utf-8'))
        payload.update({
            'query_hash': m.hexdigest(), 
            'query_hash_alg': 'SHA512'
        })
    token = jwt.encode(payload, secret, algorithm='HS256')
    return {
        'Authorization': f'Bearer {token}', 
        'Content-Type': 'application/json'
    }


# --- 계좌 잔액 조회 ---
def get_current_krw_balance(access, secret):
    for attempt in range(3):
        try:
            url = "https://api.bithumb.com/v1/accounts"
            res = requests.get(url, headers=gen_headers(access, secret), timeout=10)
            if res.status_code == 200:
                for asset in res.json():
                    if asset.get('currency') == 'KRW':
                        return float(asset.get('balance', 0))
                return 0.0
            else:
                logger.warning(f"⚠️ 잔액 조회 API 응답 오류 ({res.status_code}): {res.text} (시도 {attempt+1}/3)")
        except Exception as e:
            logger.error(f"❌ 잔액 조회 통신 오류: {e} (시도 {attempt+1}/3)")
        time.sleep(2)
    return None  # 확인 불가 - 호출하는 쪽은 이번 회차를 건너뛴다


# --- 입금 가능 시간 확인 ---
def is_deposit_available(w_start, w_end):
    """
    입금 가능 시간 체크 (한국 시간 기준)
    - 허용: w_start ~ w_end
    - 제외: 은행 점검 시간 (23:30 ~ 00:30)
    """
    now = now_kst()  # 한국 시간 사용
    hour = now.hour + now.minute / 60.0
    
    # 은행 점검 시간 체크
    if BANK_MAINTENANCE_START <= hour or hour < BANK_MAINTENANCE_END:
        logger.info(f"⏳ 은행 점검 시간입니다 (23:30~00:30) [KST: {now.strftime('%H:%M')}]")
        return False
    
    # 영업 시간 체크
    if int(w_start) <= now.hour < int(w_end):
        return True
    
    logger.info(f"⏳ 입금 가능 시간이 아닙니다 ({w_start}시~{w_end}시) [KST: {now.strftime('%H:%M')}]")
    return False


# --- 입금 요청 ---
def check_and_deposit(access, secret, deposit_amount, w_start, w_end):
    """반환값: True(입금 요청 성공), False(입금 안 함 · 실패)"""
    if not is_deposit_available(w_start, w_end):
        return False  # 시간 조건 불일치
    try:
        deposit_body = {
            'amount': deposit_amount,
            'two_factor_type': 'kakao'
        }
        payload = urlencode(deposit_body)
        res = requests.post(
            "https://api.bithumb.com/v1/deposits/krw",
            headers=gen_headers(access, secret, payload),
            json=deposit_body,
            timeout=10
        )
        if res.status_code in [200, 201]:
            logger.info(f"✅ {deposit_amount}원 입금 요청 성공 (카카오 승인 대기)")
            return True
        logger.error(f"❌ 입금 요청 실패 ({res.status_code})")
        return False
    except Exception as e:
        logger.error(f"❌ 입금 요청 통신 오류: {e}")
        return False


# --- 매수 이력 확인 ---
def check_today_buy_history(access, secret):
    """반환값: True(오늘 매수 있음), False(없음), None(확인 불가 - 사면 안 됨)"""
    try:
        url = "https://api.bithumb.com/v1/orders"
        params = {'market': 'KRW-BTC', 'state': 'done'}
        q = urlencode(params)
        res = requests.get(f"{url}?{q}", headers=gen_headers(access, secret, q), timeout=5)
        if res.status_code == 200:
            today = now_kst().strftime('%Y-%m-%d')  # 한국 시간 사용
            for order in res.json():
                if order.get('side') == 'bid' and order.get('created_at', '').startswith(today):
                    return True
            return False
        logger.error(f"이력 확인 API 응답 오류 ({res.status_code})")
        return None
    except Exception as e:
        logger.error(f"이력 확인 오류: {e}")
        return None


# --- 그날 매수 시도 표시 (빗썸 이력과 별개인 두 번째 방어) ---
def today_str():
    return now_kst().strftime('%Y-%m-%d')

def _buy_mark_path(day=None):
    return os.path.join(DATA_DIR, BUY_MARK_PREFIX + (day or today_str()))

def buy_marked_today():
    try:
        return os.path.exists(_buy_mark_path())
    except OSError:
        return True  # 확인 못 하면 산 것으로 본다

def mark_buy_today():
    """오늘 표시를 만든다. 이미 있으면 False (O_EXCL - 두 곳이 동시에 와도 하나만 True)"""
    try:
        fd = os.open(_buy_mark_path(), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        return False
    for name in os.listdir(DATA_DIR):  # 지난 날 표시 정리
        if name.startswith(BUY_MARK_PREFIX) and name != BUY_MARK_PREFIX + today_str():
            try:
                os.remove(os.path.join(DATA_DIR, name))
            except OSError:
                pass
    return True

def clear_buy_mark():
    try:
        os.remove(_buy_mark_path())
    except FileNotFoundError:
        pass


# 매수 판단(표시 확인 → 이력 확인 → 표시 → 주문 → 거절 시 지움)은 이 잠금 안에서 한 번에 하나만
_buy_lock = threading.Lock()


# --- 매수 시간 윈도우 확인 ---
def is_in_trade_window(target_hour):
    """
    설정된 매수 시각의 허용 범위 내인지 확인 (한국 시간 기준)
    예: target_hour=9 → 09:00~09:15
    """
    now = now_kst()  # 한국 시간 사용
    return now.hour == target_hour and now.minute < TRADE_WINDOW_MINUTES


# --- 시장가 매수 실행 ---
def buy_btc_market(access, secret, order_price):
    """주문은 한 번만 보낸다(재시도하면 이미 체결된 주문을 한 번 더 살 수 있다).
    반환값: 'ok'(접수됨), 'rejected'(4xx - 빗썸이 거절, 체결 안 됨), 'unknown'(시간 초과 · 5xx - 체결 여부 모름)"""
    try:
        url = "https://api.bithumb.com/v1/orders"
        params = {
            'market': 'KRW-BTC',
            'side': 'bid',
            'price': str(int(order_price)),
            'ord_type': 'price'
        }
        q = urlencode(params)
        res = requests.post(url, headers=gen_headers(access, secret, q), json=params, timeout=15)
    except Exception as e:
        logger.error(f"⚠️ 매수 요청 중 예외 - 체결 여부를 빗썸에서 확인하세요: {e}")
        return 'unknown'

    if res.status_code in [200, 201]:
        logger.info(f"✅ 시장가 매수 주문 성공 | 금액: {int(order_price):,}원")
        return 'ok'

    try:
        error_msg = (res.json() or {}).get('error', {}).get('message', '')
    except ValueError:
        error_msg = ''
    if res.status_code in (400, 401, 403, 404, 422, 429):  # 빗썸이 받지 않은 것이 분명한 응답만 '거절'
        logger.error(f"❌ 매수 거절 ({res.status_code}) {error_msg}")
        return 'rejected'
    logger.error(f"⚠️ 매수 응답 오류 ({res.status_code}) - 체결 여부를 빗썸에서 확인하세요")
    return 'unknown'


# --- 스케줄러 ---
scheduler = BackgroundScheduler(timezone=KST)
last_deposit_attempt = now_kst() - datetime.timedelta(hours=1)


def auto_buy_once(acc, sec, order_price):
    """_buy_lock 을 잡은 상태에서 부른다"""
    if buy_marked_today():
        logger.info(f"⏭️ 오늘 이미 매수를 시도함 (표시 파일)")
        return
    bought = check_today_buy_history(acc, sec)
    if bought is None:
        logger.warning(f"⚠️ 오늘 매수 이력을 확인하지 못해 이번 회차는 사지 않습니다")
        return
    if bought:
        mark_buy_today()
        logger.info(f"⏭️ 오늘 이미 매수 완료")
        return

    logger.info(f"✅ 오늘 매수 이력 없음")
    logger.info(f"🚀 BTC 매수 시작! ({order_price:,}원)")
    if not mark_buy_today():  # 보내기 전에 표시 - 응답을 못 받아도 다시 사지 않는다
        logger.info(f"⏭️ 다른 곳에서 먼저 매수를 시작함")
        return
    result = buy_btc_market(acc, sec, order_price)

    if result == 'ok':
        logger.info(f"🎉 매수 완료!")
    elif result == 'rejected':
        clear_buy_mark()  # 빗썸이 거절 = 체결 안 됨 → 창 안에서 다시 시도해도 된다
        logger.error(f"❌ 매수 거절 - 다음 회차에 다시 시도")
    else:
        logger.error(f"❌ 매수 결과 확인 불가 - 오늘은 더 사지 않습니다")


def execute_trading_bot():
    """
    DCA 트레이딩 봇 메인 로직 (한국 시간 기준)
    """
    start_time = time.time()  # 실행 시간 측정 시작
    
    try:
        global last_deposit_attempt
        now = now_kst()
        
        logger.info(f"🔄 봇 실행 [KST: {now.strftime('%H:%M:%S')}]")
        
        # === 설정 로드 ===
        conf = load_all_configs()
        if not conf:
            logger.error("❌ 설정 파일 없음 - /setup에서 설정 필요")
            return
        
        acc = conf.get('access_key')
        sec = conf.get('secret_key')
        order_price = int(conf.get('order_price') or 5000)  # None 처리
        _tt = conf.get('trade_time')
        target_hour = 9 if _tt in (None, '') else int(_tt)  # 0시도 0시로
        
        logger.info(f"🤖 목표시각: {target_hour}시 | 매수금액: {order_price:,}원")
        
        # === STEP 1: 잔액 확인 ===
        balance = get_current_krw_balance(acc, sec)
        required_balance = order_price + TRADING_FEE

        if balance is None:
            logger.warning("⚠️ 잔액을 확인하지 못해 이번 회차는 건너뜁니다 (입금 · 매수 안 함)")
            return

        logger.info(f"💰 현재 잔액: {balance:,.0f}원 | 필요 금액: {required_balance:,}원")
        
        # 잔액 부족
        if balance < required_balance:
            logger.warning(f"⚠️ 잔액 부족! (부족: {required_balance - balance:,.0f}원)")
            
            time_diff = (now - last_deposit_attempt).total_seconds()
            time_since_minutes = time_diff / 60
            
            logger.debug(f"📊 마지막 입금 시도: {time_since_minutes:.1f}분 전")
            
            # 30분 경과 체크
            if time_diff >= DEPOSIT_RETRY_INTERVAL:
                logger.info(f"💳 입금 조건 충족! (마지막 시도 후 {time_since_minutes:.1f}분 경과)")
                
                # 입금 시도
                deposit_amount = int(conf.get('deposit_amount') or 10000)  # None 처리
                w_start = conf.get('weekday_start') or 9  # None 처리
                w_end = conf.get('weekday_end') or 23  # None 처리
                
                logger.info(f"💳 입금 요청: {deposit_amount:,}원")

                if is_deposit_available(w_start, w_end):
                    last_deposit_attempt = now  # 성공 · 실패와 상관없이 시도 시각을 남긴다 (실패 시 매분 재요청 방지)
                success = check_and_deposit(acc, sec, deposit_amount, w_start, w_end)

                if success:
                    next_time = (now + datetime.timedelta(seconds=DEPOSIT_RETRY_INTERVAL)).strftime('%H:%M')
                    logger.info(f"✅ 입금 요청 완료 | 다음 시도: {next_time}")
                else:
                    logger.warning(f"⚠️ 입금 실패 또는 시간 불일치")
            else:
                remaining = (DEPOSIT_RETRY_INTERVAL - time_diff) / 60
                logger.debug(f"⏳ 입금 대기 중... (다음 시도까지 {remaining:.0f}분)")
            
            return  # 잔액 부족 시 여기서 종료
        
        # === 잔액 충분 ===
        logger.info(f"✅ 잔액 충분!")
        
        # === STEP 2: 매수 시간 확인 ===
        if not is_in_trade_window(target_hour):
            logger.info(f"⏰ 매수 시간 아님 (목표: {target_hour}:00~{target_hour}:{TRADE_WINDOW_MINUTES})")
            return
        
        logger.info(f"✅ 매수 시간 범위 내!")
        
        # === STEP 3-4: 오늘 이력 확인 후 매수 (잠금 안에서) ===
        with _buy_lock:
            auto_buy_once(acc, sec, order_price)

    except Exception as e:
        logger.error(f"봇 예외 발생: {e}", exc_info=True)
    
    finally:
        # 실행 시간 측정
        elapsed = time.time() - start_time
        if elapsed > 50:  # 50초 이상 걸리면 경고
            logger.warning(f"⏱️ 봇 실행 시간 경고: {elapsed:.2f}초 (다음 실행 놓칠 수 있음)")
        else:
            logger.debug(f"⏱️ 봇 실행 완료: {elapsed:.2f}초")


def start_bot():
    """스케줄러 시작 - 1분마다 실행 (KST 시간대)"""
    # DCA 봇 (1분마다)
    scheduler.add_job(
        execute_trading_bot, 
        'interval', 
        minutes=1, 
        id='btc_dca_bot', 
        replace_existing=True,
        coalesce=False,  # 각 작업을 독립적으로 실행
        max_instances=1,  # 동시에 1개만 실행 (중복 실행 방지)
        misfire_grace_time=30  # 30초 이내 지연은 허용
    )
    
    # MVRV Z-Score 업데이트 (1시간마다)
    scheduler.add_job(
        fetch_mvrv_zscore,
        'interval',
        hours=1,
        id='mvrv_updater',
        replace_existing=True,
        coalesce=False,
        max_instances=1
    )
    
    # 즉시 한 번 실행 (초기 데이터 로드)
    fetch_mvrv_zscore()
    
    scheduler.start()
    logger.info("✅ DCA 트레이딩 스케줄러 가동 (1분 주기, KST 시간대)")
    logger.info("✅ MVRV Z-Score 업데이트 스케줄러 가동 (1시간 주기)")


# --- 즉시 입금 기능 ---
@app.route('/deposit_now', methods=['POST'])
@login_required
def deposit_now():
    """즉시 입금 요청 (수동)"""
    require_csrf()
    try:
        global last_deposit_attempt
        
        config = load_all_configs()
        if not config:
            return jsonify({"success": False, "message": "설정 정보 없음"})
        
        access = config['access_key']
        secret = config['secret_key']
        deposit_amount = int(config.get('deposit_amount') or 10000)  # None 처리
        w_start = config.get('weekday_start') or 9  # None 처리
        w_end = config.get('weekday_end') or 23  # None 처리
        
        success = check_and_deposit(access, secret, deposit_amount, w_start, w_end)

        if success:
            last_deposit_attempt = now_kst()
            logger.info(f"💳 수동 입금 완료 - 다음 자동 입금: {(now_kst() + datetime.timedelta(seconds=DEPOSIT_RETRY_INTERVAL)).strftime('%H:%M')}")

        return jsonify({
            "success": success,
            "message": f"{deposit_amount:,}원 입금 요청 완료 (카카오 승인 필요)" if success else ("입금 요청 실패 - 로그를 확인하세요" if is_deposit_available(w_start, w_end) else "입금 가능 시간이 아니거나 은행 점검 시간입니다")
        })
            
    except Exception as e:
        logger.error(f"즉시 입금 오류: {e}")
        return jsonify({"success": False, "message": "서버 오류가 발생했습니다."})


# --- 라우팅 ---
@app.route('/')
@login_required
def index():
    config = load_all_configs()
    if not config:
        return redirect(url_for('setup'))
    data, history = get_dashboard_data(config)
    return render_template('index.html', data=data, history=history, config=config)


@app.route('/verify_api', methods=['POST'])
@login_required
def verify_api():
    """입력된 키 검증 및 성공 시 자동 저장"""
    require_csrf()
    try:
        data = request.get_json() or {}
        access_key = data.get('access_key', '').strip()
        secret_key = data.get('secret_key', '').strip()

        # 1. 입력된 키가 없으면 기존 파일에서 로드 시도
        if not access_key or not secret_key:
            config = load_all_configs()
            if config and config.get('access_key') and config.get('secret_key'):
                access_key = config['access_key']
                secret_key = config['secret_key']
            else:
                return jsonify({"success": False, "message": "키를 입력해주거나 먼저 저장해주세요."})

        # 2. 빗썸 API로 키 유효성 확인
        url = "https://api.bithumb.com/v1/accounts"
        headers = gen_headers(access_key, secret_key)
        response = requests.get(url, headers=headers, timeout=5)

        if response.status_code == 200:
            # 3. 검증 성공 시, 해당 키를 auth.json에 암호화하여 저장
            auth_data = load_auth()
            auth_data["access_key"] = access_key
            auth_data["secret_key"] = secret_key
            save_auth(auth_data)

            logger.info("✅ API 검증 성공 및 키 암호화 저장 완료")
            return jsonify({"success": True, "message": "API 연결 성공 및 키가 안전하게 저장되었습니다."})

        else:
            # 인증 실패 상세 사유 반환
            error_msg = response.json().get('error', {}).get('message', '인증 실패')
            return jsonify({"success": False, "message": f"실패: {error_msg}"})

    except Exception as e:
        logger.error(f"API 검증/저장 중 오류: {e}")
        return jsonify({"success": False, "message": f"시스템 오류: {str(e)}"})


@app.route('/buy_now', methods=['POST'])
@login_required
def buynow():
    require_csrf()
    try:
        config = load_all_configs()
        access = config.get('access_key')
        secret = config.get('secret_key')

        try:
            order_price = int(config.get('order_price') or 0)
        except (ValueError, TypeError):
            order_price = 0
        if order_price < 5000:
            return jsonify({"status": "error"})

        if not access or not secret:
            logger.error("API 키 미설정 상태에서 매수 시도됨")
            return jsonify({"status": "error"})

        with _buy_lock:
            if buy_marked_today():
                # 오늘 이미 샀거나, 보냈는데 결과를 모르는 주문이 있다 → 버튼으로는 더 보내지 않는다
                return jsonify({"status": "already"})

            balance = get_current_krw_balance(access, secret)
            if balance is None:
                return jsonify({"status": "error"})
            logger.info(f"매수 시도 - 현재 잔액: {balance:,.0f}원 | 매수 설정액: {order_price:,.0f}원")

            required_balance = order_price + TRADING_FEE
            if balance < required_balance:
                logger.warning(
                    f"잔액 부족으로 매수 취소 (잔액: {balance:,.0f}원 | 필요: {required_balance:,.0f}원)"
                )
                return jsonify({"status": "balance_low"})

            if not mark_buy_today():  # 보내기 전에 표시 (오늘 자동 매수 · 버튼 재클릭 모두 막는다)
                return jsonify({"status": "already"})
            result = buy_btc_market(access, secret, order_price)

            if result == 'ok':
                logger.info(f"✅ 즉시 매수 완료: {order_price:,.0f}원")
                return jsonify({"status": "ok"})
            if result == 'rejected':
                clear_buy_mark()
                logger.error("❌ 즉시 매수 거절")
                return jsonify({"status": "fail"})
            logger.error("❌ 즉시 매수 결과 확인 불가")
            return jsonify({"status": "unknown"})

    except Exception as e:
        logger.error(f"⚠️ buynow 함수 내부 오류: {str(e)}")
        return jsonify({"status": "error"})


def get_dashboard_data(conf=None):
    if conf is None:
        conf = load_all_configs()
    if not conf:
        return {}, []
    
    try:
        acc, sec = conf['access_key'], conf['secret_key']
        headers = gen_headers(acc, sec)

        # API 키 마스킹
        raw_access = conf.get('access_key', '')
        masked_access = f"{raw_access[:4]}****{raw_access[-4:]}" if len(raw_access) > 8 else "****"

        # API 만료일 확인
        api_expiry = conf.get('api_expiry', '2099-12-31')
        expiry_date = datetime.datetime.strptime(api_expiry, '%Y-%m-%d').date()
        days_left = (expiry_date - now_kst().date()).days  # 한국 시간 기준
        is_expired = days_left <= 0

        # 잔액 / 현재가 / 이력 병렬 조회
        q = urlencode({'market': 'KRW-BTC', 'state': 'done', 'side': 'bid', 'limit': 50})
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_acc = pool.submit(requests.get, "https://api.bithumb.com/v1/accounts",
                                headers=headers, timeout=5)
            f_ticker = pool.submit(requests.get, "https://api.bithumb.com/public/ticker/BTC_KRW",
                                   timeout=5)
            f_hist = pool.submit(requests.get, f"https://api.bithumb.com/v1/orders?{q}",
                                 headers=gen_headers(acc, sec, q), timeout=5)
        res, ticker_res, h_res = f_acc.result(), f_ticker.result(), f_hist.result()

        krw_v, btc_v = 0.0, 0.0
        if res.status_code != 200:
            # 키가 틀렸거나 허용 IP 가 아니면 0원이 아니라 '확인 불가'로 보여 준다
            raise RuntimeError(f"잔액 조회 실패 HTTP {res.status_code}: {res.text[:200]}")
        for a in res.json():
            if a['currency'] == 'KRW':
                krw_v = float(a.get('balance', 0)) + float(a.get('locked', 0))
            elif a['currency'] == 'BTC':
                btc_v = float(a.get('balance', 0)) + float(a.get('locked', 0))

        ticker = ticker_res.json()
        price_v = float(ticker['data']['closing_price']) if ticker.get('status') == '0000' else 0.0

        history_list = []
        today_done = False
        today_str = now_kst().strftime('%Y-%m-%d')  # 한국 시간 기준

        if h_res.status_code == 200:
            for h in h_res.json():
                if h.get('side') != 'bid':
                    continue

                vol = float(h.get('executed_volume') or h.get('volume') or 0)
                if vol <= 0: 
                    continue

                if h.get('ord_type') == 'price':
                    funds = float(h.get('price') or 0)
                else:
                    funds = float(h.get('price') or 0) * vol

                avg_p = funds / vol
                order_date = h['created_at'].replace('T', ' ')[:16]

                # 오늘 매수 여부 체크
                if h['created_at'].startswith(today_str):
                    today_done = True

                history_list.append({
                    "date": order_date,
                    "price": "{:,.0f}".format(avg_p),
                    "amount": "{:.8f}".format(vol),
                    "total": "{:,.0f}".format(funds)
                })

        if buy_marked_today():
            today_done = True

        # MVRV Z-Score 데이터 가져오기
        mvrv = get_mvrv_data()
        
        data = {
            "krw": "{:,.0f}".format(krw_v),
            "btc": "{:.7f}".format(btc_v),
            "price": "{:,.0f}".format(price_v),
            "total": "{:,.0f}".format(krw_v + (btc_v * price_v)),
            "today_done": today_done,
            "masked_access": masked_access,
            "api_expiry": api_expiry,
            "days_left": days_left,
            "is_expired": is_expired,
            "mvrv_zscore": mvrv["zscore"],
            "mvrv_date": mvrv["date"],
            "mvrv_last_update": mvrv["last_update"]
        }
        return data, history_list
        
    except Exception as e:
        logger.error(f"데이터 조회 중 예외 발생: {e}")
        raw = conf.get('access_key', '')
        return {"krw": "확인 불가", "btc": "-", "total": "확인 불가", "today_done": buy_marked_today(),
                "masked_access": f"{raw[:4]}****{raw[-4:]}" if len(raw) > 8 else "****",
                "api_expiry": conf.get('api_expiry'), "days_left": None, "is_expired": False,
                "mvrv_zscore": None}, []


@app.route('/setup')
@login_required
def setup():
    return render_template('setup.html', config={**load_auth(), **load_json_safe(ORDER_CONFIG_FILE)})


@app.route('/save_config', methods=['POST'])
@login_required
def save_config():
    """API 키 및 매매 설정 저장 로직 수정"""
    require_csrf()
    try:
        # 1. API 키 (auth.json) 처리 — 복호화해서 로드
        auth_data = load_auth()

        # 폼 데이터 가져오기 (setup.html의 input name과 일치해야 함)
        access = request.form.get('access_key', '').strip()
        secret = request.form.get('secret_key', '').strip()
        expiry = request.form.get('api_expiry', '').strip()

        # 값이 입력된 경우에만 업데이트 (기존 값 유지 로직)
        if access:
            auth_data["access_key"] = access
        if secret:
            auth_data["secret_key"] = secret
        if expiry:
            auth_data["api_expiry"] = expiry

        new_pw = request.form.get('new_password', '').strip()
        confirm_pw = request.form.get('confirm_password', '').strip()
        if new_pw:
            if len(new_pw) < 8:
                return "패스워드는 최소 8자리 이상이어야 합니다.", 400
            if new_pw != confirm_pw:
                return "패스워드가 일치하지 않습니다.", 400
            auth_data["login_password_hash"] = generate_password_hash(new_pw)
            auth_data.pop("login_password", None)
            session['pw_tag'] = auth_data["login_password_hash"][-16:]  # 바꾼 사람의 세션은 유지, 나머지는 끊긴다

        # 암호화하여 저장
        if auth_data:
            save_auth(auth_data)

        # 2. 매매 설정 (order_config.json) 처리
        order_data = load_json_safe(ORDER_CONFIG_FILE)

        # 설정값 업데이트 (입력값 검증 포함)
        order_raw = request.form.get('order_price')
        deposit_raw = request.form.get('deposit_amount')
        trade_time_raw = request.form.get('trade_time')

        order_parsed = parse_optional_int(order_raw)
        deposit_parsed = parse_optional_int(deposit_raw)
        trade_time_parsed = parse_optional_int(trade_time_raw)

        if order_raw and order_parsed is None:
            return "1회 매수 금액은 숫자만 입력하세요.", 400
        if deposit_raw and deposit_parsed is None:
            return "자동 입금 금액은 숫자만 입력하세요.", 400
        if trade_time_raw and trade_time_parsed is None:
            return "거래 실행 시간 값이 올바르지 않습니다.", 400

        order_price_val = max(
            5000,
            order_parsed if order_parsed is not None else int(order_data.get('order_price', 5000))
        )
        deposit_amount_val = max(
            10000,
            deposit_parsed if deposit_parsed is not None else int(order_data.get('deposit_amount', 10000))
        )
        trade_time_val = trade_time_parsed if trade_time_parsed is not None else int(order_data.get('trade_time', 9))
        if not 0 <= trade_time_val <= 23:
            trade_time_val = 9

        order_data.update({
            "order_price": order_price_val,
            "deposit_amount": deposit_amount_val,
            "trade_time": trade_time_val,
            "weekday_start": order_data.get('weekday_start', 9),   # 화면에 없는 값 - 폼에서 받지 않는다
            "weekday_end": order_data.get('weekday_end', 23),
            "updated_at": now_kst().strftime('%Y-%m-%d %H:%M:%S')
        })

        with open(ORDER_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(order_data, f, indent=4, ensure_ascii=False)

        logger.info(f"✅ 설정 저장 성공 | API Key: {'새로 입력' if access else '기존 유지'}")

        if not scheduler.running:
            start_bot()

        return redirect(url_for('index'))

    except Exception as e:
        logger.error(f"❌ 설정 저장 중 오류 발생: {str(e)}", exc_info=True)
        return "설정 저장 중 오류가 발생했습니다.", 500


# --- 로그인 잠금 관리 ---
LOCK_FILE = os.path.join(DATA_DIR, 'login_lock.json')

def get_login_lock():
    """로그인 실패 횟수 (마지막 실패 LOGIN_LOCK_SECONDS 뒤에는 0)"""
    data = load_json_safe(LOCK_FILE)
    if time.time() - float(data.get('updated_at', 0)) > LOGIN_LOCK_SECONDS:
        return 0
    return data.get('attempts', 0)

def record_login_failure():
    """실패 횟수 증가"""
    attempts = get_login_lock() + 1
    with open(LOCK_FILE, 'w') as f:
        json.dump({'attempts': attempts, 'updated_at': time.time()}, f)
    return attempts

def reset_login_lock():
    """실패 횟수 초기화"""
    try:
        os.remove(LOCK_FILE)
    except FileNotFoundError:
        pass


def parse_optional_int(raw_value):
    """빈 값은 None, 숫자 형식이면 int, 아니면 None 반환"""
    if raw_value is None:
        return None

    value = str(raw_value).strip()
    if value == '':
        return None

    try:
        return int(value.replace(',', ''))
    except (TypeError, ValueError):
        return None


@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('logged_in'):
        return redirect(url_for('index'))
    
    error = None
    attempts = get_login_lock()
    
    if attempts >= 10:
        error = "비밀번호 10회 실패로 1시간 잠금되었습니다. 비밀번호를 잊었으면 서버에서 reset_password.py 를 실행하세요."
        # GET 요청이라도 잠금 상태면 에러 표시를 위해 아래 렌더링으로 이동
        if request.method == 'POST':
            return render_template('login.html', error=error)

    if request.method == 'POST':
        require_csrf()
        input_pw = request.form.get('password', '')

        if not is_login_password_configured():
            logger.error("LOGIN_PASSWORD가 설정되지 않았습니다.")
            return render_template('login.html', error='서버 설정 오류입니다.')

        with _login_lock:  # 동시 요청도 한 번에 하나씩 - 실패 횟수를 먼저 올리고 확인한다
            if get_login_lock() >= 10:
                return render_template('login.html', error="비밀번호 10회 실패로 1시간 잠금되었습니다. 비밀번호를 잊었으면 서버에서 reset_password.py 를 실행하세요.")
            new_attempts = record_login_failure()
            ok = verify_login_password(input_pw)
            if ok:
                reset_login_lock()
        if ok:
            session.clear()
            session['logged_in'] = True
            session['pw_tag'] = current_pw_tag()
            session.permanent = False
            return redirect(url_for('index'))
        else:
            if new_attempts >= 10:
                error = "10회 실패로 1시간 잠금되었습니다. 비밀번호를 잊었으면 서버에서 reset_password.py 를 실행하세요."
            else:
                error = f"비밀번호가 올바르지 않습니다. (실패: {new_attempts}/10)"
                
    return render_template('login.html', error=error)


@app.route('/logout', methods=['POST'])
@login_required
def logout():
    require_csrf()
    session.clear()
    return redirect(url_for('login'))


if __name__ == "__main__":
    if load_all_configs():
        start_bot()
        logger.info("🚀 BTC DCA Bot 시작")
    else:
        logger.warning("⚠️ 초기 설정 필요 - /setup 접속")

    port = int(os.getenv('APP_PORT', 5000))
    host = os.getenv('APP_HOST', '127.0.0.1')
    app.run(host=host, port=port, debug=False)
