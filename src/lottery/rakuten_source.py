"""Read published draw tables from Rakuten Bank's lottery retailer site.

This is a clearly identified *secondary* publication, not the issuing bank's
original CSV. Never mark it as an official Mizuho response.
"""
from __future__ import annotations

import re
from datetime import date
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .games import Game


class SecondarySourceError(RuntimeError):
    pass


class _Rows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
        elif tag == "tr" and self.depth and self.row is None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None
        elif tag == "table":
            self.depth -= 1


SLUGS = {"loto6": "loto6", "loto7": "loto7", "miniloto": "mini",
         "numbers3": "numbers3", "numbers4": "numbers4"}


def month_url(game: Game, year: int, month: int) -> str:
    return f"https://takarakuji.rakuten.co.jp/backnumber/{SLUGS[game.key]}/{year:04d}{month:02d}/"


def _yen(value: str) -> int:
    match = re.fullmatch(r"([0-9][0-9,]*)円", value.replace(" ", ""))
    if match:
        return int(match.group(1).replace(",", ""))
    if value.replace(" ", "") == "該当なし":
        return 0
    raise SecondarySourceError(f"invalid payout/carryover value {value!r}")


def parse_month(html: str, game: Game, year: int, month: int) -> list[dict]:
    parser = _Rows()
    parser.feed(html)
    draws = []
    current = None
    seen = set()

    def finish():
        if current is None:
            return
        issue = current["issue"]
        required = ("date", "numbers", "bonus", "payouts")
        if any(field not in current for field in required):
            raise SecondarySourceError(f"{game.key} #{issue}: missing result fields")
        if game.key in ("loto6", "loto7") and current["carryover"] is None:
            raise SecondarySourceError(f"{game.key} #{issue}: missing carryover")
        if not current["payouts"]:
            raise SecondarySourceError(f"{game.key} #{issue}: missing prize table")
        if issue in seen:
            raise SecondarySourceError(f"{game.key} duplicate draw #{issue}")
        seen.add(issue)
        draw_date = date.fromisoformat(current["date"])
        if (draw_date.year, draw_date.month) != (year, month):
            raise SecondarySourceError(f"{game.key} #{issue}: draw date does not match month")
        if draw_date.weekday() not in game.draw_weekdays:
            raise SecondarySourceError(f"{game.key} #{issue}: unexpected draw weekday")
        if game.maximum:
            main = current["numbers"]
            bonus = current["bonus"]
            if (len(main) != game.width or len(set(main)) != game.width
                    or len(bonus) != game.bonus_count or len(set(bonus)) != game.bonus_count
                    or set(main) & set(bonus)
                    or any(not (1 <= x <= game.maximum) for x in main + bonus)):
                raise SecondarySourceError(f"{game.key} #{issue}: invalid drawn numbers")
        else:
            if len(current["numbers"]) != game.width or not current["numbers"].isascii() or not current["numbers"].isdigit():
                raise SecondarySourceError(f"{game.key} #{issue}: invalid numeric draw")
        draws.append(current.copy())

    for row in parser.rows:
        label = re.sub(r"\s+", "", row[0]).translate(str.maketrans("１２３４５６７", "1234567"))
        cells = row[1:]
        issue_match = re.fullmatch(r"第0*(\d+)回", cells[0]) if label == "回号" and cells else None
        if issue_match:
            finish()
            current = {"issue": int(issue_match.group(1)), "carryover": None,
                       "payouts": {}, "source": month_url(game, year, month)}
            continue
        if current is None or not cells:
            continue
        if label == "抽せん日":
            day = re.fullmatch(r"(\d{4})/(\d{2})/(\d{2})", cells[0])
            if not day:
                raise SecondarySourceError(f"{game.key}: invalid draw date {cells[0]!r}")
            current["date"] = date(*(int(v) for v in day.groups())).isoformat()
        elif label.startswith("本数字") and game.maximum:
            if game.key == "miniloto":
                if len(cells) != game.width + 1:
                    raise SecondarySourceError("miniloto: missing main or bonus cells")
                nums, bonus = cells[:game.width], cells[-1]
                if not re.fullmatch(r"\(\s*\d+\s*\)", bonus):
                    raise SecondarySourceError("miniloto: missing bonus marking")
                current["bonus"] = [int(re.search(r"\d+", bonus).group())]
            else:
                if len(cells) != game.width:
                    raise SecondarySourceError(f"{game.key}: missing main cells")
                nums = cells
            if any(not re.fullmatch(r"\d{1,2}", n) for n in nums):
                raise SecondarySourceError("invalid main digit")
            current["numbers"] = [int(n) for n in nums]
        elif label == "ボーナス数字" and game.key in ("loto6", "loto7"):
            if len(cells) < game.bonus_count:
                raise SecondarySourceError("missing bonus")
            nums = [re.fullmatch(r"\(?\s*(\d{1,2})\s*\)?", n) for n in cells[:game.bonus_count]]
            if any(n is None for n in nums):
                raise SecondarySourceError("invalid bonus")
            current["bonus"] = [int(n.group(1)) for n in nums]
        elif label == "当せん番号" and not game.maximum:
            current["numbers"] = cells[0]
            current["bonus"] = []
        elif label == "キャリーオーバー" and game.key in ("loto6", "loto7"):
            current["carryover"] = _yen(cells[0])
        elif re.fullmatch(r"[1-7]等", label) and game.maximum:
            if len(cells) < 2:
                raise SecondarySourceError("missing rank prize")
            current["payouts"]["rank" + label[0]] = _yen(cells[-1])
        elif label in (("ストレート", "ボックス", "ミニ") if game.key == "numbers3"
                      else ("ストレート", "ボックス")) and not game.maximum:
            if len(cells) < 2:
                raise SecondarySourceError("missing numbers prize")
            current["payouts"][{"ストレート": "straight", "ボックス": "box", "ミニ": "mini"}[label]] = _yen(cells[-1])
    finish()
    if not draws:
        raise SecondarySourceError(f"{game.key}: no published draw found in {year}-{month:02d}")
    return draws


def fetch_month(game: Game, year: int, month: int, timeout: int = 20) -> list[dict]:
    url = month_url(game, year, month)
    request = Request(url, headers={
        "User-Agent": "LotteryNext/1.0 (published results checker)",
        "Accept": "text/html",
        "Accept-Language": "ja",
    })
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise SecondarySourceError(f"{game.key}: HTTP {response.status}")
            data = response.read(1_000_001)
    except HTTPError as error:
        if error.code == 404:
            return []  # Month not published yet.
        raise SecondarySourceError(f"{game.key}: HTTP {error.code}") from error
    except (URLError, TimeoutError, OSError) as error:
        raise SecondarySourceError(f"{game.key}: {type(error).__name__}") from error
    if len(data) > 1_000_000:
        raise SecondarySourceError(f"{game.key}: unusually large result page")
    try:
        html = data.decode("utf-8")
    except UnicodeError as error:
        raise SecondarySourceError(f"{game.key}: invalid UTF-8") from error
    return parse_month(html, game, year, month)
