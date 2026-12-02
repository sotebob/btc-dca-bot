/**
 * BTC DCA Bot 통합 JavaScript
 * 최적화 버전 - 감정 배제, 명확한 피드백
 */

function getCsrfToken() {
    return document.querySelector('meta[name="csrf-token"]')?.content || '';
}

/**
 * 1. 매수 내역 더보기 토글
 */
function toggleHistory(extraCount) {
    const extras = document.querySelectorAll('.history-extra');
    const btn = document.querySelector('.history-more-btn');
    const isHidden = extras.length > 0 && extras[0].style.display !== 'table-row';
    extras.forEach(r => r.style.display = isHidden ? 'table-row' : 'none');
    btn.textContent = isHidden ? '▲ 접기' : `▼ 더보기 (${extraCount}개)`;
}

/**
 * 2. 모달 제어
 */
function openModal(id) {
    const modal = document.getElementById(id);
    if (modal) {
        modal.style.display = 'flex';
        document.body.style.overflow = 'hidden';
    }
}

function closeModal() {
    const modals = document.querySelectorAll('.modal');
    modals.forEach(modal => {
        modal.style.display = 'none';
    });
    document.body.style.overflow = 'auto';
}

// 외부 영역 클릭 시 모달 닫기
window.addEventListener('click', function(e) {
    if (e.target.classList.contains('modal')) {
        closeModal();
    }
});

/**
 * 2. 금액 증감 버튼 (+/- 버튼)
 */
function changeVal(dispId, rawId, korId, delta) {
    const rawInput = document.getElementById(rawId);
    const dispInput = document.getElementById(dispId);
    if (!rawInput || !dispInput) return;

    let val = parseInt(rawInput.value) || 0;
    val += delta;

    // 최소 금액 정책
    if (rawId.includes('order_price') && val < 5000) val = 5000;
    if (rawId.includes('deposit_amount') && val < 10000) val = 10000;
    if (val < 0) val = 0;

    rawInput.value = val;
    dispInput.value = val.toLocaleString();
    updateKor(val, korId);
}

/**
 * 3. 수동 입력 시 포맷팅
 */
function formatInput(el, rawId, korId) {
    let val = el.value.replace(/[^0-9]/g, '');
    const rawInput = document.getElementById(rawId);

    if (val === '') val = '0';
    const num = parseInt(val);

    if (rawInput) rawInput.value = num;
    el.value = num.toLocaleString();
    updateKor(num, korId);
}

/**
 * 4. 한글 금액 단위 표기
 */
function updateKor(num, korId) {
    const korEl = document.getElementById(korId);
    if (!korEl) return;

    if (num >= 10000) {
        const man = Math.floor(num / 10000);
        const won = num % 10000;
        korEl.innerText = won === 0 
            ? `현재: ${man}만원` 
            : `현재: ${man}만 ${won.toLocaleString()}원`;
    } else {
        korEl.innerText = `현재: ${num.toLocaleString()}원`;
    }
}

/**
 * 5. 설정 저장 전 유효성 검사
 */
function validateConfig() {
    const opRaw = document.querySelector('input[name="order_price"]');
    const daRaw = document.querySelector('input[name="deposit_amount"]');

    const op = opRaw ? parseInt(opRaw.value) : 0;
    const da = daRaw ? parseInt(daRaw.value) : 0;

    if (op < 5000) {
        alert("❌ 1회 매수 금액은 최소 5,000원 이상이어야 합니다.");
        return false;
    }
    if (da < 10000) {
        alert("❌ 자동 입금 금액은 최소 10,000원 이상이어야 합니다.");
        return false;
    }
    if (da < op + 1000) {
        if (!confirm(`⚠️ 입금 금액이 매수 금액 + 수수료(1000원)보다 적습니다.\n권장: ${(op + 1000).toLocaleString()}원 이상\n\n계속 진행하시겠습니까?`)) {
            return false;
        }
    }
    const newPw = document.getElementById('new_password');
    const confirmPw = document.getElementById('confirm_password');
    if (newPw && confirmPw && newPw.value) {
        if (newPw.value.length < 8) {
            alert("❌ 패스워드는 최소 8자리 이상이어야 합니다.");
            newPw.focus();
            return false;
        }
        if (newPw.value !== confirmPw.value) {
            alert("❌ 새 패스워드가 일치하지 않습니다.");
            confirmPw.focus();
            return false;
        }
    }
    return true;
}

/**
 * 6. API 키 검증 (수정 버전)
 */
async function checkAPI(event) {
    // 1. 페이지 새로고침 방지
    if (event) {
        event.preventDefault();
        event.stopPropagation();
    }

    const api_key_el = document.getElementById('access_key');
    const secret_key_el = document.getElementById('secret_key');

    if (!api_key_el || !secret_key_el) {
        console.error("입력 필드를 찾을 수 없습니다.");
        return;
    }

    const access = api_key_el.value.trim();
    const secret = secret_key_el.value.trim();

    // 2. 버튼 상태 제어 (오류 방지)
    const btn = event ? event.target : document.querySelector('.btn-orange');
    const originalText = btn.innerText;
    btn.disabled = true;
    btn.innerText = '검증 중...';

    try {
        const response = await fetch('/verify_api', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
            body: JSON.stringify({
                access_key: access,
                secret_key: secret
            })
        });

        const result = await response.json();

        if (result.success) {
            alert("✅ " + result.message);
            // 성공 시에도 새로고침(location.reload) 하지 않음!
        } else {
            alert("❌ " + result.message);
        }
    } catch (error) {
        console.error('API 검증 오류:', error);
        alert("⚠️ 서버 통신 중 오류가 발생했습니다.");
    } finally {
        btn.disabled = false;
        btn.innerText = originalText;
    }
}

