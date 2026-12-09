import json
import os

from google import genai
from google.genai import types
from pydantic import BaseModel, Field


family_db = {
    "parent_interests": ["임영웅 콘서트", "무릎 관절 건강", "민생회복지원금"],
    "child_interests": ["취업 준비", "성수동 맛집", "노이즈캔슬링 헤드폰"],
    "parent_chat_history": [
        "요즘 비 오면 왼쪽 무릎이 자꾸 시큰거리네",
        "어제 TV에 나온 임영웅 전국투어 티켓팅이 언제라고 했지?",
    ],
    "child_chat_history": ["다음 주 면접인데 긴장돼서 잠이 안 와"],
    "care_count_by_child": 3,
    "care_count_by_parent": 5,
}


class AIResponseSchema(BaseModel):
    is_clear: bool = Field(description="지칭대명사의 의도가 명확히 파악되었는지 여부")
    rewritten_prompt: str = Field(description="모호한 대명사를 구체적으로 바꾼 질문")
    is_about_partner: bool = Field(
        description="상대방(부모 또는 자식)을 걱정하거나 챙기는 질문인지 여부"
    )
    care_topic: str = Field(
        description="상대방을 챙기는 질문이라면 주제. 아니면 '없음'"
    )
    final_reply: str = Field(description="사용자에게 보여줄 다정하고 읽기 쉬운 최종 답변")


def process_family_chat(user_role: str, user_message: str) -> dict:
    if user_role == "parent":
        my_interests = family_db["parent_interests"]
        partner_interests = family_db["child_interests"]
        partner_history = family_db["child_chat_history"]
        role_name = "어머니(부모님)"
        partner_name = "자녀"
    elif user_role == "child":
        my_interests = family_db["child_interests"]
        partner_interests = family_db["parent_interests"]
        partner_history = family_db["parent_chat_history"]
        role_name = "자녀"
        partner_name = "어머니(부모님)"
    else:
        raise ValueError("user_role은 'parent' 또는 'child'여야 합니다.")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수를 설정해 주세요.")

    client = genai.Client(api_key=api_key)
    system_instruction = f"""
    당신은 부모와 자식의 유대를 돕는 가족 전용 AI 비서입니다.
    현재 대화 중인 사용자는 [{role_name}]입니다.

    [가족 데이터 컨텍스트]
    - 현재 사용자의 관심사 태그: {my_interests}
    - 상대방({partner_name})의 관심사 태그: {partner_interests}
    - 상대방({partner_name})의 최근 대화 기록: {partner_history}

    [수행 임무]
    1. '그거', '저번에 말한 것', '거기' 등 모호한 표현은 가족 데이터로 추론해
       rewritten_prompt에 구체적으로 적으세요.
    2. 대상이 불분명하면 is_clear를 false로 하고 final_reply에 번호를 매겨 다정하게 되물으세요.
    3. 상대방의 건강, 선물, 일정, 응원 등 상대방을 위한 질문이면 is_about_partner를 true로 설정하세요.
    4. 선물을 추천할 때는 상대방의 대화 기록과 관심사에서 힌트를 찾으세요.
    5. 친절하고 짧은 문장으로 답하세요. 부모님께는 번호를 활용해 쉽게 설명하세요.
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

    if response.text is None:
        raise RuntimeError("Gemini 응답에 텍스트가 없습니다.")

    result = json.loads(response.text)

    if result["is_about_partner"]:
        count_key = (
            "care_count_by_child" if user_role == "child" else "care_count_by_parent"
        )
        family_db[count_key] += 1

    return result


if __name__ == "__main__":
    print("--- [시나리오 1] 부모님이 지칭대명사로 질문할 때 ---")
    res1 = process_family_chat(
        "parent", "어제 뉴스에 나온 그거 신청하는 법 좀 쉽게 알려줘"
    )
    print("AI가 변환한 질문:", res1["rewritten_prompt"])
    print("AI 답변:\n", res1["final_reply"])
    print("-" * 50)

    print("\n--- [시나리오 2] 자식이 엄마 생신 선물을 고민할 때 ---")
    res2 = process_family_chat(
        "child", "다음 주 엄마 생신인데 요즘 뭐 필요하신 거 없을까? 선물 추천해 줘"
    )
    print(
        "상대방 배려 질문 감지:",
        res2["is_about_partner"],
        f"(주제: {res2['care_topic']})",
    )
    print("AI 답변:\n", res2["final_reply"])
    print(f"이번 달 자식의 관심 횟수: {family_db['care_count_by_child']}번!")