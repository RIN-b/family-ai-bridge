import json
import os
import uuid
from datetime import datetime, date, timedelta
import streamlit as st
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

st.set_page_config(
    page_title="우리 가족 AI 브릿지",
    page_icon="💛",
    layout="centered",
)


from supabase import create_client

DATA_FILE = "family_data.json"
FAMILY_DOC_ID = "default_family"

PARENT_PRESET_TAGS = [
    "건강·관절", "트롯·노래", "등산·산책", "국내여행",
    "요리·반찬", "정부지원금", "건강검진", "텃밭·식물",
    "드라마", "손주·가족소식"
]

CHILD_PRESET_TAGS = [
    "취업·면접", "맛집·카페", "운동·헬스", "해외여행",
    "IT·전자기기", "재테크·적금", "자취·인테리어", "콘서트·공연",
    "스터디·자격증", "부모님 선물"
]

AVATAR_OPTIONS = ["🌷", "👨🏻", "🎧", "🐣", "👵🏻", "👴🏻", "🐶", "🍀"]
WEEKDAYS_KO = ["월", "화", "수", "목", "금", "토", "일"]

MOOD_OPTIONS = [
    "😊 행복해요",
    "🥰 고마워요",
    "😌 평온해요",
    "😴 피곤해요",
    "🥺 조금 서운해요",
]

DAILY_CHECKIN_PROMPTS = [
    "오늘 하루 기분이 어때요? 가족에게 전하고 싶은 한마디가 있다면 적어주세요.",
    "오늘 문득 떠오른 가족이 있나요? 지금의 컨디션과 마음을 살짝 남겨주세요.",
    "오늘 가장 고마웠거나 마음 쓰였던 가족 이야기가 있다면 들려주세요.",
    "지금 몸 컨디션이나 기분은 어떠신가요? 가족들과 오늘의 온도를 나눠봐요.",
]


def format_ko_date(d: date) -> str:
    return f"{d.strftime('%Y-%m-%d')} ({WEEKDAYS_KO[d.weekday()]})"


def describe_dday(target_str: str, base_date: date) -> str:
    try:
        target_d = datetime.strptime(target_str, "%Y-%m-%d").date()
    except ValueError:
        return ""
    diff = (target_d - base_date).days
    if diff == 0:
        return "오늘"
    if diff == 1:
        return "내일"
    if diff == -1:
        return "어제"
    if diff > 1:
        return f"D-{diff}"
    return f"{abs(diff)}일 전 지남"


def make_member(member_id: str, name: str, role_type: str, avatar: str, removable: bool = True):
    return {
        "id": member_id,
        "name": name,
        "role_type": role_type,  # "parent" | "child"
        "avatar": avatar,
        "removable": removable,
        "onboarded": False,
        "interests": [],
        "chat_history": [],
        "timeline": [],
    }


def get_default_data():
    return {
        "members": {
            "mom": make_member("mom", "어머니", "parent", "🌷", removable=False),
            "child1": make_member("child1", "자녀1", "child", "🎧", removable=False),
        },
        "care_logs": [],
        "calendar_events": [],
        "mood_logs": [],
    }


