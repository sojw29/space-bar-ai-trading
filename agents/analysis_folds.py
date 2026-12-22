"""Bounded projection of the fixed paper research screen, independent of live inputs."""
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_research import FOLDS, evaluate


def chronological_screen(rows, base):
    """Keep one joint screen beside the already reconciled continuous base replay."""
    study = evaluate(rows)
    continuous = study["continuous"]
    if (study["paper_only"] is not True or any(study[k] is not False for k in
            ("orders_enabled","live_trading_approved","validated_edge",
             "independent_oos_verified","model_inference_performed"))
            or study["screen"] != ("BLOCKED" if study["failures"] else "REVIEW_REQUIRED")):
        raise ValueError("INVALID_RESEARCH_SCREEN")
    if (study["initial_equity"] != base["initial"]
            or any(continuous[k] != base[k] for k in ("summary","costs","executions"))):
        raise ValueError("RESEARCH_BASE_MISMATCH")
    folds = []
    start = base["first"]
    for index, fold in enumerate(study["folds"],1):
        stop = fold["end_ms"] + INTERVAL_MS
        if (fold["index"] != index or fold["start_ms"] != start or fold["bars"] < 2
                or stop - start != fold["bars"] * INTERVAL_MS):
            raise ValueError("INVALID_RESEARCH_PERIOD")
        item = dict(index=index, first_close_ms=start+INTERVAL_MS, last_close_ms=stop, bars=fold["bars"])
        for scenario in ("base","double_cost"):
            diagnostics = fold[scenario+"_diagnostics"]
            closed = diagnostics["closed"]
            item[scenario] = dict(summary=fold[scenario], passive=diagnostics["passive"],
                                  gross_closed_pnl=closed["gross_pnl"],
                                  wins_erased_by_costs=closed["wins_erased_by_costs"])
        folds.append(item)
        start = stop
    if len(folds)!=FOLDS or start!=base["last"]+INTERVAL_MS:
        raise ValueError("INCOMPLETE_RESEARCH_PERIODS")
    return dict(version=study["version"], input_sha256=study["input_sha256"],
                screen=study["screen"], failures=study["failures"], folds=folds,
                minimum_closed_trades_per_fold=study["minimum_closed_trades_per_fold"],
                passive_allocation=study["policy"]["allocation"],
                independent_oos_verified=False, validated_edge=False, paper_only=True, orders_enabled=False)
