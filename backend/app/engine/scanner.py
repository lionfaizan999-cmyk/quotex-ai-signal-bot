from typing import List, Dict
from app.schemas import SignalOut


class BestSignalScanner:
    @staticmethod
    def rank_signals(signals: List[SignalOut], max_age_seconds: int = 180) -> List[SignalOut]:
        dirs_by_sym: Dict[str, set] = {}
        for s in signals:
            dirs_by_sym.setdefault(s.symbol, set()).add(s.direction)

        ranked: List[SignalOut] = []
        for s in signals:
            effective_max_age = max(max_age_seconds, s.expiry_seconds)
            if s.signal_age_seconds > effective_max_age:
                continue
            sc = s.confidence_score
            if s.status == "CONFIRMED":
                sc += 4.0
            if s.score_type == "CALIBRATED_PROBABILITY":
                sc += 3.0
            if len(dirs_by_sym.get(s.symbol, set())) > 1:
                sc -= 10.0
            if s.signal_age_seconds <= 15:
                sc += 2.0
            s.rank_score = round(sc, 2)
            ranked.append(s)
        ranked.sort(key=lambda x: x.rank_score, reverse=True)
        return ranked
