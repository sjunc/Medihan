"""'{지역} {진료과} 병원' 웹 검색으로 병원 관련 페이지를 찾는다. 검색 결과 밖의 병원 정보는 만들지 않는다."""

from app.services.web_search import web_search


def search_hospitals(departments: list[str], location: str, limit: int = 6) -> dict:
    notice = "병원 관련 검색 결과입니다. 위치·진료시간·전화번호는 원문에서 확인해 주세요."
    if not departments:
        return {"hospitals": [], "notice": "진료과를 선택하거나 직접 입력해 주세요."}
    if not location.strip():
        return {"hospitals": [], "notice": "검색할 지역(시·군·구)을 입력해 주세요."}

    hospitals = []
    for dept in departments[:2]:
        for r in web_search(f"{location.strip()} {dept} 병원", max_results=limit):
            hospitals.append(
                {
                    "title": r["title"],
                    "snippet": r["body"],
                    "url": r["href"],
                    "department": dept,
                }
            )
    return {"hospitals": hospitals[:limit], "notice": notice if hospitals else "검색 결과가 없습니다. 지역이나 진료과를 바꿔 보세요."}
