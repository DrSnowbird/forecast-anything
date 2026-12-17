import argparse
import sys
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CSV = REPO_ROOT / "tests" / "data" / "regression_input.csv"


def main():
    parser = argparse.ArgumentParser(description="Run a Kronos forecast on a CSV file.")
    parser.add_argument(
        "csv",
        nargs="?",
        type=Path,
        default=DEFAULT_CSV,
        help="Input CSV (defaults to the bundled regression data)",
    )
    args = parser.parse_args()

    if not args.csv.is_file():
        parser.error(f"CSV file does not exist: {args.csv}")

    df = pd.read_csv(args.csv)
    df["timestamps"] = pd.to_datetime(df["timestamps"])

    lookback = 400
    pred_len = 120
    required_rows = lookback + pred_len
    if len(df) < required_rows:
        parser.error(f"{args.csv} has {len(df)} rows. At least {required_rows} are required.")

    if not __package__:
        sys.path.insert(0, str(REPO_ROOT))
    from model import Kronos, KronosPredictor, KronosTokenizer

    tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
    tokenizer.eval()
    model.eval()
    predictor = KronosPredictor(model, tokenizer, max_context=512)

    history = df.iloc[:lookback]
    future = df.iloc[lookback:required_rows]
    pred_df = predictor.predict(
        df=history,
        x_timestamp=history["timestamps"],
        y_timestamp=future["timestamps"],
        pred_len=pred_len,
        T=1.0,
        top_p=0.9,
        sample_count=1,
    )

    print("Forecasted Data Head:")
    print(pred_df.head())


if __name__ == "__main__":
    main()
