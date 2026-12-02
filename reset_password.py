"""로그인 비밀번호 재설정 + 로그인 잠금 해제 (서버 안에서만 실행).

  docker compose exec btc-dca python reset_password.py
  (도커 없이 직접 실행했다면: python reset_password.py)

웹에서 하던 「빗썸 입금 금액으로 복구」는 로그인 없이 누구나 누를 수 있어 뺐다.
서버에 들어올 수 있는 사람 = 주인이라는 전제로 여기서만 바꾼다.
"""
import getpass, json, os, sys
from werkzeug.security import generate_password_hash

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from app import load_auth, save_auth, reset_login_lock  # noqa: E402

pw = getpass.getpass("새 비밀번호 (8자 이상): ")
if len(pw) < 8:
    sys.exit("8자 이상이어야 합니다.")
if pw != getpass.getpass("한 번 더: "):
    sys.exit("두 번 입력한 값이 다릅니다.")
auth = load_auth()
auth["login_password_hash"] = generate_password_hash(pw)
auth.pop("login_password", None)
save_auth(auth)
reset_login_lock()
print("비밀번호를 바꾸고 로그인 잠금을 풀었습니다.")
