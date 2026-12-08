from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.ensemble import RandomForestRegressor
import numpy as np

def train_model(X_train, y_train):
    """Train a RandomForestRegressor model, parameters optimized via grid search"""

    model = RandomForestRegressor(
        n_estimators=500,
        max_depth=20,
        min_samples_split=5,
        min_samples_leaf=2,
        max_features="sqrt",
        n_jobs=-1,
        random_state=42
    )

    model.fit(X_train, y_train)

    return model


def evaluate_model(model, X_test, y_test):
    """Evaluate the model using RMSE, MAE, R2 and percentage of correct sign predictions"""

    y_pred = model.predict(X_test)

    rmse = np.sqrt(mean_squared_error(y_test, y_pred))
    mae = mean_absolute_error(y_test, y_pred)
    r2 = r2_score(y_test, y_pred)
    signs_correct = np.sum(np.sign(y_test) == np.sign(y_pred))
    signs_percent = (signs_correct / len(y_test)) * 100

    return signs_percent, rmse, mae, r2
def train_model_cached(X_train, y_train):
    """Reuse a model only when the exact training data and implementation match."""
    import hashlib
    import os
    from pathlib import Path
    import joblib
    import pandas as pd
    import sklearn
    import sys

    digest = hashlib.sha256()
    for obj in (X_train, y_train):
        digest.update(pd.util.hash_pandas_object(obj, index=True).values.tobytes())
        digest.update(str(obj.dtypes if hasattr(obj, "dtypes") else obj.dtype).encode())
    digest.update(repr(list(X_train.columns)).encode())
    digest.update(Path(__file__).read_bytes())
    digest.update((sklearn.__version__ + pd.__version__ + np.__version__ + sys.version).encode())
    key = digest.hexdigest()
    directory = Path("runs") / ".model-cache"
    path = directory / "model.joblib"
    try:
        # Only read cache generated locally by this process, never downloaded files.
        if path.is_file():
            saved = joblib.load(path)
            if saved.get("key") == key:
                print("Model cache hit: training data unchanged.")
                return saved["model"]
    except Exception as exc:
        print(f"Model cache ignored: {type(exc).__name__}")
    model = train_model(X_train, y_train)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = directory / f".model-{os.getpid()}.tmp"
        joblib.dump({"key": key, "model": model}, tmp, compress=3)
        os.replace(tmp, path)
        print("Model cache updated.")
    except OSError as exc:
        print(f"Model cache not saved: {type(exc).__name__}")
    return model
