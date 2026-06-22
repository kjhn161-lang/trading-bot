"""
[로컬 1회 실행 전용] 텔레그램 사용자 세션 문자열 생성기.
Railway 에는 배포되지 않음.

준비:
  1) https://my.telegram.org → API development tools 에서 api_id, api_hash 발급
  2) 로컬에서:  pip install telethon
  3) python tg_login.py  실행 → 폰번호(+82...)·인증코드 입력
  4) 출력된 긴 문자열을 Railway 변수 TG_SESSION 에 붙여넣기
"""
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

api_id   = int(input("api_id 입력: ").strip())
api_hash = input("api_hash 입력: ").strip()

with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("\n===== 아래 한 줄을 Railway 의 TG_SESSION 에 붙여넣으세요 =====\n")
    print(client.session.save())
    print("\n=================================================================")
