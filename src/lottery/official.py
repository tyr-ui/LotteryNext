"""Fetch and strictly parse Mizuho Bank's publicly served official CSV data."""
from __future__ import annotations
import csv, io, re, time
from datetime import date
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen
from .games import BASE_URL, GAMES, Game

class OfficialDataError(RuntimeError):
    pass

def fetch(url: str, attempts: int = 4) -> bytes:
    last = None
    for attempt in range(attempts):
        try:
            req = Request(url, headers={
                "User-Agent": "LotteryNext/1.0 (official lottery result tracker)",
                "Accept": "text/csv,text/plain;q=0.9,*/*;q=0.1",
                "Accept-Language": "ja",
            })
            with urlopen(req, timeout=25) as response:
                if response.status != 200:
                    raise OfficialDataError(f"official source returned HTTP {response.status}")
                return response.read()
        except HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code not in (408, 429) and exc.code < 500:
                break
        except (URLError, TimeoutError, OSError) as exc:
            last = exc
        if attempt + 1 < attempts:
            time.sleep(1.5 * (attempt + 1))
    raise OfficialDataError(f"公式CSV取得失敗 ({last})")

def decode_csv(data: bytes) -> list[list[str]]:
    text = data.decode("shift_jis", errors="strict").replace("\u3000", "")
    return list(csv.reader(io.StringIO(text)))

def index_entries(data: bytes, game: Game) -> list[tuple[int, date]]:
    text = data.decode("shift_jis", errors="strict").replace("\u3000", "")
    out = []
    for row in csv.reader(io.StringIO(re.sub(r"^A5\d\s*", "", text, flags=re.M))):
        if not row or not row[0]:
            continue
        m = re.search(r"第0*(\d+)回", row[0])
        if not m or len(row) < 3:
            continue
        issue = int(m.group(1))
        draw_date = parse_japanese_date(row[2])
        out.append((issue, draw_date))
    if not out:
        raise OfficialDataError(f"no index rows found for {game.key}; official format may have changed")
    return out

def to_ascii(value: str) -> str:
    return value.translate(str.maketrans("０１２３４５６７８９", "0123456789"))

def parse_japanese_date(value: str) -> date:
    m = re.search(r"(令和|平成)(元|\d+)年(\d+)月(\d+)日", value)
    if m:
        year = (2019 if m[1] == "令和" else 1989) + (1 if m[2] == "元" else int(m[2])) - 1
        return date(year, int(m[3]), int(m[4]))
    m = re.search(r"(\d{4})年(\d+)月(\d+)日", value)
    if m:
        return date(*map(int, m.groups()))
    raise OfficialDataError(f"unrecognized official draw date: {value!r}")

def get_index(game: Game) -> list[tuple[int, date]]:
    return index_entries(fetch(BASE_URL + game.csv_path), game)

def draw_url(game: Game, issue: int) -> str:
    filename = f"A10{game.prefix}{issue:04d}.CSV"
    if game.key.startswith("numbers"):
        return BASE_URL + "/retail/takarakuji/numbers/csv/" + filename
    return BASE_URL + game.csv_path.rsplit("/", 1)[0] + "/" + filename

def parse_draw(data: bytes, game: Game, issue: int, draw_date: date) -> dict:
    rows = decode_csv(data)
    if not rows or not rows[0] or not rows[0][0].startswith("A5"):
        raise OfficialDataError(f"unexpected draw CSV header for {game.key} #{issue}")
    issue_match = re.search(r"第0*(\d+)回", rows[1][0]) if len(rows) > 1 and rows[1] else None
    if not issue_match or int(issue_match.group(1)) != issue:
        raise OfficialDataError(f"issue number mismatch for {game.key} #{issue}")
    actual_date = parse_japanese_date(rows[1][2])
    if actual_date != draw_date:
        raise OfficialDataError(f"draw date mismatch for {game.key} #{issue}")
    if game.key.startswith("numbers"):
        label = "ナンバーズ３抽せん数字" if game.key == "numbers3" else "ナンバーズ４抽せん数字"
        draw_index = next(
            (index for index, value in enumerate(rows) if value and value[0] == label and len(value) > 1),
            None,
        )
        if draw_index is None:
            raise OfficialDataError(f"missing {label} for #{issue}")
        row = rows[draw_index]
        digits = row[1].strip()
        if len(digits) != game.width or not digits.isdigit():
            raise OfficialDataError(f"invalid drawn number for {game.key} #{issue}: {digits!r}")
        payouts={}
        for payout_row in rows[draw_index + 1:]:
            if payout_row and payout_row[0] == "販売実績額":
                break
            if (
                payout_row
                and payout_row[0] in (("ストレート", "ボックス", "ミニ") if game.key == "numbers3"
                                     else ("ストレート", "ボックス"))
                and payout_row[-1].endswith("円")
            ):
                key = {"ストレート": "straight", "ボックス": "box", "ミニ": "mini"}[payout_row[0]]
                payouts[key] = int(re.sub(r"\D", "", payout_row[-1]))
        return {"issue": issue, "date": draw_date.isoformat(), "numbers": digits, "bonus": [], "carryover": None, "payouts": payouts, "source": draw_url(game, issue)}
    row = next((r for r in rows if r and r[0] == "本数字"), None)
    if not row or len(row) < game.width + 1:
        raise OfficialDataError(f"missing main numbers for {game.key} #{issue}")
    numbers = [int(x) for x in row[1:game.width + 1]]
    if len(set(numbers)) != game.width or min(numbers) < 1 or max(numbers) > game.maximum:
        raise OfficialDataError(f"invalid main numbers for {game.key} #{issue}")
    try:
        bonus_pos = row.index("ボーナス数字")
        bonus_values = row[bonus_pos + 1:bonus_pos + 1 + game.bonus_count]
    except ValueError:
        bonus_values = []
    if len(bonus_values) != game.bonus_count:
        raise OfficialDataError(f"missing bonus numbers for {game.key} #{issue}")
    bonus = [int(x) for x in bonus_values]
    if (
        len(set(bonus)) != game.bonus_count
        or any(number < 1 or number > game.maximum for number in bonus)
        or set(numbers) & set(bonus)
    ):
        raise OfficialDataError(f"invalid bonus numbers for {game.key} #{issue}")
    payouts={}
    for payout_row in rows:
        if (
            len(payout_row) >= 3
            and re.fullmatch(r"[１２３４５６７1-7]等", payout_row[0])
            and (payout_row[-1].endswith("円") or payout_row[-1] == "該当なし")
        ):
            rank=to_ascii(payout_row[0]).replace("等","")
            value=re.sub(r"\D", "", payout_row[-1]) if payout_row[-1].endswith("円") else "0"
            payouts[f"rank{rank}"]=int(value or 0)
    carry = None
    if game.key in ("loto6", "loto7"):
        c = next((r for r in rows if r and r[0] == "キャリーオーバー" and len(r) > 1), None)
        if not c or not c[1].endswith("円"):
            raise OfficialDataError(f"missing carryover value for {game.key} #{issue}")
        carry = int(re.sub(r"\D", "", c[1]))
    return {"issue": issue, "date": draw_date.isoformat(), "numbers": numbers, "bonus": bonus, "carryover": carry, "payouts": payouts, "source": draw_url(game, issue)}

def get_draw(game: Game, issue: int, draw_date: date) -> dict:
    return parse_draw(fetch(draw_url(game, issue)), game, issue, draw_date)
