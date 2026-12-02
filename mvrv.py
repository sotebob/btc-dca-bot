"""
MVRV Z-Score 데이터 수집 모듈

Bitcoin MVRV Z-Score를 가져와 대시보드에 숫자로만 표시합니다 (매수 판단에 쓰지 않음).
"""

import requests
import logging
import json
import os
from datetime import datetime

logger = logging.getLogger('BTC_DCA_BOT')

# API 설정
API_URL = "https://bitcoin-data.com/api/v1/mvrv-zscore/last"
HEADERS = {'User-Agent': 'Mozilla/5.0'}

# 데이터 저장 파일
DATA_DIR = "./data"
MVRV_FILE = os.path.join(DATA_DIR, "mvrv_data.json")

# MVRV Z-Score 전역 데이터
mvrv_data = {
    "zscore": None,
    "date": None,
    "last_update": None,
    "status": None
}


def load_mvrv_data():
    """파일에서 MVRV 데이터 로드"""
    global mvrv_data
    
    try:
        with open(MVRV_FILE, 'r', encoding='utf-8') as f:
            mvrv_data = json.load(f)
            logger.info(f"📂 MVRV 데이터 로드 성공: {mvrv_data.get('zscore')}")
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.error(f"❌ MVRV 데이터 로드 실패: {e}")


def save_mvrv_data():
    """파일에 MVRV 데이터 저장"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(MVRV_FILE, 'w', encoding='utf-8') as f:
            json.dump(mvrv_data, f, indent=4, ensure_ascii=False)
        logger.info(f"💾 MVRV 데이터 저장 완료")
    except Exception as e:
        logger.error(f"❌ MVRV 데이터 저장 실패: {e}")


def fetch_mvrv_zscore():
    """
    MVRV Z-Score API에서 데이터 가져오기
    
    Returns:
        dict: mvrv_data (zscore, date, last_update, status)
    """
    global mvrv_data
    
    try:
        response = requests.get(API_URL, headers=HEADERS, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        
        if data and "mvrvZscore" in data:
            zscore_str = data.get("mvrvZscore")
            timestamp = data.get("d")
            
            if zscore_str is not None:
                zscore = float(zscore_str)
                
                # 매수 · 매도 신호로 읽히는 상태 이름은 붙이지 않는다 (숫자만 표시, 매수 판단에 쓰지 않음)
                status = None

                # 데이터 업데이트
                mvrv_data = {
                    "zscore": zscore,
                    "date": timestamp,
                    "last_update": datetime.now().strftime('%Y-%m-%d %H:%M'),
                    "status": status
                }
                
                # 파일에 저장
                save_mvrv_data()
                
                logger.info(f"📊 MVRV Z-Score 업데이트: {zscore:.4f}")
                return mvrv_data
                
            else:
                logger.warning("⚠️ MVRV Z-Score 데이터가 null입니다")
                return mvrv_data
        else:
            logger.error("❌ MVRV Z-Score 데이터 형식 오류")
            return mvrv_data
            
    except requests.RequestException as e:
        logger.error(f"❌ MVRV Z-Score API 오류: {e}")
        return mvrv_data
    except Exception as e:
        logger.error(f"⚠️ MVRV Z-Score 처리 오류: {e}")
        return mvrv_data


def get_mvrv_data():
    """
    현재 MVRV Z-Score 데이터 반환 (메모리 캐시 사용)

    Returns:
        dict: mvrv_data
    """
    return mvrv_data


# 모듈 로드 시 데이터 로드
load_mvrv_data()


if __name__ == "__main__":
    # 테스트 코드
    print("MVRV Z-Score 테스트")
    result = fetch_mvrv_zscore()
    print(f"결과: {result}")

