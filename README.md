# trading-bot

한국투자증권 Open API와 OpenAI를 연결한 주식 자동매매 봇입니다.
시세 수집, 매매 판단, 주문, 기록, 알림을 하나의 루프로 자동화하고 Railway에 상시 배포해 실계좌로 운영했습니다.

> 개인 학습·실험용 프로젝트입니다. 투자 권유가 아니며, 실제 매매 결과에 대한 책임은 사용자에게 있습니다.

## 구조

```
 한국투자증권 API      TradingView 웹훅      텔레그램 채널
 (시세·잔고·주문)       (Flask 수신)          (종목 언급 수집)
        │                    │                    │
        └──────────┬─────────┴────────────────────┘
                   ▼
        매매 판단 루프 (main.py, 5분 주기)
        지표 계산 → OpenAI GPT 판단 → 리스크 가드 → 주문
                   │
        ┌──────────┼──────────────┐
        ▼          ▼              ▼
  Google Sheets   텔레그램 봇     Railway
  기록·파라미터    체결·마감 알림   GitHub 연동 상시 배포
```

## 주요 기능

- **GPT 매매 판단**: 지표, 보유 종목, 주문 가능 현금, 전략 노트를 함께 넘겨 매수·매도 후보를 받고, 손절·익절·비중 한도를 통과한 주문만 실행
- **시트로 운영**: 손절·익절 기준, 종목 목록, 봇 ON/OFF를 Google Sheets에서 바로 변경 (코드 수정 없이 운영)
- **알림**: 체결, 장 마감 손익 브리핑, 아침 브리핑을 텔레그램으로 전송
- **외부 신호 연동**: TradingView 얼럿 웹훅, 텔레그램 채널 종목 언급 수집·요약
- **안전장치**: `TRADING_ENABLED` 주문 차단 스위치, 주문 실패 시 일괄 매수 중단, 현금 부족 시 GPT 호출 생략, 수동 보유 종목 제외
- **운영 모드**: 단타 / 스윙 / 월 적립식(DCA) / 알림 전용 / 전량 청산
- **백테스트**: 신호 리뷰, 거래 저널, 저빈도 전략(DCA, 200일선 필터, 바이앤홀드) 비교

## 모듈

| 파일 | 역할 |
|---|---|
| `main.py` | 메인 루프, 장 시간 가드, 모드 분기 |
| `market.py` / `market_us.py` | 국내·미국 시세, 잔고, 주문 |
| `kis_auth.py` | KIS 토큰 관리 (시트에 저장해 재배포 후 재사용) |
| `indicators.py` | 기술적 지표 계산 |
| `trader.py` | 주문 배치 처리, 리스크 관리 |
| `swing.py` / `fundamentals.py` | 일봉·재무 데이터 기반 스윙 판단 |
| `dca.py` | 월 적립식 매수, 하락 구간 추가 매수 |
| `discovery.py` | 뉴스·거래량 기반 종목 탐색 |
| `sheets.py` | Google Sheets 기록·파라미터 로드 |
| `notify.py` / `report.py` | 텔레그램 알림, 장 마감 브리핑 |
| `webhook.py` | TradingView 웹훅 수신 서버 |
| `tg_reader.py` | 텔레그램 채널 수집 → GPT 요약 → 시트 기록 |
| `journal.py` / `strategy.py` | 거래 저널, 전략 노트 |
| `backtest.py` | 로컬 백테스트 도구 |

## 실행

```bash
pip install -r requirements.txt
cp .env.example .env   # 키와 설정값 입력
python main.py
```

모든 비밀값(API 키, 계좌번호, 서비스 계정)은 환경변수로만 읽습니다. 필요한 값은 `.env.example`에 정리돼 있습니다.

## 배포

Railway에서 GitHub 저장소를 연결하면 push할 때마다 자동 배포됩니다. `railway.toml`에 시작 명령과 장애 시 재시작 정책이 들어 있습니다. 컨테이너 시간대는 `TZ=Asia/Seoul`로 설정합니다.

## 운영하며 배운 점

실계좌 운영과 백테스트로 단타 전략의 한계를 확인했습니다. 그래서 마지막 버전은 주문은 사람이 하고, 봇은 적립 타이밍만 알려 주는 **알림 전용 모드**(`DCA_ALERT_ONLY`)로 바꿨습니다. 무엇을 자동화하고 무엇을 사람이 판단할지 나누는 것이 이 프로젝트의 핵심이었습니다.

## 기술

Python · 한국투자증권 Open API · OpenAI API · Google Sheets API (gspread) · Telegram Bot API · Telethon · Flask · Railway