/**
 * 7. 즉시 매수 기능
 */
async function buynow(event) {
    if (!confirm("🚀 지금 즉시 비트코인을 매수하시겠습니까?\n\n설정된 금액으로 시장가 매수가 실행됩니다.")) {
        return;
    }

    // 버튼 비활성화
    const buyBtn = event.target;
    const originalText = buyBtn.innerText;
    buyBtn.disabled = true;
    buyBtn.innerText = '매수 중...';

    try {
        const response = await fetch('/buy_now', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() }
        });

        const result = await response.json();

        switch(result.status) {
            case "ok":
                alert("✅ 비트코인 즉시 매수 완료\n\n잠시 후 대시보드가 업데이트됩니다.");
                setTimeout(() => location.reload(), 1000);
                break;
            case "balance_low":
                alert("❌ 잔액 부족\n\n원화 잔고를 확인해주세요.\n필요 금액 = 매수 금액 + 수수료(1,000원)");
                break;
            case "error":
                alert("❌ 시스템 오류\n\n로그를 확인하거나 관리자에게 문의하세요.");
                break;
            case "fail":
                alert("❌ 빗썸이 주문을 거절했습니다\n\nAPI 권한 · 잔액을 확인하세요.");
                break;
            case "unknown":
                alert("⚠️ 주문 결과를 받지 못했습니다\n\n체결됐을 수 있습니다. 빗썸 앱에서 체결 내역을 먼저 확인하세요.\n오늘은 버튼으로 다시 보내지 않습니다.");
                break;
            case "already":
                alert("⏭️ 오늘은 이미 매수했거나 결과를 모르는 주문이 있습니다\n\n더 사려면 빗썸 앱에서 직접 하세요.");
                break;
            default:
                alert("⚠️ 알 수 없는 응답: " + result.status);
        }
    } catch (error) {
        console.error('매수 오류:', error);
        alert("⚠️ 서버와 통신 중 오류가 발생했습니다.\n네트워크 연결을 확인해주세요.");
    } finally {
        buyBtn.disabled = false;
        buyBtn.innerText = originalText;
    }
}

/**
 * 8. 즉시 입금 기능
 */
async function depositNow(event) {
    if (!confirm("💳 지금 즉시 입금을 요청하시겠습니까?\n\n입금 가능 시간: 09:00~23:00 (점검시간 제외)\n카카오 알림으로 최종 승인이 필요합니다.")) {
        return;
    }

    // 버튼 비활성화
    const depBtn = event.target;
    const originalText = depBtn.innerText;
    depBtn.disabled = true;
    depBtn.innerText = '입금 요청 중...';

    try {
        const response = await fetch('/deposit_now', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() }
        });

        const result = await response.json();

        if (result.success) {
            alert("✅ 입금 요청 완료\n\n" + result.message + "\n\n카카오 알림을 확인하여 최종 승인해주세요.");
        } else {
            alert("❌ 입금 요청 실패\n\n" + result.message);
        }
    } catch (error) {
        console.error('입금 오류:', error);
        alert("⚠️ 서버와 통신 중 오류가 발생했습니다.");
    } finally {
        depBtn.disabled = false;
        depBtn.innerText = originalText;
    }
}

/**
 * 9. 페이지 로드 시 초기화
 */
window.addEventListener('load', function() {
    // URL 파라미터 체크 (저장 완료 알림)
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get('save') === 'success') {
        alert('✅ 설정이 저장되었습니다.\n봇이 정상 가동 중입니다.');
        window.history.replaceState({}, '', window.location.pathname);
    }

    // 금액 입력 필드 초기화
    const configs = [
        { raw: 'order_price_raw', disp: 'order_price_display', kor: 'kor_order' },
        { raw: 'deposit_amount_raw', disp: 'deposit_amount_display', kor: 'kor_dep' }
    ];

    configs.forEach(conf => {
        const rawEl = document.getElementById(conf.raw);
        const dispEl = document.getElementById(conf.disp);
        if (rawEl && dispEl) {
            const val = parseInt(rawEl.value) || 0;
            dispEl.value = val.toLocaleString();
            updateKor(val, conf.kor);
        }
    });

    // 콘솔 로그 (디버깅용)
    console.log('%c🤖 BTC DCA Bot 로드 완료', 'color: #f7931a; font-weight: bold; font-size: 14px;');
    console.log('%cBTC is Energy ⚡', 'color: #f1c40f; font-size: 12px;');
});

/**
 * 10. ESC 키로 모달 닫기
 */
document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') {
        closeModal();
    }
});

/**
 * 13. Bitcoin 명언 랜덤 표시 (선택사항)
 */
const bitcoinQuotes = [
    "Stay Humble and Stack Sats",
    "Study Bitcoin",
    "Not Your Keys, Not Your Bitcoin",
    "Don't Trust, Verify",
    "There Is No Second Best",
    "Fix the Money, Fix the World",
    "Bitcoin Fixes This",
    "Be Your Own Bank"
];

// 페이지 로드 시 랜덤 명언 표시 (선택사항 - 원하면 활성화)

window.addEventListener('DOMContentLoaded', function() {
    const quoteElement = document.querySelector('.quote-text');
    if (quoteElement) {
        const randomQuote = bitcoinQuotes[Math.floor(Math.random() * bitcoinQuotes.length)];
        quoteElement.textContent = randomQuote;
    }
});

