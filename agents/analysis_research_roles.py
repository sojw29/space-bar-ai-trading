"""Supplemental research permissions. Leave the registered BTC roster intact."""
from dataclasses import replace

from agents import analysis_team as team


ROLES = dict(team.ROLES,
             QUANT=replace(team.ROLES["QUANT"], sources=(*team.ROLES["QUANT"].sources, "paired")),
             WHALE=replace(team.ROLES["WHALE"], sources=("onchain", "trades", "trade_gap"),
                           assignment="공개 체결 크기 분포를 계산하고 온체인 이동과 구분한다.",
                           algorithm="마감된 봉의 체결 표본에서 중앙값과 99백분위, 최댓값을 비교한다.",
                           tools=("이동 기록 확인", "체결 표본 검사")),
             FLOW=replace(team.ROLES["FLOW"], sources=("bars", "flow", "trades", "depth", "perp", "oi_change")))

ROLES.update({name: replace(team.ROLES[name], sources=(*team.ROLES[name].sources, "rss"))
              for name in ("NOVA", "PULSE", "SECRETARY")})
ROLES["NOVA"] = replace(ROLES["NOVA"], sources=(*ROLES["NOVA"].sources, "treasury", "cpi", "empsit", "fx", "ecb_policy",
                                               "broad_dollar"))


class ResearchAgent(team.Agent):
    @property
    def role(self):
        return ROLES[self.name]