def get_secret_value(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    try:
        return str(st.secrets[key]).strip()
    except Exception:
        return ""


@st.cache_resource
def get_supabase_client():
    url = get_secret_value("SUPABASE_URL")
    key = get_secret_value("SUPABASE_KEY")
    if not url or not key:
        return None
    return create_client(url, key)


def normalize_data(raw):
    default = get_default_data()
    if not isinstance(raw, dict):
        return default
    if "members" not in raw or not isinstance(raw["members"], dict):
        return default
    raw.setdefault("care_logs", [])
    raw.setdefault("calendar_events", [])
    raw.setdefault("mood_logs", [])
    return raw


def load_data():
    sb = get_supabase_client()
    if sb is not None:
        try:
            res = sb.table("family_store").select("payload").eq("id", FAMILY_DOC_ID).execute()
            if res.data and len(res.data) > 0:
                return normalize_data(res.data[0].get("payload"))
            fresh = get_default_data()
            sb.table("family_store").upsert({"id": FAMILY_DOC_ID, "payload": fresh}).execute()
            return fresh
        except Exception as e:
            st.warning(f"Supabase 불러오기 중 문제가 생겨 로컬 백업으로 전환했어요: {e}")

    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return normalize_data(json.load(f))
        except Exception:
            pass
    return get_default_data()


def save_data(data):
    normalized = normalize_data(data)
    sb = get_supabase_client()
    if sb is not None:
        try:
            sb.table("family_store").upsert(
                {
                    "id": FAMILY_DOC_ID,
                    "payload": normalized,
                    "updated_at": datetime.now().isoformat(),
                }
            ).execute()
        except Exception as e:
            st.warning(f"Supabase 저장 중 문제가 생겼어요: {e}")

    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(normalized, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def reset_all_data():
    fresh = get_default_data()
    save_data(fresh)
    st.session_state.db = fresh
    st.session_state.active_member_id = None
    st.session_state.view_mode = "chat"
    st.session_state.pop("confirm_reset_all", None)


def calculate_family_temperature(care_logs: list, today_str: str):
    """
    하루 평균 3회 서로에 대해 물어보는 것을 기준(36.5도)으로 온도 계산.
    - 오늘 챙김 횟수가 3회이면 정확히 36.5도
    - 1회당 1.2도씩 가감 (범위: 30.0도 ~ 99.0도)
    """
    today_care_count = sum(1 for log in care_logs if log.get("date") == today_str)
    base_temp = 36.5
    baseline_calls = 3
    temp = round(base_temp + (today_care_count - baseline_calls) * 1.2, 1)
    temp = max(30.0, min(99.0, temp))
    diff = round(temp - base_temp, 1)

    if temp < 36.5:
        heart = "💙"
        badge_color = "#3182F6"
        bg_color = "#F2F7FF"
        status_title = "조금 서늘한 우리 집 온도"
        comment = (
            f"평균(36.5℃)보다 {abs(diff):.1f}℃ 낮아요. "
            f"오늘 목표(3회)까지 {baseline_calls - today_care_count}번 남았어요! 가족에게 따뜻한 안부 한마디 건네볼까요?"
        )
    elif temp == 36.5:
        heart = "💛"
        badge_color = "#F59E0B"
        bg_color = "#FFFBEB"
        status_title = "딱 기분 좋은 평균 온도"
        comment = (
            "평균(36.5℃)과 똑같이 포근한 하루예요! "
            "오늘 서로를 3번 챙기며 다정한 온도를 채웠어요."
        )
    elif temp <= 40.0:
        heart = "🧡"
        badge_color = "#F06529"
        bg_color = "#FFF5F0"
        status_title = "평균보다 따뜻한 다정 온도"
        comment = (
            f"평균(36.5℃)보다 {diff:.1f}℃ 더 따뜻해요! "
            "서로의 하루와 취향을 세심하게 챙기는 다정한 가족이네요."
        )
    else:
        heart = "❤️‍🔥"
        badge_color = "#F04452"
        bg_color = "#FFF0F1"
        status_title = "애정이 펄펄 끓는 최고 온도"
        comment = (
            f"평균(36.5℃)보다 무려 {diff:.1f}℃나 더 뜨거워요! "
            "서로를 아끼는 마음이 화면 밖까지 전해지는 최고의 가족이에요."
        )

    return {
        "temp": temp,
        "diff": diff,
        "today_count": today_care_count,
        "heart": heart,
        "badge_color": badge_color,
        "bg_color": bg_color,
        "status_title": status_title,
        "comment": comment,
    }


if "db" not in st.session_state:
    st.session_state.db = load_data()

if "active_member_id" not in st.session_state:
    st.session_state.active_member_id = None

if "view_mode" not in st.session_state:
    st.session_state.view_mode = "chat"  # "chat" | "calendar" | "affection"

db = st.session_state.db
members = db["members"]

if st.session_state.active_member_id and st.session_state.active_member_id not in members:
    st.session_state.active_member_id = None

active_member = members.get(st.session_state.active_member_id)
is_parent_ui = active_member is not None and active_member["role_type"] == "parent"

body_font = "17px" if is_parent_ui else "15px"
title_font = "21px" if is_parent_ui else "18px"

st.markdown(
    f"""
    <style>
    .stApp {{
        background-color: #EEF2F6;
        overflow-y: auto !important;
    }}
    [data-testid="stAppViewContainer"] {{
        overflow-y: auto !important;
    }}
    .block-container {{
        max-width: 480px;
        padding-top: 3.5rem !important;
        padding-bottom: 4rem !important;
    }}
    .phone-header {{
        background: linear-gradient(135deg, #3182F6 0%, #1B64DA 100%);
        color: white;
        border-radius: 24px;
        padding: 20px 22px;
        margin-bottom: 14px;
        box-shadow: 0 6px 18px rgba(49, 130, 246, 0.22);
    }}
    .phone-header-parent {{
        background: linear-gradient(135deg, #FF8A3D 0%, #F06529 100%);
        color: white;
        border-radius: 24px;
        padding: 22px 24px;
        margin-bottom: 14px;
        box-shadow: 0 6px 18px rgba(240, 101, 41, 0.22);
    }}
    .toss-card {{
        background-color: #FFFFFF;
        border-radius: 22px;
        padding: 20px 22px;
        margin-bottom: 14px;
        box-shadow: 0 2px 12px rgba(0, 0, 0, 0.04);
        border: 1px solid #E5E8EB;
    }}
    .toss-label {{
        font-size: 13px;
        font-weight: 700;
        color: #3182F6;
        margin-bottom: 6px;
    }}
    .toss-label-warm {{
        font-size: 13px;
        font-weight: 700;
        color: #F04452;
        margin-bottom: 6px;
    }}
    .toss-title {{
        font-size: {title_font};
        font-weight: 800;
        color: #191F28;
        margin-bottom: 8px;
    }}
    .toss-body {{
        font-size: {body_font};
        line-height: 1.65;
        color: #333D4B;
        white-space: pre-line;
    }}
    .tag-pill {{
        display: inline-block;
        background-color: #E8F3FF;
        color: #1B64DA;
        font-size: 13px;
        font-weight: 600;
        padding: 5px 11px;
        border-radius: 999px;
        margin: 3px 4px 3px 0;
    }}
    .tag-pill-new {{
        display: inline-block;
        background-color: #FFF0F1;
        color: #F04452;
        font-size: 12px;
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 999px;
        margin-top: 6px;
    }}
    .tag-pill-cal {{
        display: inline-block;
        background-color: #E8F8F0;
        color: #0E8A55;
        font-size: 12px;
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 999px;
        margin-top: 6px;
    }}
    .chat-bubble-user {{
        background-color: #3182F6;
        color: #FFFFFF;
        border-radius: 18px 18px 4px 18px;
        padding: 13px 16px;
        margin: 8px 0 8px 36px;
        font-size: {body_font};
        line-height: 1.5;
    }}
    .chat-bubble-user-parent {{
        background-color: #F06529;
        color: #FFFFFF;
        border-radius: 18px 18px 4px 18px;
        padding: 14px 18px;
        margin: 8px 0 8px 28px;
        font-size: {body_font};
        line-height: 1.55;
    }}
    .chat-bubble-ai {{
        background-color: #FFFFFF;
        color: #191F28;
        border-radius: 18px 18px 18px 4px;
        padding: 16px 18px;
        margin: 8px 20px 14px 0;
        border: 1px solid #E5E8EB;
        box-shadow: 0 2px 8px rgba(0,0,0,0.03);
        font-size: {body_font};
        line-height: 1.65;
    }}
    .interpreted-note {{
        font-size: 12px;
        color: #6B7684;
        background-color: #F8FAFC;
        padding: 6px 10px;
        border-radius: 10px;
        margin-bottom: 8px;
    }}
    </style>
    """,
    unsafe_allow_html=True,
)

class FamilyTagUpdate(BaseModel):
    member_name: str = Field(description="새 태그를 추가할 다른 가족 구성원의 정확한 이름")
    tags: list[str] = Field(description="해당 구성원에게 추가할 짧은 명사 태그 목록")


class NewCalendarEvent(BaseModel):
    date_str: str = Field(description="YYYY-MM-DD 형식의 날짜")
    title: str = Field(description="일정 제목 (예: 어머니 치과 예약, 가족 외식)")
    related_member: str = Field(description="관련 가족 이름 (예: 어머니, 아빠, 자녀1, 가족 전체)")
    memo: str = Field(description="시간이나 장소 등 간단한 메모 (없으면 빈 문자열)")


class AIResponseSchema(BaseModel):
    is_clear: bool = Field(description="지칭대명사의 의도가 명확히 파악되었는지 여부")
    rewritten_prompt: str = Field(description="모호한 대명사를 구체적으로 바꾼 완벽한 질문")
    is_about_family: bool = Field(description="다른 가족 구성원을 걱정하거나 챙기거나 언급하는 질문인지 여부")
    target_member_name: str = Field(description="챙김/언급 대상이 된 가족 구성원 이름 (여러 명이면 쉼표 구분, 없으면 '없음')")
    care_topic: str = Field(description="가족을 챙기는 질문이라면 어떤 주제인지 (예: 건강, 선물, 응원, 일정). 아니면 '없음'")
    new_self_tags: list[str] = Field(
        description="대화 내용에서 새롭게 드러난 현재 사용자 본인의 핵심 관심사 키워드 (1~2단어, 없으면 빈 리스트)"
    )
    other_member_tag_updates: list[FamilyTagUpdate] = Field(
        description="대화에서 언급된 다른 가족 구성원들의 새 관심사·좋아하는 것·고민 키워드 목록"
    )
    new_calendar_events: list[NewCalendarEvent] = Field(
        description="사용자가 새로 약속했거나 예약한 일정을 언급해 공유 캘린더에 등록해야 할 일정 목록 (단순 조회 질문이면 빈 리스트)"
    )
    final_reply: str = Field(description="사용자에게 보여줄 다정하고 읽기 쉬운 최종 답변")


def get_client():
    api_key = get_secret_value("GEMINI_API_KEY")
    if not api_key:
        return None
    return genai.Client(api_key=api_key)


def build_calendar_context(today: date) -> str:
    events = sorted(db.get("calendar_events", []), key=lambda e: e.get("date", "9999-12-31"))
    if not events:
        return "- 현재 등록된 가족 공유 캘린더 일정이 없습니다."

    lines = []
    for ev in events:
        d_str = ev.get("date", "")
        try:
            d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
            pretty_d = format_ko_date(d_obj)
            dday = describe_dday(d_str, today)
        except ValueError:
            pretty_d = d_str
            dday = ""
        memo_part = f" | 메모: {ev['memo']}" if ev.get("memo") else ""
        lines.append(
            f"- [{pretty_d} / {dday}] {ev.get('title', '')} (대상: {ev.get('related_member', '가족 전체')}{memo_part})"
        )
    return "\n".join(lines)


def build_mood_context() -> str:
    recent_moods = db.get("mood_logs", [])[:8]
    if not recent_moods:
        return "- 아직 기록된 가족 기분 체크인이 없습니다."
    lines = []
    for m in recent_moods:
        note_part = f" - \"{m['note']}\"" if m.get("note") else ""
        lines.append(f"- [{m.get('date', '')} {m.get('time', '')}] {m.get('member_name', '')}: {m.get('mood', '')}{note_part}")
    return "\n".join(lines)


def process_family_chat(member_id: str, user_message: str):
    client = get_client()
    if client is None:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되어 있지 않아요.")

    now = datetime.now()
    today = now.date()
    today_str = today.strftime("%Y-%m-%d")
    today_label = f"{format_ko_date(today)} {now.strftime('%H:%M')}"

    me = members[member_id]
    my_name = me["name"]
    my_role_label = "부모님 세대" if me["role_type"] == "parent" else "자녀 세대"

    other_members_lines = []
    name_to_id = {}
    for mid, m in members.items():
        if mid == member_id:
            continue
        name_to_id[m["name"]] = mid
        r_txt = "부모님 세대" if m["role_type"] == "parent" else "자녀 세대"
        other_members_lines.append(
            f"- {m['name']} ({r_txt}) | 관심사 태그: {m['interests']} | 최근 대화 기록: {m['chat_history']}"
        )
    others_context = "\n".join(other_members_lines) if other_members_lines else "- 등록된 다른 가족 구성원이 아직 없습니다."
    calendar_context = build_calendar_context(today)
    mood_context = build_mood_context()

    tone_guide = (
        "현재 사용자는 부모님 세대이므로 1, 2, 3 번호를 활용해 문장을 짧고 아주 쉽게 설명하세요."
        if me["role_type"] == "parent"
        else "현재 사용자는 자녀 세대이므로 토스 앱처럼 깔끔하고 다정하게 핵심을 정리해 주세요."
    )

    system_instruction = f"""
    당신은 가족 구성원 간의 유대를 돕는 가족 전용 AI 비서입니다.
    현재 기준 시각은 [{today_label}]이며, 대화 중인 사용자는 [{my_name}] ({my_role_label})입니다.

    [현재 사용자 데이터]
    - 이름: {my_name}
    - 관심사 태그: {me['interests']}
    - 최근 대화 기록: {me['chat_history']}

    [다른 가족 구성원 데이터]
    {others_context}

    [가족 공유 캘린더 일정]
    {calendar_context}

    [최근 가족 기분·컨디션 체크인 기록]
    {mood_context}

    [수행 임무]
    1. 지칭대명사 및 시간 표현 해결:
       - 사용자가 '그거', '저번에 말한 것', '병원 가는 날', '이번 주말 일정' 등 모호한 표현을 쓰면 가족 데이터와 [가족 공유 캘린더 일정]을 대조해 원래 대상을 유추하고 `rewritten_prompt`에 구체적으로 적으세요.
       - 날짜를 답할 때는 기준 시각([{today_label}])을 기준으로 정확한 날짜, 요일, 남은 일수(D-Day)를 함께 알려주세요.
    2. 되묻기 규칙: 데이터를 봐도 '그거'가 무엇인지 알 수 없다면 `is_clear`를 False로 하고, `final_reply`에 1번, 2번 번호를 매겨 다정하게 되물으세요.
    3. 가족 챙김 판별: 사용자가 다른 가족 구성원의 건강, 선물, 일정, 응원, 취향 등을 챙기거나 떠올리는 질문을 했다면 `is_about_family`를 True로 하고, 대상 이름을 `target_member_name`에 적으세요.
    4. 자동 관심사 태그 추출:
       - 사용자가 자신의 새로운 관심사나 고민을 말하면 `new_self_tags`에 짧은 명사 태그로 추출하세요 (이미 있는 태그는 제외).
       - 사용자가 다른 가족 구성원의 취향이나 최근 자주 하는 말을 언급하면 `other_member_tag_updates`에 해당 구성원의 정확한 `member_name`과 짧은 명사 `tags`를 담아주세요.
    5. 자동 일정 등록:
       - 사용자가 새롭게 잡힌 가족 약속, 병원 예약, 시험, 기념일 등을 말하며 일정 공유 맥락을 보이면 기준 시각([{today_label}])을 토대로 날짜(`YYYY-MM-DD`)를 계산해 `new_calendar_events`에 담아주세요. (단순히 일정을 물어보는 질문일 때는 비워두세요.)
    6. 선물/맞춤 추천: 특정 가족의 선물을 고민하거나 안부를 물을 때는 그 구성원의 [최근 대화 기록], [관심사 태그], [기분·컨디션 체크인 기록], [공유 캘린더 일정]에서 힌트를 찾아 구체적으로 추천해 주세요.
    7. 말투: {tone_guide}
    """

    response = client.models.generate_content(
        model="gemini-3.1-flash-lite",
        contents=user_message,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=AIResponseSchema,
            temperature=0.3,
        ),
    )

    result = json.loads(response.text)

    # 대화 기록 누적
    me["chat_history"].append(user_message)
    me["chat_history"] = me["chat_history"][-15:]

    # 본인 태그 업데이트
    added_self = []
    for t in result.get("new_self_tags", []):
        clean_t = t.strip().lstrip("#")
        if clean_t and clean_t not in me["interests"]:
            me["interests"].append(clean_t)
            added_self.append(clean_t)

    # 다른 가족 구성원 태그 업데이트
    added_others = []
    for upd in result.get("other_member_tag_updates", []):
        target_name = upd.get("member_name", "").strip()
        target_id = name_to_id.get(target_name)
        if not target_id:
            for n, mid in name_to_id.items():
                if n in target_name or target_name in n:
                    target_id = mid
                    target_name = n
                    break
        if target_id:
            newly_added = []
            for t in upd.get("tags", []):
                clean_t = t.strip().lstrip("#")
                if clean_t and clean_t not in members[target_id]["interests"]:
                    members[target_id]["interests"].append(clean_t)
                    newly_added.append(clean_t)
            if newly_added:
                added_others.append({"name": target_name, "tags": newly_added})

    # 대화 중 추출된 새 캘린더 일정 저장
    added_events = []
    for ev in result.get("new_calendar_events", []):
        ev_date = ev.get("date_str", "").strip()
        ev_title = ev.get("title", "").strip()
        if not ev_date or not ev_title:
            continue
        exists = any(
            existing.get("date") == ev_date and existing.get("title") == ev_title
            for existing in db["calendar_events"]
        )
        if not exists:
            new_ev = {
                "id": f"ev_{uuid.uuid4().hex[:6]}",
                "date": ev_date,
                "title": ev_title,
                "related_member": ev.get("related_member", "가족 전체").strip() or "가족 전체",
                "memo": ev.get("memo", "").strip(),
                "created_by": my_name,
            }
            db["calendar_events"].append(new_ev)
            added_events.append(new_ev)

    # 마음 온도(챙김 기록) 추가
    if result.get("is_about_family"):
        target_label = result.get("target_member_name", "가족").strip()
        if not target_label or target_label == "없음":
            target_label = "가족"
        db["care_logs"].insert(
            0,
            {
                "date": today_str,
                "time": now.strftime("%m/%d %H:%M"),
                "from_id": member_id,
                "from_name": my_name,
                "to_name": target_label,
                "topic": result.get("care_topic", "관심"),
                "summary": result.get("rewritten_prompt", user_message),
            },
        )

    # 본인 타임라인 기록 추가
    me["timeline"].append(
        {
            "time": now.strftime("%H:%M"),
            "original_message": user_message,
            "rewritten_prompt": result.get("rewritten_prompt", ""),
            "is_clear": result.get("is_clear", True),
            "is_about_family": result.get("is_about_family", False),
            "added_self_tags": added_self,
            "added_others": added_others,
            "added_events": added_events,
            "final_reply": result.get("final_reply", ""),
        }
    )

    save_data(db)
    return result


# =========================================================
# 1단계: 스마트폰 선택 런처 + 가족 구성원 추가 화면
# =========================================================
if active_member is None:
    st.markdown(
        """
        <div class="toss-card">
            <div class="toss-label">FAMILY AI BRIDGE</div>
            <div class="toss-title">누구의 스마트폰으로 들어갈까요? 📱</div>
            <div class="toss-body">가족 구성원마다 각자의 스마트폰 화면과 관심사가 따로 관리되고, 공유 캘린더는 모두가 함께 써요.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    member_ids = list(members.keys())
    for idx in range(0, len(member_ids), 2):
        cols = st.columns(2)
        for col_idx in range(2):
            if idx + col_idx >= len(member_ids):
                break
            mid = member_ids[idx + col_idx]
            m = members[mid]
            role_badge = "부모님 폰 (큰 글씨)" if m["role_type"] == "parent" else "자녀 폰"
            tag_count = len(m["interests"])

            with cols[col_idx]:
                st.markdown(
                    f"""
                    <div class="toss-card" style="text-align:center; padding:18px 14px;">
                        <div style="font-size:34px;">{m['avatar']}</div>
                        <div class="toss-title" style="margin-bottom:4px;">{m['name']} 폰</div>
                        <div style="font-size:12px; color:#6B7684;">{role_badge}</div>
                        <div style="font-size:12px; color:#3182F6; font-weight:600; margin-top:4px;">관심 태그 {tag_count}개</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if st.button(f"{m['name']} 폰 열기", key=f"open_{mid}", type="primary", use_container_width=True):
                    st.session_state.active_member_id = mid
                    st.session_state.view_mode = "chat"
                    st.rerun()

                if m.get("removable", False):
                    if st.button("구성원 삭제", key=f"del_{mid}", use_container_width=True):
                        del members[mid]
                        save_data(db)
                        st.rerun()

    with st.expander("➕ 새 가족 구성원 추가하기 (아빠, 자녀2 등)", expanded=False):
        new_name = st.text_input("구성원 이름", placeholder="예) 아빠, 자녀2, 할머니")
        new_role_label = st.radio(
            "화면 스타일 선택",
            options=["부모님 세대 (큰 글씨·쉬운 설명)", "자녀 세대 (기본 스타일)"],
            horizontal=False,
        )
        new_avatar = st.selectbox("아이콘 선택", options=AVATAR_OPTIONS, index=1)

        if st.button("가족 구성원 추가", type="primary", use_container_width=True):
            clean_name = new_name.strip()
            existing_names = [m["name"] for m in members.values()]
            if not clean_name:
                st.warning("이름을 입력해 주세요!")
            elif clean_name in existing_names:
                st.warning("이미 같은 이름의 구성원이 있어요!")
            else:
                new_id = f"member_{uuid.uuid4().hex[:6]}"
                r_type = "parent" if "부모님" in new_role_label else "child"
                members[new_id] = make_member(new_id, clean_name, r_type, new_avatar, removable=True)
                save_data(db)
                st.success(f"{clean_name} 폰이 추가되었어요!")
                st.rerun()

    st.markdown('<div class="toss-card">', unsafe_allow_html=True)
    st.markdown('<div class="toss-label-warm">데이터 관리</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="toss-body" style="font-size:14px; color:#6B7684;">추가한 구성원, 관심사 태그, 공유 캘린더, 기분 기록, 대화 내역, 마음 온도 데이터를 모두 지우고 처음 상태로 되돌립니다.</div>',
        unsafe_allow_html=True,
    )
    st.write("")
    confirmed = st.checkbox("정말 모든 가족 데이터를 초기화하겠습니다", key="confirm_reset_all")
    if st.button("전체 데이터 초기화", disabled=not confirmed, use_container_width=True):
        reset_all_data()
        st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    st.stop()


# =========================================================
# 2단계: 최초 접속 시 온보딩 관심사 태그 복수 선택 화면
# =========================================================
member_id = active_member["id"]
role_type = active_member["role_type"]
preset_tags = PARENT_PRESET_TAGS if role_type == "parent" else CHILD_PRESET_TAGS

if not active_member["onboarded"]:
    header_cls = "phone-header-parent" if role_type == "parent" else "phone-header"
    st.markdown(
        f"""
        <div class="{header_cls}">
            <div style="font-size:13px; opacity:0.9;">STEP 1 · 취향 알려주기</div>
            <div style="font-size:22px; font-weight:800; margin-top:4px;">요즘 나의 관심사는? ✨</div>
            <div style="font-size:14px; opacity:0.95; margin-top:6px;">
                {active_member['avatar']} {active_member['name']}님이 자주 찾거나 관심 있는 주제를 여러 개 골라주세요!
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="toss-card">', unsafe_allow_html=True)
    selected_presets = st.pills(
        "관심 태그를 터치해서 여러 개 선택하세요",
        options=preset_tags,
        selection_mode="multi",
        default=[t for t in active_member["interests"] if t in preset_tags],
    )

    custom_tag_input = st.text_input(
        "목록에 없는 관심사가 있다면 직접 적어주세요 (쉼표로 여러 개 가능)",
        placeholder="예) 임영웅 콘서트, 골프, 손목 보호대",
    )

    st.write("")
    col_b1, col_b2 = st.columns([1, 2])
    with col_b1:
        if st.button("뒤로가기", use_container_width=True):
            st.session_state.active_member_id = None
            st.rerun()
    with col_b2:
        if st.button("선택 완료하고 시작하기", type="primary", use_container_width=True):
            final_tags = list(selected_presets) if selected_presets else []
            if custom_tag_input.strip():
                for raw in custom_tag_input.split(","):
                    cleaned = raw.strip().lstrip("#")
                    if cleaned and cleaned not in final_tags:
                        final_tags.append(cleaned)
            active_member["interests"] = final_tags
            active_member["onboarded"] = True
            save_data(db)
            st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)
    st.stop()


# =========================================================
# 3단계: 상단 폰 전환 바 & 캘린더 / 숨겨진 애정지수 버튼
# =========================================================
today = date.today()
today_str = today.strftime("%Y-%m-%d")
temp_info = calculate_family_temperature(db["care_logs"], today_str)

nav1, nav2, nav3, nav4 = st.columns([1, 1, 1.1, 1.2])
with nav1:
    if st.button("📱 전환", use_container_width=True):
        st.session_state.active_member_id = None
        st.session_state.view_mode = "chat"
        st.rerun()
with nav2:
    if st.button("🏷️ 태그", use_container_width=True):
        active_member["onboarded"] = False
        save_data(db)
        st.rerun()
with nav3:
    cal_label = "💬 대화" if st.session_state.view_mode == "calendar" else "📅 캘린더"
    if st.button(cal_label, use_container_width=True):
        st.session_state.view_mode = "chat" if st.session_state.view_mode == "calendar" else "calendar"
        st.rerun()
with nav4:
    aff_label = "💬 대화" if st.session_state.view_mode == "affection" else f"{temp_info['heart']} {temp_info['temp']}℃"
    if st.button(aff_label, use_container_width=True):
        st.session_state.view_mode = "chat" if st.session_state.view_mode == "affection" else "affection"
        st.rerun()


# =========================================================
# [공유 캘린더 창] 가족 공동 일정 관리
# =========================================================
if st.session_state.view_mode == "calendar":
    st.markdown(
        f"""
        <div class="toss-card">
            <div class="toss-label">SHARED CALENDAR · 오늘 {format_ko_date(today)}</div>
            <div class="toss-title">우리 가족 공유 캘린더 📅</div>
            <div class="toss-body">여기에 등록된 일정은 모든 가족의 AI 비서가 함께 기억해요. 채팅으로 약속을 말해도 자동으로 등록돼요!</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="toss-card"><div class="toss-title">새 일정 추가하기</div>', unsafe_allow_html=True)
    ev_date_val = st.date_input("날짜 선택", value=today + timedelta(days=1))
    ev_title_val = st.text_input("일정 제목", placeholder="예) 어머니 무릎 정형외과 진료, 가족 저녁 외식")
    member_choices = ["가족 전체"] + [m["name"] for m in members.values()]
    ev_member_val = st.selectbox("관련 가족", options=member_choices)
    ev_memo_val = st.text_input("메모 (선택)", placeholder="예) 오후 2시, 신분증 챙기기")

    c_add1, c_add2 = st.columns([2, 1.4])
    with c_add1:
        if st.button("일정 등록하기", type="primary", use_container_width=True):
            if not ev_title_val.strip():
                st.warning("일정 제목을 입력해 주세요!")
            else:
                db["calendar_events"].append(
                    {
                        "id": f"ev_{uuid.uuid4().hex[:6]}",
                        "date": ev_date_val.strftime("%Y-%m-%d"),
                        "title": ev_title_val.strip(),
                        "related_member": ev_member_val,
                        "memo": ev_memo_val.strip(),
                        "created_by": active_member["name"],
                    }
                )
                save_data(db)
                st.rerun()
    with c_add2:
        if st.button("샘플 일정 채우기", use_container_width=True):
            samples = [
                {
                    "id": f"ev_{uuid.uuid4().hex[:6]}",
                    "date": (today + timedelta(days=2)).strftime("%Y-%m-%d"),
                    "title": "어머니 건강검진 및 관절 진료",
                    "related_member": "어머니",
                    "memo": "오전 9시 30분, 공복 유지",
                    "created_by": active_member["name"],
                },
                {
                    "id": f"ev_{uuid.uuid4().hex[:6]}",
                    "date": (today + timedelta(days=5)).strftime("%Y-%m-%d"),
                    "title": "온 가족 주말 저녁 식사",
                    "related_member": "가족 전체",
                    "memo": "저녁 6시 30분 갈비집 예약",
                    "created_by": active_member["name"],
                },
            ]
            db["calendar_events"].extend(samples)
            save_data(db)
            st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    st.markdown('<div class="toss-card"><div class="toss-title">등록된 가족 일정 목록</div>', unsafe_allow_html=True)
    sorted_events = sorted(db["calendar_events"], key=lambda e: e.get("date", "9999-12-31"))
    if not sorted_events:
        st.markdown('<div class="toss-body" style="color:#6B7684;">아직 등록된 일정이 없어요. 위에서 일정을 추가하거나 샘플 일정을 채워보세요!</div>', unsafe_allow_html=True)
    else:
        for ev in sorted_events:
            dday_txt = describe_dday(ev.get("date", ""), today)
            try:
                d_obj = datetime.strptime(ev["date"], "%Y-%m-%d").date()
                date_pretty = format_ko_date(d_obj)
            except ValueError:
                date_pretty = ev.get("date", "")

            col_e1, col_e2 = st.columns([4, 1])
            with col_e1:
                memo_html = f'<div style="font-size:13px; color:#6B7684; margin-top:2px;">📝 {ev["memo"]}</div>' if ev.get("memo") else ""
                st.markdown(
                    f"""
                    <div style="padding:8px 0;">
                        <span style="font-size:12px; font-weight:700; color:#3182F6;">{date_pretty} · {dday_txt}</span>
                        <span style="font-size:12px; color:#6B7684;"> ({ev.get('related_member', '가족 전체')})</span>
                        <div style="font-size:15px; font-weight:700; color:#191F28; margin-top:2px;">{ev['title']}</div>
                        {memo_html}
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            with col_e2:
                st.write("")
                if st.button("삭제", key=f"del_ev_{ev['id']}", use_container_width=True):
                    db["calendar_events"] = [x for x in db["calendar_events"] if x["id"] != ev["id"]]
                    save_data(db)
                    st.rerun()
            st.markdown('<hr style="margin:4px 0; border:none; border-top:1px solid #F2F4F6;"/>', unsafe_allow_html=True)
    st.markdown("</div>", unsafe_allow_html=True)
    st.stop()


# =========================================================
# [숨겨진 창] 당근마켓 스타일 우리 가족 마음 온도 (36.5℃ 기준)
# =========================================================
if st.session_state.view_mode == "affection":
    diff_val = temp_info["diff"]
    if diff_val > 0:
        diff_badge = f"평균보다 +{diff_val:.1f}℃ 따뜻해요"
    elif diff_val < 0:
        diff_badge = f"평균보다 {diff_val:.1f}℃ 낮아요"
    else:
        diff_badge = "평균 온도 36.5℃와 딱 같아요"

    progress_ratio = min(1.0, max(0.0, (temp_info["temp"] - 30.0) / 30.0))

    st.markdown(
        f"""
        <div class="toss-card" style="background-color:{temp_info['bg_color']}; border-color:{temp_info['badge_color']}33;">
            <div style="font-size:13px; font-weight:700; color:{temp_info['badge_color']};">FAMILY TEMPERATURE · 기준 36.5℃ (하루 3회 챙김)</div>
            <div style="display:flex; align-items:center; justify-content:space-between; margin-top:8px;">
                <div>
                    <div style="font-size:36px; font-weight:900; color:{temp_info['badge_color']}; line-height:1.1;">
                        {temp_info['heart']} {temp_info['temp']:.1f}℃
                    </div>
                    <div style="font-size:14px; font-weight:700; color:#191F28; margin-top:6px;">
                        {temp_info['status_title']} · <span style="color:{temp_info['badge_color']};">{diff_badge}</span>
                    </div>
                </div>
                <div style="text-align:right; font-size:12px; color:#6B7684;">
                    오늘 서로 챙긴 횟수<br/>
                    <span style="font-size:20px; font-weight:800; color:#191F28;">{temp_info['today_count']}</span> / 3회(평균)
                </div>
            </div>
            <div style="background:#E5E8EB; border-radius:999px; height:10px; width:100%; margin:14px 0 10px 0; overflow:hidden;">
                <div style="background:{temp_info['badge_color']}; width:{int(progress_ratio * 100)}%; height:100%; border-radius:999px;"></div>
            </div>
            <div style="font-size:14px; color:#333D4B; line-height:1.55; background:#FFFFFF; padding:12px 14px; border-radius:14px;">
                💬 {temp_info['comment']}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # 구성원별 누적 챙김 횟수 집계
    sent_counts = {m["name"]: 0 for m in members.values()}
    for log in db["care_logs"]:
        sender = log.get("from_name", "")
        if sender in sent_counts:
            sent_counts[sender] += 1

    st.markdown('<div class="toss-card"><div class="toss-title">구성원별 누적 가족 챙김 횟수</div>', unsafe_allow_html=True)
    m_list = list(members.values())
    for idx in range(0, len(m_list), 2):
        cols = st.columns(2)
        for col_idx in range(2):
            if idx + col_idx >= len(m_list):
                break
            m = m_list[idx + col_idx]
            cnt = sent_counts.get(m["name"], 0)
            with cols[col_idx]:
                st.markdown(
                    f"""
                    <div style="background:#F8FAFC; border:1px solid #E5E8EB; border-radius:14px; padding:12px; text-align:center; margin-bottom:8px;">
                        <div style="font-size:13px; color:#6B7684; font-weight:700;">{m['avatar']} {m['name']}</div>
                        <div style="font-size:24px; font-weight:800; color:#191F28; margin-top:2px;">{cnt}회</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
    st.markdown("</div>", unsafe_allow_html=True)

    # 최근 가족 기분·감정 체크인 기록
    st.markdown('<div class="toss-card"><div class="toss-title">우리 가족 오늘의 기분 기록 💌</div>', unsafe_allow_html=True)
    if not db["mood_logs"]:
        st.markdown('<div class="toss-body" style="color:#6B7684;">아직 오늘의 기분을 남긴 가족이 없어요. 대화방 상단 알람 카드에서 오늘의 기분을 남겨보세요!</div>', unsafe_allow_html=True)
    else:
        for ml in db["mood_logs"][:10]:
            note_txt = f'<div style="font-size:14px; color:#333D4B; margin-top:4px;">"{ml["note"]}"</div>' if ml.get("note") else ""
            st.markdown(
                f"""
                <div style="padding:10px 0; border-bottom:1px solid #F2F4F6;">
                    <div style="font-size:13px; font-weight:700; color:#191F28;">
                        {ml.get('avatar', '💛')} {ml['member_name']} · <span style="color:#3182F6;">{ml['mood']}</span>
                        <span style="font-size:11px; color:#8B95A1; font-weight:500;"> ({ml['date']} {ml['time']})</span>
                    </div>
                    {note_txt}
                </div>
                """,
                unsafe_allow_html=True,
            )
    st.markdown("</div>", unsafe_allow_html=True)

    # 최근 다정함 기록
    st.markdown('<div class="toss-card"><div class="toss-title">최근 다정함 기록</div>', unsafe_allow_html=True)
    if not db["care_logs"]:
        st.markdown('<div class="toss-body" style="color:#6B7684;">아직 기록된 챙김 대화가 없어요. 다른 가족의 건강이나 선물을 물어보면 여기에 기록돼요!</div>', unsafe_allow_html=True)
    else:
        for log in db["care_logs"][:15]:
            st.markdown(
                f"""
                <div style="padding:10px 0; border-bottom:1px solid #F2F4F6;">
                    <div style="font-size:12px; color:#F04452; font-weight:700;">{log['time']} · {log['from_name']} → {log['to_name']} ({log['topic']})</div>
                    <div style="font-size:14px; color:#333D4B; margin-top:3px;">{log['summary']}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
    st.markdown("</div>", unsafe_allow_html=True)
    st.stop()


# =========================================================
# [메인 창] 선택된 구성원의 전용 스마트폰 AI 대화방
# =========================================================
upcoming_events = [
    ev for ev in sorted(db["calendar_events"], key=lambda e: e.get("date", "9999-12-31"))
    if ev.get("date", "") >= today_str
]

header_cls = "phone-header-parent" if role_type == "parent" else "phone-header"
header_desc = (
    "편하게 말씀하세요. '그거'나 '병원 가는 날'도 찰떡같이 알아들어요!"
    if role_type == "parent"
    else "가족들의 관심사, 기분, 공유 캘린더 일정을 바탕으로 딱 맞는 답을 드려요."
)

st.markdown(
    f"""
    <div class="{header_cls}">
        <div style="font-size:13px; opacity:0.9;">{active_member['avatar']} {active_member['name']} 전용 AI 비서 · {format_ko_date(today)}</div>
        <div style="font-size:21px; font-weight:800; margin-top:2px;">무엇이든 물어보세요 💛</div>
        <div style="font-size:14px; opacity:0.95; margin-top:4px;">{header_desc}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------
# 비트윈 스타일: 오늘의 마음 알람 & 기분 체크인 위젯
# ---------------------------------------------------------
today_my_mood = next(
    (ml for ml in db["mood_logs"] if ml.get("member_id") == member_id and ml.get("date") == today_str),
    None,
)
prompt_idx = today.toordinal() % len(DAILY_CHECKIN_PROMPTS)
daily_question = DAILY_CHECKIN_PROMPTS[prompt_idx]

if today_my_mood is None:
    st.markdown(
        f"""
        <div class="toss-card" style="background-color:#FFFDF7; border-color:#FDE68A;">
            <div style="font-size:12px; font-weight:800; color:#D97706;">🔔 오늘의 마음 알람 · 기분 체크인</div>
            <div style="font-size:15px; font-weight:700; color:#191F28; margin-top:4px;">{daily_question}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.expander("💌 지금 내 기분 남기기 (AI와 가족이 참고해요)", expanded=True):
        selected_mood = st.pills(
            "오늘 기분을 골라주세요",
            options=MOOD_OPTIONS,
            selection_mode="single",
            default=MOOD_OPTIONS[0],
            key=f"mood_pick_{member_id}",
        )
        mood_note = st.text_input(
            "한 줄 코멘트 (선택)",
            placeholder="예) 오늘 날씨가 좋아서 산책 다녀왔어 / 무릎이 조금 뻐근하네",
            key=f"mood_note_{member_id}",
        )
        if st.button("오늘의 기분 저장하기", type="primary", use_container_width=True, key=f"save_mood_{member_id}"):
            chosen = selected_mood if selected_mood else MOOD_OPTIONS[0]
            db["mood_logs"].insert(
                0,
                {
                    "id": f"mood_{uuid.uuid4().hex[:6]}",
                    "date": today_str,
                    "time": datetime.now().strftime("%H:%M"),
                    "member_id": member_id,
                    "member_name": active_member["name"],
                    "avatar": active_member["avatar"],
                    "mood": chosen,
                    "note": mood_note.strip(),
                },
            )
            save_data(db)
            st.rerun()
else:
    note_preview = f' · "{today_my_mood["note"]}"' if today_my_mood.get("note") else ""
    st.markdown(
        f"""
        <div class="toss-card" style="padding:12px 16px; background-color:#F8FAFC;">
            <div style="font-size:12px; font-weight:700; color:#0E8A55;">✅ 오늘의 기분 체크인 완료</div>
            <div style="font-size:14px; font-weight:700; color:#191F28; margin-top:2px;">
                {today_my_mood['mood']}{note_preview}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

# 다가오는 가장 가까운 가족 일정 1건 미니 배너 표시
if upcoming_events:
    next_ev = upcoming_events[0]
    dday_badge = describe_dday(next_ev["date"], today)
    st.markdown(
        f"""
        <div class="toss-card" style="padding:12px 16px; background-color:#F8FBFF; border-color:#D0E2FF;">
            <div style="font-size:12px; font-weight:700; color:#1B64DA;">📅 다가오는 가족 일정 ({dday_badge})</div>
            <div style="font-size:14px; font-weight:700; color:#191F28; margin-top:2px;">
                {next_ev['date']} · {next_ev['title']} ({next_ev.get('related_member', '가족 전체')})
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

my_tags = active_member["interests"]
tags_html = "".join([f'<span class="tag-pill">#{t}</span>' for t in my_tags])
st.markdown(
    f"""
    <div class="toss-card" style="padding:14px 18px;">
        <div style="font-size:12px; font-weight:700; color:#6B7684; margin-bottom:6px;">현재 등록된 {active_member['name']}님의 관심사 태그</div>
        <div>{tags_html or '<span style="font-size:13px; color:#8B95A1;">선택된 태그가 없어요</span>'}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

user_bubble_cls = "chat-bubble-user-parent" if role_type == "parent" else "chat-bubble-user"

if not active_member["timeline"]:
    st.markdown(
        """
        <div class="toss-card" style="text-align:center; color:#6B7684;">
            <div class="toss-body">아직 나눈 대화가 없어요.<br/>아래 입력창에 편하게 첫 말을 건네보세요!</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
else:
    for item in active_member["timeline"]:
        st.markdown(
            f'<div class="{user_bubble_cls}">{item["original_message"]}<div style="font-size:11px; opacity:0.8; text-align:right; margin-top:4px;">{item["time"]}</div></div>',
            unsafe_allow_html=True,
        )

        tag_badges = ""
        if item.get("added_self_tags"):
            tag_badges += f'<div class="tag-pill-new">✨ 내 관심사 자동 추가: {", ".join(["#" + t for t in item["added_self_tags"]])}</div> '
        for other_upd in item.get("added_others", []):
            tag_badges += f'<div class="tag-pill-new">💛 {other_upd["name"]} 태그 자동 추가: {", ".join(["#" + t for t in other_upd["tags"]])}</div> '
        for ev_added in item.get("added_events", []):
            tag_badges += f'<div class="tag-pill-cal">📅 캘린더 자동 등록: {ev_added["date"]} {ev_added["title"]}</div> '

        st.markdown(
            f"""
            <div class="chat-bubble-ai">
                <div class="interpreted-note">💡 AI가 이해한 질문: {item['rewritten_prompt']}</div>
                <div>{item['final_reply']}</div>
                {tag_badges}
            </div>
            """,
            unsafe_allow_html=True,
        )

st.markdown('<div class="toss-card">', unsafe_allow_html=True)
placeholder_txt = (
    "예) 나 이번 주에 병원 가는 날 며칠 남았지? 준비물도 알려줘"
    if role_type == "parent"
    else "예) 요즘 엄마 기분이나 컨디션 어때? 챙겨드릴 만한 거 추천해 줘"
)
user_message = st.text_input("메시지 입력", placeholder=placeholder_txt, label_visibility="collapsed")

col_s1, col_s2 = st.columns([3, 1])
with col_s1:
    send_clicked = st.button("보내기", type="primary", use_container_width=True)
with col_s2:
    if st.button("대화 비우기", use_container_width=True):
        active_member["timeline"] = []
        save_data(db)
        st.rerun()

if send_clicked:
    if not user_message.strip():
        st.warning("내용을 먼저 입력해 주세요!")
    else:
        with st.spinner("생각하는 중..."):
            try:
                process_family_chat(member_id, user_message.strip())
                st.rerun()
            except Exception as e:
                st.error(f"오류가 발생했어요: {e}")

st.markdown("</div>", unsafe_allow_html=True)