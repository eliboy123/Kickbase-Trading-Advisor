"""Generate the shared Advisor forecast without running league reports or mail."""

from datetime import datetime
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo


def forecast_attempt_key(day):
    # Bump when an existing daily failure needs a new attempt after deployment.
    return f"{day}:2"


def refresh(destination):
    from features.predictions.data_handler import (
        create_player_data_table, load_player_data_from_db, save_player_data_to_db,
    )
    from features.predictions.modeling import MODEL_FEATURES, MODEL_TARGET, train_model
    from features.predictions.predictions import live_data_predictions
    from features.predictions.preprocessing import preprocess_player_data, split_data
    from kickbase_api.user import login
    import numpy as np

    token = login(os.environ["KICK_USER"].strip(), os.environ["KICK_PASS"])
    if not token:
        raise ValueError("Kickbase-Login ohne Token")
    create_player_data_table()
    save_player_data_to_db(token, [int(os.getenv("KICK_COMPETITION_ID", "1"))], 365, 50, True, workers=2)
    training, current = preprocess_player_data(load_player_data_from_db())
    train, _, target, _ = split_data(training, MODEL_FEATURES, MODEL_TARGET)
    if train.empty or current.empty:
        raise ValueError("Keine verwertbaren Trainings- oder Vorhersagedaten")
    model = train_model(train, target, jobs=1)
    result = live_data_predictions(current, model, MODEL_FEATURES)
    result = (result.loc[np.isfinite(result["predicted_mv_target"]),
                         ["player_id", "date", "predicted_mv_target"]]
              .sort_values("date").drop_duplicates("player_id", keep="last"))
    if result.empty:
        raise ValueError("Keine gültigen Marktwertprognosen")
    temporary = destination.with_suffix(".tmp")
    result.to_csv(temporary, index=False)
    temporary.replace(destination)
    print(f"Advisor: {len(result)} Marktwertprognosen gespeichert.")


def main():
    destination = Path(sys.argv[1]).resolve()
    work = destination.parent / "advisor"
    work.mkdir(parents=True, exist_ok=True)
    os.chdir(work)
    attempt = work / "last-attempt"
    key = forecast_attempt_key(datetime.now(ZoneInfo("Europe/Berlin")).date())
    if attempt.is_file() and attempt.read_text() == key:
        return 0
    attempt.write_text(key)
    print("Advisor: Marktwertprognose wird aktualisiert.")
    try:
        refresh(destination)
    except Exception as error:
        print(f"Advisor: Prognose fehlgeschlagen ({type(error).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
