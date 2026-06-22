"""
[로컬 실행] 내가 들어가 있는 텔레그램 방·채널 목록과 ID 출력.
비공개 채널을 Param 시트 G열에 넣을 때 이 ID(-100...)를 사용.

실행:  python tg_list.py
"""
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

api_id   = int(input("api_id 입력: ").strip())
api_hash = input("api_hash 입력: ").strip()
session  = input("TG_SESSION(세션 문자열) 입력: ").strip()

with TelegramClient(StringSession(session), api_id, api_hash) as client:
    print("\n===== 내가 들어가 있는 방 목록 =====\n")
    for d in client.iter_dialogs():
        if d.is_channel or d.is_group:
            print(f"{d.id}\t{d.name}")
    print("\n===================================")
    print("원하는 방의 맨 앞 숫자(ID)를 Param 시트 G6 부터 넣으세요.")
