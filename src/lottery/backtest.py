"""Report chronological holdout results; optionally reuse identical successful evaluations."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from .games import GAMES
from .store import Store
from .engine import backtest


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def evaluation_version():
    # Include all local evaluation implementations and the runtime used for RNG.
    root = Path(__file__).resolve().parent
    return digest([sys.version, *[hashlib.sha256((root / name).read_bytes()).hexdigest()
                                  for name in ("backtest.py", "engine.py", "games.py")]])


def load_cache(path):
    if path is None:
        return {}
    try:
        data = path.read_bytes()
        if len(data) > 128_000:
            return {}
        saved = json.loads(data)
        if isinstance(saved, dict) and saved.get("schema") == 1 and isinstance(saved.get("games"), dict):
            return saved["games"]
    except (OSError, ValueError):
        pass
    return {}


def evaluate(store, previous, version, evaluate_game=backtest):
    entries = {}
    hits = []
    for key, game in GAMES.items():
        history = store.draws(key)
        # Exactly the ordered fields consumed by the backtest; unrelated notification
        # or purchase metadata must not invalidate the evaluation.
        fingerprint = digest([version, key, [[d["issue"], d["numbers"], d["bonus"]] for d in history]])
        prior = previous.get(key)
        if isinstance(prior, dict) and prior.get("fingerprint") == fingerprint:
            report = prior.get("report")
            try:
                if isinstance(report, dict) and prior.get("checksum") == digest(report):
                    entries[key] = prior
                    hits.append(key)
                    continue
            except (TypeError, ValueError):
                pass
        report = evaluate_game(game, history)
        entries[key] = {"fingerprint": fingerprint, "report": report, "checksum": digest(report)}
    return entries, hits


def save_cache(path, entries):
    payload = json.dumps({"schema": 1, "games": entries}, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode() + b"\n"
    try:
        if path.read_bytes() == payload:
            return
    except FileNotFoundError:
        pass
    # Replace only after all games completed successfully.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".backtest-", delete=False) as file:
            temporary = Path(file.name)
            file.write(payload)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, help="Optional reusable evaluation report")
    args = parser.parse_args()
    s = Store("data/lottery.sqlite3")
    try:
        entries, hits = evaluate(s, load_cache(args.cache), evaluation_version())
        for key, game in GAMES.items():
            print(f"{game.label}: " + json.dumps(entries[key]["report"], ensure_ascii=False))
        if args.cache:
            print(f"Backtest cache: {len(hits)} reused, {len(entries) - len(hits)} evaluated")
            try:
                save_cache(args.cache, entries)
            except OSError:
                print("Backtest report cache could not be saved; evaluation results remain valid.", file=sys.stderr)
    finally:
        s.close()


if __name__ == "__main__":
    main()
